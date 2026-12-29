"""The one command an `org_dispatch` ssh key may run on a host (Org Mesh W2.2).

docs/design/org-mesh.md, W2: `authorized_keys` pins the key to
`python -m tools.node_dispatch` (see docs/ops/node-dispatch.md for the exact
line per OS; installed in W2.8). sshd hands the caller's text to this process
as SSH_ORIGINAL_COMMAND and never to a shell. A caller can NAME a row in the
hub (a task id, a letter id); it can never SEND a shell.

The model is runners/mac_agent.py's fixed dispatch table: an enumerated verb
list, every argument checked against an exact pattern, an unknown verb is a
refusal and never a fallback execution. Nothing here passes a caller string to
a shell -- every subprocess call is an argv list. Every value that reaches
tools.tmux_session.create()'s shell string (start_clevel on non-darwin) is an
allow-list member, a regex match, or generated here.

Input   SSH_ORIGINAL_COMMAND when set, else sys.argv[1:] (local use, tests).
Output  exactly one JSON line on stdout:
          {"ok": true,  "verb": ..., "result": ...}
          {"ok": false, "verb": ..., "error": ...}
Exit    0 ok, 2 refusal (nothing ran), 1 a verb that ran and failed.
Audit   every call, refusals included, writes one `events` row (actor
        node_dispatch, kind dispatch) through lib.db.log_event.
start_clevel --probe marks sessions for stop_clevel cleanup within two hours.
Stop is probe-only: the dispatch key must never end a person's live session.

In-process API for W2.3: `dispatch(verb, args) -> dict`. It is synchronous and
some verbs call asyncio.run(), so call it from async code through
asyncio.to_thread().

Run:  python -m tools.node_dispatch probe
"""
from __future__ import annotations

import asyncio
import base64
from concurrent.futures import ThreadPoolExecutor
import ctypes
import hashlib
import json
import os
import re
import shlex
import shutil
import stat
import subprocess
import sys
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from lib import config, db, mailbox, proc, roles, session_names  # noqa: E402

ACTOR = "node_dispatch"
MESH_PROBE_DIR = ROOT / "state" / "mesh-probe"
MAINTENANCE_AUDIT_DIR = ROOT / 'state' / 'mesh-audit'
LOCAL_AUDIT_VERBS = frozenset({'steward_reap', 'worker_completion', 'publish_ph', 'publish_branch', 'shadow_send', 'shadow_read', 'shadow_set_model', 'close_paseo_ph'})
MAX_COMMAND_CHARS = 256
MAX_LOG_ARGS = 8
MAX_ERROR_CHARS = 500

# fullmatch only, explicit [0-9a-f] classes: `\d` would accept unicode digits
# and `$` would accept a trailing newline.
TASK_ID_RE = re.compile(r"task-[0-9a-f]{8}")
# The maintenance verbs carry one JSON object as lowercase hex ([0-9a-f] only,
# even length): plain tokens, nothing a shell or parser would re-read.
PAYLOAD_RE = re.compile(r"(?:[0-9a-f]{2}){1,3750}")
PAYLOAD_VERBS = frozenset({"steward_reap", "worker_completion", "publish_ph"})
PAYLOAD_COMMAND_CHARS = 8192
SHADOW_ROOM_RE = re.compile(r"[0-9a-f]{8}")
SHADOW_AFTER_RE = re.compile(r"[0-9A-Za-z_:-]{1,80}")
SHADOW_NONCE_RE = re.compile(r"[A-Za-z0-9_-]{8,64}")
SHADOW_PAYLOAD_RE = re.compile(r"(?:[0-9a-f]{2}){1,24576}")
SHADOW_COMMAND_CHARS = 50000
SHADOW_MAX_TEXT_CHARS = 8000
SHADOW_TAIL_MESSAGES = 20
SHADOW_LOG_TAIL = 500
SHADOW_MAX_SEEN_NONCES = 200
SHADOW_CONFIG_PATH = ROOT / "config" / "shadow-rooms.yaml"
SHADOW_STATE_DIR = ROOT / "state" / "shadow-tab"
SHADOW_NONCE_TAG_RE = re.compile(r"\[shadow-tab \| nonce:([A-Za-z0-9_-]{8,64})\]")
SHADOW_MODELS_AFTER = "__models__"
SHADOW_FAMILY_TO_PROVIDER = {"claude": "claude", "codex": "codex", "agy": "antigravity"}
SHADOW_PROVIDER_TO_FAMILY = {v: k for k, v in SHADOW_FAMILY_TO_PROVIDER.items()}
SHADOW_FAMILY_RE = re.compile(r"(?:claude|codex|agy)")
SHADOW_MODEL_RE = re.compile(r"[A-Za-z0-9._:/\[\]-]{1,80}")
SHADOW_EFFORT_RE = re.compile(r"(?:default|low|medium|high|xhigh|max)")
SHADOW_BUSY_STATUSES = frozenset({"running", "working", "busy", "in_progress"})
SHADOW_SET_MODEL_HELPER = ROOT / "scripts" / "paseo" / "shadow-set-model.mjs"
_SHADOW_USER_TYPES = frozenset({"user_message", "user"})
_SHADOW_ASSISTANT_TYPES = frozenset({"assistant_message", "assistant"})
_SHADOW_SAFE_KEY_RE = re.compile(r"[0-9A-Za-z_:-]{1,80}")
MAX_REAP_TASKS = 3
SESSION_ID_RE = re.compile(r"[0-9a-f]{8}")
LETTER_ID_RE = re.compile(r"[0-9]{1,12}")
BRANCH_RE = re.compile(r"agent/[a-z_]+-task-[0-9a-f]{8}")
# A role or session name that becomes part of a mailbox path. No dot, no slash.
_SAFE_TOKEN_RE = re.compile(r"[A-Za-z0-9_-]{1,64}")
_CALLER_RE = re.compile(r"[0-9A-Fa-f:.]{1,45}")

# Same wait relay_mcp_server.spawn_c_level uses before dismissing Claude
# Code's "new MCP servers found" screen in a pane nobody is watching.
SPAWN_PROMPT_DELAY_S = float(os.environ.get("NODE_DISPATCH_SPAWN_PROMPT_DELAY_S", "12"))
SPAWN_SCRIPT_TIMEOUT_S = 120


class Refusal(Exception):
    """A precondition or argument check failed. Nothing ran. Exit 2."""


class Failure(Exception):
    """The verb ran and did not succeed. Exit 1."""


def _show(value: object) -> str:
    return repr(str(value)[:64])


# Credentials a failing child can print (git echoes a remote URL with its
# token, an HTTP client its Authorization header). Every error string passes
# through here before it reaches the reply, the audit row or letters.last_error.
_SECRET_PATTERNS = (
    (re.compile(r"([A-Za-z][A-Za-z0-9+.-]*://)[^/\s@]+@"), r"\1***@"),
    (re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})"), "***"),
    (re.compile(r"\bsk-[A-Za-z0-9_-]{20,}"), "***"),
    (re.compile(r"(?i)\b(bearer|token|basic)\s+[A-Za-z0-9._~+/=-]{16,}"), r"\1 ***"),
)


def _redact(text: str) -> str:
    for pattern, repl in _SECRET_PATTERNS:
        text = pattern.sub(repl, text)
    return text


def _self_host() -> str:
    return config.self_host()


def _is_windows() -> bool:
    return sys.platform.startswith("win")


def _os_name() -> str:
    if _is_windows():
        return "windows"
    return "darwin" if sys.platform == "darwin" else "linux"


def _caller() -> str | None:
    """Caller address from sshd's SSH_CLIENT ("<ip> <port> <server port>")."""
    parts = os.environ.get("SSH_CLIENT", "").split()
    ip = parts[0] if parts else ""
    return ip if _CALLER_RE.fullmatch(ip) else None


def _pid_is_alive(pid: object) -> bool:
    """lib.proc.pid_alive (W3.1): the one liveness probe on every OS. On
    Windows `os.kill(pid, 0)` sends Ctrl-C instead of probing, so nothing in
    this file signals a pid. Access denied means the process exists, so alive.

    worker_reap._pid_alive reads PermissionError as dead; that is right for a
    reaper that must never signal a stranger and wrong for a liveness answer.
    """
    return proc.pid_alive(pid)  # a non-int, a bool and pid <= 0 are False there


def _task_on_this_host(task_id: str) -> dict:
    """The row, if the hub assigned it to this host. A NULL host is refused
    like any other host: every real spawn names its host first
    (delegate.mesh_spawn_worker), so a NULL row is one the hub never routed
    here (W2.7 F2, task-42fdcda7)."""
    task = db.get_task(task_id)
    if not task:
        raise Refusal(f"no such task {task_id}")
    here = _self_host()
    task_host = task.get("host")
    if task_host != here:
        raise Refusal(f"task {task_id} is on host {task_host!r}, this host is {here!r}")
    return task


def _slim_task(task_id: str) -> dict:
    row = db.get_task(task_id) or {}
    return {k: row.get(k) for k in ("id", "status", "pid", "branch")}


def _worktrees_root() -> Path:
    return Path(config.host(_self_host()).get("worktrees") or ROOT / "worktrees")


# ---------------------------------------------------------------------------
# probe
# ---------------------------------------------------------------------------

class _MemoryStatusEx(ctypes.Structure):
    """MEMORYSTATUSEX for GlobalMemoryStatusEx (64 bytes). Defined on every OS
    so a test can pin its layout without Windows."""
    _fields_ = [
        ("dwLength", ctypes.c_uint32), ("dwMemoryLoad", ctypes.c_uint32),
        ("ullTotalPhys", ctypes.c_uint64), ("ullAvailPhys", ctypes.c_uint64),
        ("ullTotalPageFile", ctypes.c_uint64), ("ullAvailPageFile", ctypes.c_uint64),
        ("ullTotalVirtual", ctypes.c_uint64), ("ullAvailVirtual", ctypes.c_uint64),
        ("ullAvailExtendedVirtual", ctypes.c_uint64),
    ]


def _win_avail_phys_bytes() -> int | None:
    """Free physical RAM on Windows, or None when the call is not there
    (`ctypes.windll` is missing on every other OS)."""
    status = _MemoryStatusEx()
    status.dwLength = ctypes.sizeof(status)
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
        return None
    return int(status.ullAvailPhys)


def _ram_free_gb() -> float | None:
    try:
        if _is_windows():
            avail = _win_avail_phys_bytes()
            return None if avail is None else round(avail / 1024 ** 3, 1)
        if sys.platform.startswith("linux"):
            for line in Path("/proc/meminfo").read_text().splitlines():
                if line.startswith("MemAvailable:"):
                    return round(int(line.split()[1]) / 1024 / 1024, 1)  # kB
        elif sys.platform == "darwin":
            out = subprocess.run(["vm_stat"], capture_output=True, text=True,
                                 timeout=10).stdout
            page = int(re.search(r"page size of (\d+) bytes", out).group(1))
            pages = sum(int(re.search(rf"Pages {name}:\s+(\d+)\.", out).group(1))
                        for name in ("free", "inactive", "speculative"))
            return round(pages * page / 1024 ** 3, 1)
    except Exception:
        return None
    return None


def _git_version() -> str | None:
    try:
        r = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=str(ROOT),
                           capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return None
    return (r.stdout.strip() or None) if r.returncode == 0 else None


def _fill_facts() -> dict:
    """Lightweight resource readings; missing sensors stay unknown.

    No process enumeration or application probes, especially on winbox.
    """
    facts = {"ram_total_gb": None, "ram_free_gb": None, "cpu_pct": None,
             "disk_total_gb": None, "free_gb": None}
    try:
        volume = "C:/" if _is_windows() else (
            "/System/Volumes/Data" if sys.platform == "darwin" else "/")
        disk = shutil.disk_usage(volume)
        facts.update(disk_total_gb=disk.total / 1024 ** 3,
                     free_gb=disk.free / 1024 ** 3)
    except OSError:
        pass
    try:
        if _is_windows():
            script = ("$m=Get-CimInstance Win32_OperatingSystem; "
                      "$c=Get-CimInstance Win32_Processor; "
                      "@{total=$m.TotalVisibleMemorySize; free=$m.FreePhysicalMemory; "
                      "cpu=($c | Measure-Object LoadPercentage -Average).Average} "
                      "| ConvertTo-Json -Compress")
            r = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive",
                                "-Command", script], capture_output=True, text=True,
                               timeout=5, check=True)
            values = json.loads(r.stdout)
            facts.update(ram_total_gb=float(values["total"]) / 1024 ** 2,
                         ram_free_gb=float(values["free"]) / 1024 ** 2,
                         cpu_pct=float(values["cpu"]))
        elif sys.platform == "darwin":
            total = float(subprocess.run(
                ["sysctl", "-n", "hw.memsize"], capture_output=True, text=True,
                timeout=2, check=True).stdout) / 1024 ** 3
            pressure = subprocess.run(["memory_pressure"], capture_output=True,
                                      text=True, timeout=2, check=True).stdout
            free_pct = float(re.search(r"free percentage:\s*([\d.]+)%", pressure).group(1))
            facts.update(ram_total_gb=total, ram_free_gb=total * free_pct / 100)
        else:
            memory = dict(line.split(":", 1) for line in
                          Path("/proc/meminfo").read_text().splitlines())
            # Free RAM is the old probe's MemAvailable reading (set below), one source.
            facts["ram_total_gb"] = float(memory["MemTotal"].split()[0]) / 1024 ** 2
    except Exception:
        # A probe never fails over a reading (same rule as _cpu_facts).
        pass
    if facts["ram_free_gb"] is None:
        # Keep the old probe's reading: the winbox 4 GB floor depends on it.
        facts["ram_free_gb"] = _ram_free_gb()
    if not _is_windows():
        _, load = _cpu_facts()
        facts["cpu_pct"] = None if load is None else load * 100
    return facts


def _running_workers(host: str) -> int:
    with db.get_conn(readonly=True) as conn:
        rows = conn.execute(
            "SELECT pid FROM tasks WHERE host=? AND status='in_progress'", (host,)
        ).fetchall()
    return sum(1 for r in rows if _pid_is_alive(r["pid"]))


def _cpu_facts() -> tuple[int | None, float | None]:
    """(cpus, load_per_core) for the router (PLAN-auto-dispatch H1).

    load_per_core is the 1-minute loadavg over the core count, 2 places. None
    on Windows (no loadavg) or on any error; a probe never fails over a load
    reading. Load per core, not raw load, so a 4-core and a 16-core box rank
    on the same scale.
    """
    try:
        cpus = os.cpu_count()
    except Exception:
        return None, None
    if not cpus or _is_windows():
        return cpus or None, None
    try:
        return cpus, round(os.getloadavg()[0] / cpus, 2)
    except Exception:
        return cpus, None


# launchd and systemd give a short PATH (no ~/.local/bin, no /opt/homebrew/bin), so the Mac
# publisher reported runners [] and every Mac spawn was refused "no usable runner" (5 Nov).
_RUNNER_DIRS = ("~/.local/bin", "/opt/homebrew/bin", "/usr/local/bin", "~/.npm-global/bin", "~/bin")


def _installed_runners() -> list[str]:
    extra = os.pathsep.join(os.path.expanduser(d) for d in _RUNNER_DIRS)
    path = os.environ.get("PATH", "") + os.pathsep + extra
    return sorted(n for n in ("claude", "codex", "agy") if shutil.which(n, path=path))


# W4.4 (task-49f70bc6): `provides` measured on the node, never read from
# hosts.yaml. Each detector answers one capability with a bool. Bounded: every
# child has an argv list, no shell, no stdin and PROBE_CHILD_TIMEOUT_S, and a
# detector that raises (or whose child hangs) is left out of the list and named
# once in `probe_errors`; nothing here can fail the probe.
#
# A signed-in runner is read off the credential file's existence and size from
# os.stat. The file is never opened, read, hashed or printed
# (tests/test_w44_probe_provides.py pins that with an open() that explodes).
PROBE_CHILD_TIMEOUT_S = 5
_NODE_MIN_MAJOR = 20
_NODE_VERSION_RE = re.compile(r"v(\d{1,4})\.")


def _is_file(path: Path) -> bool:
    try:
        return path.is_file()
    except OSError:
        return False


def _file_has_content(path: Path) -> bool:
    """Exists, is a regular file, size > 0. os.stat only: never opens `path`."""
    try:
        st = path.stat()
    except OSError:
        return False
    return stat.S_ISREG(st.st_mode) and st.st_size > 0


def _windows_env_dirs(*names: str) -> list[Path]:
    """Each named env var that is set and non-empty, as a Path. An unset one is
    skipped: Path('') / 'x' would be a relative path under the working dir."""
    return [Path(v) for v in (os.environ.get(n) for n in names) if v]


def _chrome_candidates() -> list[Path]:
    home = Path.home()
    if _is_windows():
        tails = (Path("Google/Chrome/Application/chrome.exe"),
                 Path("Chromium/Application/chrome.exe"))
        return [d / t for d in _windows_env_dirs("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA")
                for t in tails]
    if _os_name() == "darwin":
        apps = (Path("Google Chrome.app/Contents/MacOS/Google Chrome"),
                Path("Chromium.app/Contents/MacOS/Chromium"))
        return [root / a for root in (Path("/Applications"), home / "Applications") for a in apps]
    named = ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "chrome")
    found = [Path(p) for p in (shutil.which(n) for n in named) if p]
    return found + [Path("/opt/google/chrome/chrome"), Path("/snap/bin/chromium")]


def _has_chrome() -> bool:
    return any(_is_file(p) for p in _chrome_candidates())


def _child_exit(argv: list[str], want_stdout: bool = False) -> tuple[int, str]:
    """(exit code, stdout) of a bounded child. stderr and stdin are /dev/null; with
    `want_stdout` False stdout is too, so no pipe stays open if a grandchild
    outlives the timeout."""
    r = subprocess.run(
        argv, stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        stdout=subprocess.PIPE if want_stdout else subprocess.DEVNULL,
        text=True, timeout=PROBE_CHILD_TIMEOUT_S,
    )
    return r.returncode, (r.stdout or "") if want_stdout else ""


def _has_ffmpeg() -> bool:
    exe = shutil.which("ffmpeg")
    return bool(exe) and _child_exit([exe, "-version"])[0] == 0


def _has_gpu() -> bool:
    """An NVIDIA GPU: nvidia-smi exits 0 and lists one. A driver with no device is
    not a GPU. macOS Metal is not reported (the task says only nvidia)."""
    exe = shutil.which("nvidia-smi")
    if not exe:
        return False
    code, out = _child_exit([exe, "-L"], want_stdout=True)
    return code == 0 and any(ln.startswith("GPU ") for ln in out.splitlines())


def _has_node20() -> bool:
    exe = shutil.which("node")
    if not exe:
        return False
    code, out = _child_exit([exe, "--version"], want_stdout=True)
    m = _NODE_VERSION_RE.match(out.strip()) if code == 0 else None
    return bool(m) and int(m.group(1)) >= _NODE_MIN_MAJOR


def _playwright_browsers_dir() -> Path | None:
    override = os.environ.get("PLAYWRIGHT_BROWSERS_PATH")
    if override:
        # "0" makes Playwright keep browsers inside node_modules: no fixed folder.
        return None if override == "0" else Path(override)
    if _is_windows():
        base = _windows_env_dirs("LOCALAPPDATA")
        return base[0] / "ms-playwright" if base else None
    if _os_name() == "darwin":
        return Path.home() / "Library" / "Caches" / "ms-playwright"
    return Path.home() / ".cache" / "ms-playwright"


def _has_playwright_chromium() -> bool:
    """The browsers folder holds a chromium build (`chromium-<n>`). A folder with
    only firefox/webkit in it does not provide playwright_chromium."""
    folder = _playwright_browsers_dir()
    try:
        return folder is not None and any(folder.glob("chromium*"))
    except OSError:
        return False


def _claude_credentials() -> Path:
    return Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude") / ".credentials.json"


# macOS keeps the Claude Code login in the Keychain, not in .credentials.json.
# Signed in is read without the secret, two ways, in this order:
#   1. `claude auth status --json`: the `loggedIn` boolean only. Its output also
#      carries an email and an org name, so it is parsed in place and only the
#      boolean leaves this function; nothing is logged or returned from it.
#   2. the Keychain item's presence: `security find-generic-password -s <service>`
#      with no -w and no -g (either would print the secret). Attributes only;
#      the exit code is the whole answer, stdout and stderr go to /dev/null.
# tests/test_mesh_followups.py fails if a -w or -g ever reaches an argv here.
_SECURITY_BIN = "/usr/bin/security"
_CLAUDE_KEYCHAIN_SERVICE = "Claude Code-credentials"


def _claude_logged_in_per_cli() -> bool | None:
    """`loggedIn` from `claude auth status --json`; None when the CLI cannot
    answer (not on PATH, hung, failed to start, output that is not that JSON)."""
    exe = shutil.which("claude")
    if not exe:
        return None
    try:
        _, out = _child_exit([exe, "auth", "status", "--json"], want_stdout=True)
        logged_in = json.loads(out).get("loggedIn")
    except (OSError, ValueError, AttributeError, subprocess.SubprocessError):
        return None
    return logged_in if isinstance(logged_in, bool) else None


def _claude_signed_in() -> bool:
    if _os_name() != "darwin":
        return _file_has_content(_claude_credentials())
    per_cli = _claude_logged_in_per_cli()
    if per_cli is not None:
        return per_cli
    if os.environ.get("CLAUDE_CONFIG_DIR"):
        # A custom config dir may keep its login under another Keychain item;
        # the default service could then answer for a different login.
        return _file_has_content(_claude_credentials())
    return _child_exit([_SECURITY_BIN, "find-generic-password", "-s", _CLAUDE_KEYCHAIN_SERVICE])[0] == 0


def _codex_credentials() -> Path:
    return Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex") / "auth.json"


def _agy_credentials() -> Path:
    return Path.home() / ".gemini" / "antigravity-cli" / "antigravity-oauth-token"


def _agy_credential_paths() -> tuple[Path, Path]:
    cli_dir = Path.home() / ".gemini" / "antigravity-cli"
    return (cli_dir / "antigravity-oauth-token", cli_dir / "antigravity-oauth-token-unified")


# In the order the probe reports them. `os` is handled apart (it always answers).
_PROVIDES_DETECTORS = (
    ("chrome", _has_chrome),
    ("ffmpeg", _has_ffmpeg),
    ("gpu", _has_gpu),
    ("node20", _has_node20),
    ("playwright_chromium", _has_playwright_chromium),
    ("runner_claude", _claude_signed_in),
    ("runner_codex", lambda: _file_has_content(_codex_credentials())),
    ("runner_agy", lambda: any(_file_has_content(p) for p in _agy_credential_paths())),
)


def _measure_provides() -> tuple[list[str], list[str]]:
    """(provides_measured, probe_errors). The OS family is always first:
    `macos`, `linux` or `windows`. An error entry is `<name>: <ExceptionType>`
    and nothing else, so a path or a message cannot leak through it."""
    os_family = {"darwin": "macos"}.get(_os_name(), _os_name())
    measured, errors = [os_family], []
    for name, detect in _PROVIDES_DETECTORS:
        try:
            if detect():
                measured.append(name)
        except Exception as e:  # incl. subprocess.TimeoutExpired: absent, not a failed probe
            errors.append(f"{name}: {type(e).__name__}")
    return measured, errors


LOCAL_CAPACITY_TIMEOUT_S = 4.0


def _unknown_local_capacity(host: str, err: str) -> dict:
    return {
        "host": host, "task_workers": None, "ph_rooms": None, "ph_idle": None,
        "shadow_tabs": None, "shadow_idle": None, "clevel_rooms": None,
        "pm_rooms": None, "asleep_rooms": 0, "unknown_rooms": 0,
        "unclaimed_running_count": 0,
        "timer_jobs": None, "timer_other": None, "rooms": [],
        "slots_min": 0, "slots_used": None,
        "complete": False, "unknown": True, "note": "",
        "sources": {"tasks": err, "hub_presence": err, "paseo_presence": err, "timers": err},
        "errors": [err],
    }


def _local_capacity(host: str, timeout_s: float = LOCAL_CAPACITY_TIMEOUT_S) -> dict:
    """Honest local running-work count for `verb_probe` (ORG-283133 S4).

    Bounded by `timeout_s` (4 s by default) in a daemon thread so a slow Paseo
    or systemctl call never pushes the probe over `router.probe_timeout_s` (10 s)
    and never blocks process exit. Never writes into `probe_errors` (which
    belongs to `_measure_provides` capability detectors).
    """
    import threading

    done = threading.Event()
    box: dict = {}

    def _run() -> None:
        try:
            from lib import capacity as _capacity
            box["result"] = _capacity.local_capacity(host)
        except Exception as exc:  # noqa: BLE001 -- capacity read must not fail the probe
            box["error"] = f"local_capacity_error:{type(exc).__name__}"
        finally:
            done.set()

    t = threading.Thread(target=_run, name=f"local-capacity-{host}", daemon=True)
    t.start()
    if not done.wait(max(0.0, float(timeout_s))):
        return _unknown_local_capacity(host, "local_capacity_timeout")
    if "error" in box:
        return _unknown_local_capacity(host, box["error"])
    return box.get("result") or _unknown_local_capacity(host, "local_capacity_empty")


def verb_probe() -> dict:
    host = _self_host()
    cpus, load_per_core = _cpu_facts()
    provides_measured, probe_errors = _measure_provides()
    facts = {
        "host": host,
        "os": _os_name(),
        "agents_root": str(ROOT),
        "running": _running_workers(host),
        "version": _git_version(),
        "cpus": cpus,
        "load_per_core": load_per_core,
        "runners": _installed_runners(),
        # W4.4: measured here, not from hosts.yaml. Reported only; it is not
        # written to the `hosts` row (the router's merge is a separate change).
        "provides_measured": provides_measured,
        "probe_errors": probe_errors,
        "local_capacity": _local_capacity(host),
    }
    facts.update(_fill_facts())
    if _is_windows():
        try:
            from tools.spawn_ph import ceo_hold_refusal
            facts["ceo_hold"] = bool(ceo_hold_refusal())
        except Exception as e:  # noqa: BLE001 — the hold read must not cost the whole probe
            probe_errors.append(f"ceo_hold: {type(e).__name__}")
    # Probe fields only. `status` is left alone on purpose: it is the join
    # state machine's (pending_identity -> online), not a measurement.
    base_fields = dict(
        probed_at=db.now_iso(), free_gb=facts["free_gb"],
        ram_free_gb=facts["ram_free_gb"], running=facts["running"],
        version=facts["version"], cpus=facts["cpus"],
        load_per_core=facts["load_per_core"], runners=facts["runners"],
    )
    # Write Phase 3 totals only when those columns exist on `hosts` (works both before and after DDL).
    cpu_pct = facts.get("cpu_pct")
    if cpu_pct is None and facts.get("load_per_core") is not None:
        cpu_pct = round(float(facts["load_per_core"]) * 100.0, 1)
    total_candidates = {
        "ram_total_gb": facts.get("ram_total_gb"),
        "disk_total_gb": facts.get("disk_total_gb"),
        "cpu_pct": cpu_pct,
    }
    try:
        present = db.host_table_columns()
    except Exception:  # noqa: BLE001 -- never break probe if schema check fails
        present = set()
    extra_fields = {k: v for k, v in total_candidates.items() if k in present}
    try:
        db.upsert_host(host, **base_fields, **extra_fields)
    except Exception as exc:
        msg = str(exc).lower()
        if extra_fields and (
            type(exc).__name__ == "UndefinedColumn"
            or getattr(exc, "sqlstate", None) == "42703"
            or "no such column" in msg
            or ("column " in msg and "does not exist" in msg)
        ):
            db.upsert_host(host, **base_fields)
        else:
            raise
    try:
        from tools import token_collect
        token_collect.maybe_tick(min_interval_s=300, host=host)
    except Exception:
        pass
    return facts


def verb_kit() -> dict:
    """This host's KIT facts (OrgMesh P7), for a peer that has no admin `ssh`
    alias: the Mac reports its kit through here instead of a remote shell.

    Read-only. tools.mesh_check.kit_facts is called with no `fetch`, so the
    git facts describe the last fetched origin/main, and with no path
    overrides: the verb takes no arguments, so the caller cannot point it at
    a directory. Nothing is written beyond the audit row every verb leaves.
    """
    from tools import mesh_check  # lazy: a large module no other verb needs
    host = mesh_check._running_host_guess(mesh_check.ROOT) or _self_host()
    return mesh_check.kit_facts(host=host)


# ---------------------------------------------------------------------------
# workers
# ---------------------------------------------------------------------------

def verb_pid_alive(task_id: str) -> dict:
    task = _task_on_this_host(task_id)
    pid = task.get("pid")
    return {"task_id": task_id, "pid": pid, "alive": _pid_is_alive(pid)}


def _json_list(value: object) -> list:
    try:
        out = json.loads(value or "[]")
    except (TypeError, ValueError):
        return []
    return out if isinstance(out, list) else []


def _windows_spawn_gate(task: dict) -> None:
    """The checks delegate_task runs before a spawn, read-only, for the win32
    path that does not call delegate_task (W2.7, task-42fdcda7). The hub's
    delegate_task ran them and took the path locks before it dispatched, so on
    the normal path they pass. They stop a caller holding the org_dispatch key
    from starting a pending row the hub never gated: one with an unfinished
    dependency, whose touches overlap a task already in flight, or on a box
    below the disk floor (F3b). Locks stay the hub's to take; nothing here
    writes. The row's host is checked before this, by _task_on_this_host."""
    tid = task["id"]
    deps =[d for d in _json_list(task.get("depends_on")) if isinstance(d, str)]
    unmet = db.unmet_dependencies(deps) if deps else []
    if unmet:
        raise Refusal(f"task {tid} has unfinished dependencies: "
                      + ", ".join(f"{u['id']}({u['status']})" for u in unmet[:5]))
    touches = [p for p in _json_list(task.get("touches")) if isinstance(p, str)]
    conflicts = db.find_conflicts(task["project"], touches, exclude_task=tid) if touches else []
    if conflicts:
        raise Refusal(f"task {tid} overlaps tasks in flight: "
                      + ", ".join(str(c.get("task_id")) for c in conflicts[:5]))
    _windows_disk_floor_gate(task)


def _nearest_existing(path: Path) -> Path:
    """`path`, or its closest ancestor that exists: the worktrees root is made by
    the launcher, so on a first spawn it is not there yet and disk_usage raises.
    The ancestor is on the same drive."""
    for candidate in (path, *path.parents):
        if candidate.exists():
            return candidate
    return path


def _windows_disk_floor_gate(task: dict) -> None:
    """W2.7 F3b: the disk floor delegate_task applies before a spawn, re-checked
    here because the win32 path never calls delegate_task. Same reading seam
    (delegate._free_gb), same floor (delegate._disk_orange_floor_gb, the
    `gauge.orange` key of config/storage-policy.yaml), same strict `<`, same
    scope rule (delegate._scope_applies "disk_floor"). Measured on the drive
    that will hold the worktree. A refusal leaves the row pending: delegate's
    queue-for-disk is the hub's to do. The browser cap stays the hub's too.
    A free-space read that fails is a refusal, not a pass: this is a guard."""
    from tools import delegate
    if not delegate._scope_applies("disk_floor", task.get("owner_cto")):
        return
    where = _nearest_existing(_worktrees_root())
    floor_gb = delegate._disk_orange_floor_gb()
    try:
        free_gb = delegate._free_gb(str(where))
    except OSError as e:
        raise Refusal(f"spawn_worker: cannot read free disk on {_show(where)}: {type(e).__name__}")
    if free_gb < floor_gb:
        raise Refusal(f"disk red on {_self_host()}: {free_gb:.1f} GB free < {floor_gb:.1f} GB "
                      f"floor (storage-policy gauge.orange), spawn refused")


def verb_spawn_worker(task_id: str) -> dict:
    task = _task_on_this_host(task_id)
    if task["status"] != "pending":
        raise Refusal(f"task {task_id} is {task['status']}, spawn_worker needs pending")
    if _is_windows():
        _windows_spawn_gate(task)
        _spawn_worker_windows(task)
    else:
        from tools import delegate
        asyncio.run(delegate.delegate_task(task_id, host=_self_host()))
    row = _slim_task(task_id)
    # delegate_task returns normally for a spawn it queued or blocked
    # (disk floor, blocked_host, conflict); only in_progress means a worker.
    if row["status"] != "in_progress":
        raise Failure(f"task {task_id} is {row['status']} after spawn, not in_progress")
    return row


def verb_kill_worker(task_id: str) -> dict:
    _task_on_this_host(task_id)
    from tools import worker_reap
    result = worker_reap.close_dev(
        task_id, reason=f"node_dispatch kill_worker from {_caller() or 'local'}"
    )
    if result.get("refused"):
        raise Refusal(f"close_dev refused: {result['refused']}")
    return result


def verb_publish_branch(task_id: str, metadata: str | None = None) -> dict:
    if metadata is not None:
        from tools import remote_maintenance
        if remote_maintenance.decode(metadata).get('id') != task_id:
            raise Refusal('metadata task mismatch')
        return remote_maintenance.publish(metadata)
    task = _task_on_this_host(task_id)
    if task["status"] != "review":
        raise Refusal(f"task {task_id} is {task['status']}, publish_branch needs review")
    branch = task.get("branch") or ""
    if not BRANCH_RE.fullmatch(branch) or not branch.endswith(f"-{task_id}"):
        raise Refusal(f"task branch {_show(branch)} is not this task's agent branch")
    if not task.get("worktree"):
        raise Refusal(f"task {task_id} has no worktree")
    worktree = Path(task["worktree"]).resolve()
    if _worktrees_root().resolve() not in worktree.parents:
        raise Refusal(f"worktree {_show(worktree)} is outside the worktrees root")
    if not worktree.is_dir():
        raise Refusal(f"worktree {_show(worktree)} does not exist")
    from tools.remote_maintenance import outgoing_check
    # Checks the outgoing history, then pushes from the same checked repository
    # to the URL the hub holds: never the base branch (BRANCH_RE forces
    # agent/...), never --force, and a git failure comes back redacted.
    outgoing_check(worktree, branch, push=True)
    return {"task_id": task_id, "branch": branch, "pushed": True}


# ---------------------------------------------------------------------------
# C-level sessions
# ---------------------------------------------------------------------------

def _start_clevel_iterm(role: str, resume_sid: str | None) -> dict:
    """Mac: the launcher runners/mac_agent.do_spawn already uses, plus --resume
    (both scripts translate it to `claude -r <uuid>` or refuse)."""
    script = ROOT / "scripts" / ("spawn-cto.sh" if role == "cto" else "spawn-cxo.sh")
    if not script.exists():
        raise Failure(f"missing {script.name}")
    cmd = ["bash", str(script)] + ([] if role == "cto" else ["--role", role])
    if resume_sid:
        cmd += ["--resume", resume_sid]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True,
                           timeout=SPAWN_SCRIPT_TIMEOUT_S, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError) as e:
        raise Failure(f"spawn failed: {e}")
    if r.returncode != 0:
        raise Failure(f"spawn exit {r.returncode}: "
                      f"{(r.stderr or r.stdout).strip()[:200]}")
    m = re.search(r"id=([0-9a-f]{8})", r.stdout)
    return {"role": role, "via": script.name,
            "session_id": m.group(1) if m else None, "resumed_from": resume_sid}


def _start_clevel_tmux(role: str, resume_sid: str | None) -> dict:
    """Linux: spawn-cxo.sh ends in osascript, so it cannot run here. Same
    command runners/relay_mcp_server.spawn_c_level runs on Contabo, in tmux."""
    from tools import clevel_gate, session_status, tmux_session
    # Org restructure P2 (ORG_SINGLE_CLEVEL): answer early; the launcher re-checks.
    # No session id: the resumed conversation starts under a NEW id, so the
    # session being resumed counts as another live one (it must not run twice).
    why = clevel_gate.refusal(role)
    if why:
        raise Refusal(why)
    launcher = ROOT / "scripts" / "cxo-claude.sh"
    if not launcher.exists():
        raise Failure(f"missing {launcher.name}")
    claude_args = ""
    if resume_sid:
        # A short id must never reach `claude -r`: it opens a fresh session
        # and reports success (task-a98788d7).
        target = (session_status.resume_target(role, resume_sid) or "").strip()
        if not session_status.UUID_RE.fullmatch(target):
            raise Refusal(f"no resumable UUID for {role}-{resume_sid}")
        claude_args = f" -r {target}"
    sid = uuid.uuid4().hex[:8]
    name = f"{role}-{sid}"
    cmd = (f"export CXO_SESSION_ID={sid} && "
           f"exec bash {shlex.quote(str(launcher))} --role {shlex.quote(role)}{claude_args}")
    try:
        tmux_session.create(name, ROOT, cmd)
    except Exception as e:
        raise Failure(f"tmux spawn failed: {e}")
    dismissed = True
    try:
        time.sleep(SPAWN_PROMPT_DELAY_S)
        subprocess.run([tmux_session.tmux_bin(), "send-keys", "-t", name, "Escape"],
                       capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        dismissed = False
    return {"role": role, "via": "tmux", "session_id": sid, "tmux_session": name,
            "resumed_from": resume_sid, "prompt_dismissed": dismissed}


# Everything that is formatted into a PowerShell string below is checked against
# this first. It is deliberately narrow: no quote, backtick, dollar sign,
# semicolon, ampersand, parenthesis or control character, so a value cannot end
# the single-quoted literal it sits in. A repo path outside it is refused, not
# escaped.
_PS_SAFE_RE = re.compile(r"[A-Za-z0-9_.:\\/ -]{1,300}")
# The same set plus the double quote that wraps the launcher path in the
# scheduled task's argument string.
_PS_ARGUMENT_RE = re.compile(r'[A-Za-z0-9_.:\\/ "-]{1,600}')
_SCHTASK_START_WAIT_S = 20
_SCHTASK_TIMEOUT_S = 90


def _ps_safe(label: str, value: object) -> str:
    if not isinstance(value, str) or not _PS_SAFE_RE.fullmatch(value):
        raise Refusal(f"{label} {_show(value)} is not safe to hand to PowerShell")
    return value


def _run_powershell(script: str, timeout: float = _SCHTASK_TIMEOUT_S) -> subprocess.CompletedProcess:
    """One powershell.exe call, argv list. The script travels as -EncodedCommand
    (base64 of UTF-16LE), so no shell or command line ever re-parses it."""
    encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    return subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
         "-EncodedCommand", encoded],
        capture_output=True, text=True, timeout=timeout,
        stdin=subprocess.DEVNULL,
    )


def _one_shot_task_script(task_name: str, argument: str) -> str:
    """PowerShell for the pattern windows/spawn-worker.ps1 uses: an interactive
    one-shot scheduled task, so the process lands on the logged-in desktop
    (session 1) and not in the session 0 sshd gives us. Register, run, wait
    until it is Running, unregister (the running process is kept, as for
    spawn-worker's codex/agy launch). Both values are validated here again,
    whatever the caller did."""
    _ps_safe("task name", task_name)
    if not _PS_ARGUMENT_RE.fullmatch(argument):
        raise Refusal("task argument has a character PowerShell could act on")
    name = f"'{task_name}'"
    # Without -WorkingDirectory the task starts in C:\WINDOWS\system32: the PH's
    # claude then has no repo CLAUDE.md, no .claude and the wrong memory slug
    # (PH #5b17d4c7, 2026-10-17).
    workdir = _ps_safe("working directory", str(ROOT))
    return (
        "$ErrorActionPreference = 'Stop'; "
        "$me = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name; "
        f"$act = New-ScheduledTaskAction -Execute 'powershell.exe' -Argument '{argument}' "
        f"-WorkingDirectory '{workdir}'; "
        "$pri = New-ScheduledTaskPrincipal -UserId $me -LogonType Interactive -RunLevel Limited; "
        "$set = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries "
        "-DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Seconds 0); "
        f"Register-ScheduledTask -TaskName {name} -Action $act -Principal $pri "
        "-Settings $set -Force | Out-Null; "
        # try/finally (W2.7): with 'Stop', a Start-ScheduledTask that throws
        # would otherwise leave the task registered for anyone to re-run.
        f"try {{ Start-ScheduledTask -TaskName {name}; "
        f"$deadline = (Get-Date).AddSeconds({_SCHTASK_START_WAIT_S}); "
        f"while ((Get-Date) -lt $deadline -and (Get-ScheduledTask -TaskName {name}).State "
        "-ne 'Running') { Start-Sleep -Milliseconds 500 }; "
        f"$state = [string](Get-ScheduledTask -TaskName {name}).State }} "
        f"finally {{ Unregister-ScheduledTask -TaskName {name} -Confirm:$false "
        "-ErrorAction SilentlyContinue }; "
        "if ($state -ne 'Running') { throw \"task state is $state, not Running\" }; "
        "Write-Output \"STARTED $state\""
    )


def _start_clevel_schtask(role: str, resume_sid: str | None) -> dict:
    """Windows: windows/cxo-claude.ps1 (W3.2) from a one-shot interactive
    scheduled task. Same result shape as _start_clevel_tmux.

    The id is passed as `-Session <sid>` because that is the only way the
    launcher takes one, and it is how the caller learns which session it started.
    That is the launcher's ephemeral shape: it does not write the
    `<role>-active` pointer, so a letter to this session names it by
    `to_session`; a role-only letter finds nothing until the pointer exists."""
    from tools import session_status
    launcher = ROOT / "windows" / "cxo-claude.ps1"
    if not launcher.exists():
        raise Failure(f"missing {launcher.name}")
    if role not in config.live_c_level_roles():
        raise Refusal(f"start_clevel: unknown role {_show(role)}")
    resume_args = ""
    if resume_sid:
        # Same rule as the tmux path: a short id must never reach `claude`.
        if not SESSION_ID_RE.fullmatch(resume_sid):
            raise Refusal(f"start_clevel: malformed session id {_show(resume_sid)}")
        target = (session_status.resume_target(role, resume_sid) or "").strip()
        if not session_status.UUID_RE.fullmatch(target):
            raise Refusal(f"no resumable UUID for {role}-{resume_sid}")
        # `--resume`, not `-r`: PowerShell would bind `-r` as an abbreviation of
        # -Role / -RemainingArgs. cxo-claude.ps1 adds --fork-session for it.
        resume_args = f" --resume {target}"
    sid = uuid.uuid4().hex[:8]
    task_name = f"mooniex-cxo-{role}-{sid}"
    argument = (f'-NoProfile -ExecutionPolicy Bypass -File "{_ps_safe("launcher path", str(launcher))}" '
                f"-Role {role} -Session {sid}{resume_args}")
    script = _one_shot_task_script(task_name, argument)
    try:
        r = _run_powershell(script)
    except (OSError, subprocess.SubprocessError) as e:
        raise Failure(f"scheduled task launch failed: {e}")
    if r.returncode != 0 or "STARTED" not in (r.stdout or ""):
        raise Failure(f"scheduled task exit {r.returncode}: "
                      f"{(r.stderr or r.stdout).strip()[:200]}")
    return {"role": role, "via": "schtask", "session_id": sid, "task_name": task_name,
            "resumed_from": resume_sid}


# ---------------------------------------------------------------------------
# spawn_worker on Windows
# ---------------------------------------------------------------------------
#
# delegate.delegate_task cannot start a worker on Windows: _spawn_local needs
# tmux and fails the row, and the launcher transport is linux-only. The hub has
# already done delegate_task's gating (dependencies, path locks, browser cap,
# disk floor) before it sent this verb, so what is left here is what
# delegate._spawn_remote does for a Windows host: render the launch arguments,
# run windows/spawn-worker.ps1, read its output, write the row. That script makes
# the one-shot interactive scheduled task itself (session 1), so nothing here
# starts claude directly.
#
# Every value below reaches PowerShell as a single-quoted literal, and a
# single-quoted literal is only ever ended by a quote. Each value is still held
# to its own allow-list first (the same rule as _ps_safe): a refusal, never an
# escape.
_PS_TOKEN_RE = re.compile(r"[A-Za-z0-9_.-]{1,64}")
_PS_REF_RE = re.compile(r"[A-Za-z0-9._/-]{1,100}")
_PS_REPO_URL_RE = re.compile(r"git@[A-Za-z0-9.-]{1,64}:[A-Za-z0-9._-]{1,64}/[A-Za-z0-9._-]{1,100}")
# 4000, not 600: a browser_operator's --allowed-tools list is ~1,500 characters
# (M8, 2026-10-14). The bound keeps the whole command under cmd.exe's 8191.
_PS_CLAUDE_ARGS_RE = re.compile(r"[A-Za-z0-9_.,: -]{0,4000}")
# ":" (worker names, CEO 2026-10-14) is plain text inside the single quotes it is passed in.
_PS_SESSION_NAME_RE = re.compile(r"[A-Za-z0-9_.#():+ -]{1,120}")
_PS_MODEL_RE = re.compile(r"[A-Za-z0-9_.:/-]{1,100}")
_WORKER_RUNNERS = ("claude", "codex", "agy")
_SPAWN_WORKER_TIMEOUT_S = 300  # delegate.REMOTE_LAUNCH_TIMEOUT_S: a clone can be slow

# spawn-worker.ps1 parameter -> the pattern its value must fullmatch, in the
# order they are passed. RunnerModel is added only when there is one.
_SPAWN_PARAMS = (
    ("Task", TASK_ID_RE), ("Project", _PS_TOKEN_RE), ("Role", _PS_TOKEN_RE),
    ("Branch", BRANCH_RE), ("Base", _PS_REF_RE), ("RepoUrl", _PS_REPO_URL_RE),
    ("RepoPath", _PS_SAFE_RE), ("WorktreeRoot", _PS_SAFE_RE),
    ("ClaudeArgs", _PS_CLAUDE_ARGS_RE), ("Model", _PS_TOKEN_RE),
    ("Effort", _PS_TOKEN_RE), ("SessionName", _PS_SESSION_NAME_RE),
    ("TaskFile", _PS_SAFE_RE), ("Runner", _PS_TOKEN_RE),
    ("RunnerModel", _PS_MODEL_RE), ("AgentsRoot", _PS_SAFE_RE),
)


def _spawn_worker_script(launcher: str, values: dict) -> str:
    """The PowerShell that runs spawn-worker.ps1 with `values`. Refuses, before
    it returns any text, a value that is not a string or is outside its pattern.
    `exit $LASTEXITCODE` hands the launcher's own exit code to the caller."""
    if not _PS_SAFE_RE.fullmatch(launcher):
        raise Refusal(f"launcher path {_show(launcher)} is not safe to hand to PowerShell")
    if values.get("Runner") not in _WORKER_RUNNERS:
        raise Refusal(f"runner {_show(values.get('Runner'))} is not one of {list(_WORKER_RUNNERS)}")
    parts = [f"& '{launcher}'"]
    for name, pattern in _SPAWN_PARAMS:
        if name == "RunnerModel" and not values.get(name):
            continue
        value = values.get(name)
        if not isinstance(value, str) or not pattern.fullmatch(value):
            raise Refusal(f"{name} {_show(value)} is not safe to hand to PowerShell")
        parts.append(f"-{name} '{value}'")
    return " ".join(parts) + "; exit $LASTEXITCODE"


def _spawn_worker_values(task: dict) -> dict:
    """What spawn-worker.ps1 needs for `task` on this Windows host, from the same
    delegate helpers _spawn_remote uses (no second copy of the branch, argument
    and URL rules). Nothing is run; a config problem is a refusal."""
    from tools import delegate
    host = _self_host()
    role, project_key = task["role"], task["project"]
    try:
        host_cfg = config.host(host)
        if host_cfg.get("os") != "windows":
            raise ValueError(f"host {host!r} is os={host_cfg.get('os')!r}, not windows")
        runner = (task.get("runner") or "claude").strip().lower()
        delegate._validate_runner(runner, host)
        proj = config.get_project(project_key)
        role_cfg = config.role(role)
        repo_url = delegate._ssh_remote_url(proj.get("remote") or "")
        repo_path = config.project_path_for_host(project_key, host)
        claude_args = delegate._render_remote_runner_args(role, host, runner)
        branch = delegate._runner_branch_name(runner, role, task["id"])
        worktree_root = host_cfg["worktrees"]
    except (ValueError, KeyError) as e:
        raise Refusal(f"spawn_worker: {e}")
    # The title is free text a person typed. Keep the readable part and cut the
    # rest; worker_session_name would only add "..." past 40 characters.
    title = session_names.windows_safe(task.get("title") or "", session_names.WORKER_JOB_MAX)
    return {
        "Task": task["id"], "Project": project_key, "Role": role, "Branch": branch,
        "Base": proj.get("default_branch"), "RepoUrl": repo_url, "RepoPath": repo_path,
        "WorktreeRoot": worktree_root,
        "ClaudeArgs": claude_args,
        "Model": role_cfg.get("model") or "sonnet",
        "Effort": role_cfg.get("effort") or "high",
        "SessionName": config.worker_session_name(
            host, role, task["id"], title,
            head=session_names.windows_safe(config.worker_head(task)),
            model=role_cfg.get("model") or "sonnet",
            lane=config.worker_lane(task)),
        "Runner": runner,
        "RunnerModel": str(task.get("runner_model") or ""),
        "AgentsRoot": str(ROOT),
        "_project": proj,
    }


def _spawn_worker_windows(task: dict) -> None:
    """Start `task`'s worker on this Windows host and write the row the way
    delegate._spawn_remote writes it: in_progress with the pid, blocked_host
    when the launcher says GitHub is unreachable, conflict when it refuses,
    failed for anything else. The caller reads the row back."""
    from runners.worker_init import _build_prompt
    task_id = task["id"]
    launcher = ROOT / "windows" / "spawn-worker.ps1"
    if not launcher.exists():
        raise Failure(f"missing {launcher.name}")
    values = _spawn_worker_values(task)
    proj = values.pop("_project")
    worktree = f"{values['WorktreeRoot']}\\{values['Project']}__{values['Role']}__{task_id}"
    task_file = ROOT / "state" / f".remote-task-{task_id}.md"
    values["TaskFile"] = str(task_file)
    # Built, and so validated, before the brief is written or anything runs.
    script = _spawn_worker_script(str(launcher), values)
    prompt = _build_prompt({**task, "branch": values["Branch"]}, proj, worktree)
    task_file.parent.mkdir(parents=True, exist_ok=True)
    task_file.write_text(prompt, encoding="utf-8")
    db.set_fields(task_id, spawned_at=db.now_iso(), host=_self_host(), actor=ACTOR)
    try:
        r = _run_powershell(script, timeout=_SPAWN_WORKER_TIMEOUT_S)
    except (OSError, subprocess.SubprocessError) as e:
        db.update_status(task_id, "failed", delegate_log=f"spawn failed: {e}", actor=ACTOR)
        return
    finally:
        task_file.unlink(missing_ok=True)
    lines = [ln.strip() for ln in (r.stdout or "").splitlines() if ln.strip()]
    route = next((ln for ln in lines if ln.startswith("GITHUB_SSH_ROUTE=unreachable")), None)
    if route is not None:
        # The launcher can print a pid even with a dead route: it must not stay.
        note = ""
        if lines and lines[-1].isdigit():
            try:
                k = subprocess.run(["taskkill", "/PID", lines[-1], "/T", "/F"],
                                   capture_output=True, text=True, timeout=30,
                                   stdin=subprocess.DEVNULL)
                note = f"; killed leaked pid {lines[-1]} (exit {k.returncode})"
            except (OSError, subprocess.SubprocessError) as e:
                note = f"; could not kill leaked pid {lines[-1]}: {str(e)[:100]}"
        db.update_status(task_id, "blocked_host", actor=ACTOR,
                         delegate_log=f"{route} -- git route from {_self_host()} dead{note}")
        return
    refused = next((ln for ln in lines if ln.startswith("SPAWN_REFUSED=")), None)
    if refused is not None:
        db.update_status(task_id, "conflict", actor=ACTOR,
                         delegate_log=f"spawn refused ({_self_host()}): "
                                      f"{refused[len('SPAWN_REFUSED='):]}")
        return
    if r.returncode != 0 or not lines:
        detail = _redact((r.stderr or r.stdout or "").strip())[:1000]
        db.update_status(task_id, "failed", actor=ACTOR,
                         delegate_log=f"spawn ({_self_host()}) failed: {detail}")
        return
    if not lines[-1].isdigit():
        db.update_status(task_id, "failed", actor=ACTOR,
                         delegate_log=f"spawn ({_self_host()}): unparseable pid line {lines[-1][:100]!r}")
        return
    db.update_status(
        task_id, "in_progress", pid=int(lines[-1]), host=_self_host(), worktree=worktree,
        branch=values["Branch"], assigned_agent=values["Role"], runner=values["Runner"],
        actor=ACTOR,
    )


# W2.7 F10 (task-42fdcda7, CTO decision): each session is a paid Claude
# session, so a looping or prompt-injected caller must not be able to start
# them without end. At most this many live sessions of one role per host; the
# next start_clevel is refused (exit 2). A session counts while
# state/locks/<role>-<sid>.lock holds a live pid (every launcher writes it:
# cxo-claude.sh, spawn-cto.sh, cxo-claude.ps1). The start itself holds a
# `locks` row for the role, so two calls cannot both count 2 and both launch.
# The launcher writes its lock file a few seconds after start_clevel returns
# (iTerm tab, tmux session, scheduled task), so a start that succeeds keeps the
# row for CLEVEL_LAUNCH_GRACE_S: a burst of starts cannot each count before the
# last one's lock exists. A refused or failed start frees the row at once.
MAX_LIVE_CLEVEL_PER_ROLE = 3
CLEVEL_START_CLAIM_TTL_S = 300  # above the slowest launch (script 120 s + prompt delay)
CLEVEL_LAUNCH_GRACE_S = 60


def _live_clevel_count(role: str) -> int:
    from tools import send_to_cxo
    prefix = f"{role}-"
    try:
        locks = [p for p in Path(send_to_cxo.LOCKS_DIR).glob("*.lock")
                 if p.stem.startswith(prefix) and SESSION_ID_RE.fullmatch(p.stem[len(prefix):])]
    except OSError:
        return 0
    live = 0
    for lock in locks:
        try:
            pid = int(lock.read_text(encoding="utf-8").strip())
        except (OSError, ValueError):
            continue
        if _pid_is_alive(pid):
            live += 1
    return live


def verb_start_clevel(role: str, resume_sid: str | None, probe: bool = False) -> dict:
    host = _self_host()
    if resume_sid:
        from tools import session_status
        try:
            row = session_status.get(role, resume_sid)
        except Exception as e:
            raise Failure(f"session host lookup failed: {e}") from e
        recorded_host = (row or {}).get("host")
        if recorded_host and recorded_host != host:
            raise Refusal(f"session {role}-{resume_sid} lives on {recorded_host}; resume it there")
        if not recorded_host and not (session_status.LOCKS / f"{role}-{resume_sid}.uuid").is_file():
            raise Refusal(f"session {role}-{resume_sid} has no host on record and no local .uuid; "
                          "resume it on the machine where it ran")
    key = f"clevel:{host}:{role}:start"
    token = _claim(key, CLEVEL_START_CLAIM_TTL_S)
    if token is None:
        raise Refusal(f"start_clevel: another {role} start is in progress on {host} "
                      f"(one start per role per {CLEVEL_LAUNCH_GRACE_S} s); try again shortly")
    try:
        live = _live_clevel_count(role)
        if live >= MAX_LIVE_CLEVEL_PER_ROLE:
            raise Refusal(f"start_clevel: {live} {role} sessions are already live on {host} "
                          f"(limit {MAX_LIVE_CLEVEL_PER_ROLE}); close one first")
        if _is_windows():
            result = _start_clevel_schtask(role, resume_sid)
        elif _os_name() == "darwin":
            result = _start_clevel_iterm(role, resume_sid)
        else:
            result = _start_clevel_tmux(role, resume_sid)
        if probe:
            sid = result["session_id"]
            if not isinstance(sid, str) or not SESSION_ID_RE.fullmatch(sid):
                raise Failure("probe launcher returned no valid session id")
            marker = {"role": role, "session_id": sid, "host": host,
                      "started_at": datetime.now(timezone.utc).isoformat(),
                      "tmux_session": result.get("tmux_session"), "via": result["via"]}
            path = MESH_PROBE_DIR / f"{role}-{sid}.json"
            result["probe_marker"] = False
            for _ in range(2):
                temp = path.with_suffix(f".{uuid.uuid4().hex}.tmp")
                try:
                    MESH_PROBE_DIR.mkdir(parents=True, exist_ok=True)
                    temp.write_text(json.dumps(marker), encoding="utf-8")
                    os.replace(temp, path)
                    result["probe_marker"] = True
                    break
                except OSError:
                    pass  # The session exists even when its marker cannot be written.
                finally:
                    try:
                        temp.unlink(missing_ok=True)
                    except OSError:
                        pass
    except BaseException:
        _release(key, token)
        raise
    _hold(key, token, CLEVEL_LAUNCH_GRACE_S)
    return result


def _parse_start_clevel(args: list[str]) -> tuple[str, str | None, bool]:
    probe = bool(args and args[-1] == "--probe")
    if probe:
        args = args[:-1]
    if len(args) not in (1, 3):
        raise Refusal("start_clevel takes <role> [--resume <sid>] [--probe]")
    if args[0] not in config.live_c_level_roles():
        raise Refusal(f"start_clevel: unknown role {_show(args[0])}")
    if len(args) == 1:
        return args[0], None, probe
    if args[1] != "--resume":
        raise Refusal(f"start_clevel: unexpected argument {_show(args[1])}")
    if not SESSION_ID_RE.fullmatch(args[2]):
        raise Refusal(f"start_clevel: malformed session id {_show(args[2])}")
    return args[0], args[2], probe


def _launch_ph_schtask(sid: str, args: list[str]) -> None:
    """Windows: run `powershell.exe <args>` (spawn_ph.windows_launcher_args) from
    a one-shot interactive scheduled task, the way _start_clevel_schtask runs the
    C-level launcher. A token with a character PowerShell could act on is
    refused, never escaped; a token with a space is wrapped in the double quotes
    the task's argument string allows."""
    tokens = []
    for token in args:
        if '"' in token or not _PS_ARGUMENT_RE.fullmatch(token):
            raise Refusal(f"spawn_ph: launch argument {_show(token)} is not safe to hand to PowerShell")
        tokens.append(f'"{token}"' if " " in token else token)
    script = _one_shot_task_script(f"mooniex-ph-{sid}", " ".join(tokens))
    try:
        r = _run_powershell(script)
    except (OSError, subprocess.SubprocessError) as e:
        raise Failure(f"scheduled task launch failed: {e}")
    if r.returncode != 0 or "STARTED" not in (r.stdout or ""):
        raise Failure(f"scheduled task exit {r.returncode}: "
                      f"{(r.stderr or r.stdout).strip()[:200]}")


def _launch_ph_tmux(sid: str, command: str) -> None:
    """Mac: start the Project Head as a detached tmux session running `command`, the
    string tools.spawn_ph.launch_command builds for spawn-ph.sh (scripts/cxo-claude.sh
    --role project_head, the PH env exported in it). Every value in it is a validated
    token and shlex-quoted there; nothing the caller sent reaches it. Then the same
    new-MCP-servers dismissal spawn() does, because nobody watches this pane."""
    from tools import spawn_ph, tmux_session
    name = f"{roles.PH_ROLE}-{sid}"
    try:
        tmux_session.create(name, spawn_ph.ROOT, command)
    except Exception as e:
        raise Failure(f"tmux spawn failed: {e}") from e
    spawn_ph.dismiss_mcp_screen(name)


def verb_spawn_ph(lane: str, owner_sid: str, project: str, runner: str = "tmux") -> dict:
    """Start a Project Head for C-level `lane`-`owner_sid` on this host (M13c).
    The gates, the claim and the owner record are tools.spawn_ph.spawn_from_mesh's.
    Windows: the window comes from a one-shot interactive scheduled task, which
    lands on the desktop and not in the session 0 sshd gives us; the CEO hold applies.
    Mac (ADR 0034): a detached tmux session, `via: "tmux"`; no CEO hold. Linux is
    refused: it spawns locally or by card. The dispatching side's C-level check
    (`python -m tools.spawn_ph mesh`) and the dispatch key are the authority for
    the owner; the verb takes no text for the brief.
    A 4th argument `paseo` (Mac only) starts it in the Paseo daemon, `via: "paseo"`;
    a node that predates it refuses the argument count."""
    if runner == "paseo" and _os_name() != "darwin" and not _is_windows():
        raise Refusal("spawn_ph runner paseo runs on mac and winbox only")
    if _is_windows():
        launch, windows, via = _launch_ph_schtask, True, "schtask"
    elif _os_name() == "darwin":
        launch, windows, via = _launch_ph_tmux, False, "tmux"
    else:
        raise Refusal("spawn_ph over the mesh runs on winbox and the Mac only; Linux spawns locally or by card")
    from tools import spawn_ph
    how = {"launch": launch, "windows": windows}
    if runner == "paseo":
        how, via = {"windows": _is_windows(), "runner": "paseo"}, "paseo"
    key = f"ph:{_self_host()}:{project.casefold()}:start"
    # This slot is what keeps two calls for one project from both passing the "already
    # held" check on Windows, where spawn_ph's flock is a no-op; on the Mac it also
    # spans the launch, which runs after that flock is released.
    token = _claim(key, CLEVEL_START_CLAIM_TTL_S)
    if token is None:
        raise Refusal(f"spawn_ph: another start of project {project} is in progress on this host")
    try:
        result = spawn_ph.spawn_from_mesh(project, lane, owner_sid, **how)
    except spawn_ph.Refused as e:
        raise Refusal(str(e)) from e
    finally:
        _release(key, token)
    return {**result, "via": via}


def verb_stop_clevel(role: str, sid: str) -> dict:
    from tools import send_to_cxo, session_name, session_status, tmux_session
    host = _self_host()
    path = MESH_PROBE_DIR / f"{role}-{sid}.json"
    refusal = (f"not a probe session started on {host}; "
               "stop_clevel only stops sessions started with --probe")
    try:
        marker = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise Refusal(refusal)
    if (marker.get("host"), marker.get("role"), marker.get("session_id")) != (host, role, sid):
        raise Refusal(refusal)
    try:
        started = datetime.fromisoformat(marker["started_at"])
        age = datetime.now(timezone.utc) - started
    except (KeyError, TypeError, ValueError) as e:
        raise Refusal("invalid probe started_at") from e
    if age > timedelta(hours=2):
        raise Refusal("stale probe marker; a human may be using it now")
    if _os_name() == "darwin":
        raise Refusal("stop_clevel is not built for darwin yet")
    stopped = False
    if _is_windows():
        try:
            pid = int((Path(send_to_cxo.LOCKS_DIR) / f"{role}-{sid}.lock").read_text().strip())
        except (FileNotFoundError, ValueError):
            pid = None
        if _pid_is_alive(pid):
            r = subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"],
                               capture_output=True, text=True, timeout=30)
            if r.returncode != 0 and _pid_is_alive(pid):
                raise Failure(f"taskkill failed: {r.stderr or r.stdout}")
            stopped = r.returncode == 0
    else:
        name = marker.get("tmux_session") or session_name.tmux_name(role, sid)
        if tmux_session.has_session(name):
            r = subprocess.run([tmux_session.tmux_bin(), "kill-session", "-t", name],
                               capture_output=True, text=True, timeout=30)
            if r.returncode != 0 and tmux_session.has_session(name):
                raise Failure(f"tmux kill-session failed: {r.stderr or r.stdout}")
            stopped = r.returncode == 0
    session_status.record_close(role, sid, "closed", note="mesh probe stopped")
    path.unlink()
    return {"role": role, "session_id": sid, "stopped": stopped,
            "detail": "stopped" if stopped else "already gone"}


# ---------------------------------------------------------------------------
# letters
# ---------------------------------------------------------------------------

def _session_live(name: str) -> bool:
    from tools import tmux_session
    try:
        return tmux_session.has_session(name)
    except OSError:  # no tmux on this box
        return False


def _clevel_session_live(role: str, sid: str) -> bool:
    """Is `<role>-<sid>` running here? tmux answers on POSIX. Windows has no
    tmux: windows/cxo-claude.ps1 writes state\\locks\\<role>-<sid>.lock holding
    the pid of the PowerShell that runs claude, so that pid is the answer.
    SomPong (coo) is tmux `sompong`, not `coo-<id>`: ask tmux_name()."""
    from tools import send_to_cxo, session_name
    from tools import paseo_ph  # a Paseo session has no pane: ask its daemon
    if paseo_ph.alive(sid, role=role):
        return True
    if not _is_windows():
        return _session_live(session_name.tmux_name(role, sid))
    try:
        pid = int((Path(send_to_cxo.LOCKS_DIR) / f"{role}-{sid}.lock").read_text().strip())
    except (OSError, ValueError):
        return False
    return _pid_is_alive(pid)


def _letter_sender(letter: dict) -> tuple[str, str]:
    from_role = letter.get("from_role") or "hub"
    from_sid = letter.get("from_session") or "node-dispatch"
    for label, value in (("from_role", from_role), ("from_session", from_sid)):
        if not _SAFE_TOKEN_RE.fullmatch(str(value)):
            raise ValueError(f"unsafe {label} {_show(value)}")
    return from_role, from_sid


WIN_WAKE_FLAG = "ORG_WIN_WAKE"


def _windows_wake(role: str, sid: str, from_role: str) -> dict:
    """W3.5 wiring, OFF unless ORG_WIN_WAKE is exactly "1" (CEO has not decided
    whether a wake may raise a window on his desktop and press Enter). Off: the
    W3.3 answer, `woke: False`, and agent_transport.wake_windows_tab is never
    called. On: its `woke` and `why`. The letter is already on disk, so a wake
    that fails or raises is `woke: False`, never a failed delivery. C-level
    letters only: a worker reads MAILBOX.md before every tool call."""
    if os.environ.get(WIN_WAKE_FLAG) != "1":
        return {"woke": False}
    from tools import agent_transport
    try:
        r = agent_transport.wake_windows_tab(f"{role}-{sid}", from_role.upper())
        return {"woke": r.get("woke") is True,
                "why": _redact(str(r.get("why", "")))[:MAX_ERROR_CHARS]}
    except Exception as e:
        return {"woke": False, "why": f"wake raised {type(e).__name__}"}


def _posix_wake(nudge) -> dict:
    """`woke` (bool), and `why` when False, for a POSIX letter. `nudge()` is the
    best-effort tmux wake; agent_transport.attempt_wake returns True only when
    the keys reached a live tmux session and every tmux call exited 0. The
    letter is already on disk, so a wake that fails or raises is `woke: False`,
    never a failed delivery."""
    try:
        woke = nudge()
    except Exception as e:
        return {"woke": False, "why": f"wake raised {type(e).__name__}"}
    if woke is True:
        return {"woke": True}
    if woke is False:
        return {"woke": False,
                "why": "tmux nudge not delivered (session gone or tmux refused the keys)"}
    return {"woke": False, "why": "wake reported no result"}


_QUIET_WHY = "a fyi or report letter does not wake a C-level box (its next prompt drains it)"


def _write_clevel_letter(letter: dict, role: str) -> dict:
    from tools import send_to_cxo
    sid = letter.get("to_session") or send_to_cxo._active_session_id(role)
    if sid and not _SAFE_TOKEN_RE.fullmatch(str(sid)):
        raise ValueError(f"unsafe to_session {_show(sid)}")
    # Gap C + Contabo #2: when a sender addresses `<role>-fresh` (or a C-level
    # session that ended), fall back to the hub's `<role>-active` session id so
    # delivery, wake, and escalation_watch's `from_sid == hub_sid` all align.
    if not sid or not _clevel_session_live(role, sid):
        active_sid = send_to_cxo._active_session_id(role)
        if (
            active_sid
            and active_sid != sid
            and _SAFE_TOKEN_RE.fullmatch(str(active_sid))
            and _clevel_session_live(role, active_sid)
        ):
            sid = active_sid
    if not sid:
        raise ValueError(f"no active {role} session on this host")
    from_role, from_sid = _letter_sender(letter)
    # A letter in a box nobody reads is lost while the hub says delivered.
    # runners/mac_agent.do_relay refuses the same way.
    if not _clevel_session_live(role, sid):
        raise ValueError(f"no live session {role}-{sid} on this host")
    # The sender's kind and prio, where the hub's row has them; a row without a kind is
    # known by its body's first word (`fyi · …`). Any holder of ORG_DB_URL can write a
    # row, so "order", the CEO's kind, is never taken from one.
    sent_kind = letter.get("kind") if letter.get("kind") in send_to_cxo.SENDER_KINDS else None
    sent_prio = letter.get("prio") if letter.get("prio") in mailbox.PRIOS else None
    kind = mailbox.letter_kind(sent_kind, letter["body"])
    if not mailbox.envelope_on():
        path = mailbox.send(role, sid, letter["body"], from_role, from_sid, **_letter_id_kw(letter))
        if not path.is_file():
            raise ValueError(f"letter not on disk after write: {path}")
        if not mailbox.wake_due(role, sid, kind=kind):   # flag off: held only for fyi/report
            return {"to": f"{role}-{sid}", "woke": False, "why": _QUIET_WHY}
        if _is_windows():
            return {"to": f"{role}-{sid}", **_windows_wake(role, sid, from_role)}
        # best effort, never changes the outcome (same rule as send_to_cxo)
        return {"to": f"{role}-{sid}",
                **_posix_wake(lambda: send_to_cxo.attempt_wake(role, sid, from_role.upper()))}
    # Envelope mail (ORG_MAIL_ENVELOPE on; org restructure P1). The letters row
    # carries no subject, so the body's first 80 characters stand in and the
    # result says so. A letter SomPong relayed for the CEO wakes at once
    # (urgent), but is not labelled an order here: the row's sender is
    # whatever its writer put in it (any holder of ORG_DB_URL), so only
    # runners/relay_mcp_server.relay_to_session, whose sender is pinned,
    # makes kind "order". A forged urgent costs one early wake, nothing more.
    body = letter["body"]
    subject, warning = mailbox.resolve_subject(letter.get("subject"), body)
    ceo = from_role == "secretary" and str(body).startswith("[CEO via SomPong]")
    prio = "urgent" if ceo else sent_prio or ("urgent" if kind in mailbox.URGENT_KINDS else "normal")
    path = mailbox.send(role, sid, body, from_role, from_sid, subject=subject,
                        kind=sent_kind or "message", prio=prio, **_letter_id_kw(letter))
    if not path.is_file():
        raise ValueError(f"letter not on disk after write: {path}")
    out: dict = {"to": f"{role}-{sid}"}
    if warning:
        out["warning"] = warning
    try:
        due = mailbox.wake_due(role, sid, prio, kind=kind)
    except Exception:
        due = True
    if not due:
        why = (_QUIET_WHY if mailbox.quiet_for(role, kind)
               else "deferred by ORG_WAKE_DEBOUNCE_S (the wake sweep fires it)")
        return {**out, "woke": False, "why": why}
    if _is_windows():
        woke = _windows_wake(role, sid, from_role)
    else:
        woke = _posix_wake(lambda: send_to_cxo.attempt_wake(role, sid, from_role.upper()))
    mailbox.note_wake(role, sid)
    return {**out, **woke}


def _append_worker_mailbox(task: dict, body: str, from_role: str, from_sid: str) -> dict:
    """Windows worker: one line appended to `<worktree>\\MAILBOX.md`, the file
    a remote worker reads before every tool call. Same contract as
    tools.send_to_worker._send_remote (append-only, UTF-8, line
    `<ISO-8601 UTC> | <from_role>-<from_sid> | <message on one line>`), verified
    by reading the last line back. Written here, on the box, not over ssh."""
    tid = task["id"]
    if not task.get("worktree"):
        raise ValueError(f"task {tid} has no worktree yet")
    worktree = Path(task["worktree"]).resolve()
    if _worktrees_root().resolve() not in worktree.parents:
        raise ValueError(f"worktree {_show(worktree)} is outside the worktrees root")
    if not worktree.is_dir():
        raise ValueError(f"worktree {_show(worktree)} does not exist")
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    line = f"{stamp} | {from_role}-{from_sid} | {' '.join(body.splitlines())}"
    path = worktree / "MAILBOX.md"
    # The worker owns its worktree, so it can plant MAILBOX.md as a symlink or
    # a hard link to any file its user can write, and the append would land
    # there. Refuse a link before opening, and check the opened file is the
    # plain file named MAILBOX.md in this worktree before writing to it.
    if path.is_symlink() or (path.exists() and path.resolve().parent != worktree):
        raise ValueError(f"MAILBOX.md for {tid} is a link, refusing to write through it")
    with open(path, "ab") as f:  # bytes: CRLF like Add-Content, no newline translation
        st = os.fstat(f.fileno())
        if (path.is_symlink() or st.st_nlink != 1
                or not os.path.samestat(st, os.lstat(path))):
            raise ValueError(f"MAILBOX.md for {tid} is a link, refusing to write through it")
        f.write((line + "\r\n").encode("utf-8"))
    lines = [ln for ln in path.read_text(encoding="utf-8", errors="replace").splitlines()
             if ln.strip()]
    if not lines or lines[-1].strip() != line.strip():
        raise ValueError(f"MAILBOX.md write for {tid} could not be verified")
    return {"to": f"{task['role']}-{tid}", "woke": False}


def _write_worker_letter(letter: dict, role: object) -> dict:
    """A letter for a worker on this host. `to_session` is its task id and the
    task row must say this role and this host: the row is the proof that a
    live worker owns the inbox, so a caller cannot aim a letter at an arbitrary
    mailbox path."""
    from tools import agent_transport
    tid = letter.get("to_session")
    if (not isinstance(role, str) or not _SAFE_TOKEN_RE.fullmatch(role)
            or not isinstance(tid, str) or not TASK_ID_RE.fullmatch(tid)):
        raise ValueError(f"to_role {role!r} is not a C-level role, "
                         f"and to_session {_show(tid)} is not a task id")
    task = db.get_task(tid)
    if not task:
        raise ValueError(f"no such task {tid}")
    if task.get("role") != role:
        raise ValueError(f"task {tid} has role {task.get('role')!r}, the letter is for {role!r}")
    here = _self_host()
    if task.get("host") != here:
        raise ValueError(f"task {tid} is on host {task.get('host')!r}, this host is {here!r}")
    from_role, from_sid = _letter_sender(letter)
    if _is_windows():
        return _append_worker_mailbox(task, letter["body"], from_role, from_sid)
    tmux_name = task.get("tmux_session")
    if not tmux_name or not _SAFE_TOKEN_RE.fullmatch(tmux_name) or not _session_live(tmux_name):
        raise ValueError(f"no live tmux session for task {tid} on this host")
    path = mailbox.send(role, tid, letter["body"], from_role, from_sid)
    if not path.is_file():
        raise ValueError(f"letter not on disk after write: {path}")
    # best effort, never changes the outcome
    return {"to": f"{role}-{tid}",
            **_posix_wake(lambda: agent_transport.attempt_wake(
                tmux_name, from_role.upper(), "node_dispatch"))}


# A standalone AGY conversation's box: `<c-level role>-agy-<first 8 hex of its
# uuid>` (agy_card_run.resolve_identity, mail_wake's "standalone box"). It has
# no Claude pane, so the pane checks of `_write_clevel_letter` do not apply.
AGY_SID_RE = re.compile(r"agy-[0-9a-f]{8}")
CODEX_SID_RE = re.compile(r"codex-[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", re.IGNORECASE)
AGY_LIST_LIMIT = 50
AGY_TITLE_CHARS = 90


def _agy_record(box: str, sid: str) -> dict:
    """The AGY session registered for `box` on THIS host, or ValueError.

    The record (`state/agy-sessions/<box>.json`) is the conversation's own
    opt-in to org mail: the AGY hook (scripts/hook-inbox.py) writes it on that
    conversation's first prompt on this host, and `tools/agy_card_run.py
    register` does it by hand. This verb never creates one: a dispatch key that
    could register any local conversation could wake any of them (accept-edits)
    with text of its choosing. A parked record (a live Claude pane took the box
    over) counts as none, exactly as `mail_wake.handle_agy` reads it."""
    from tools import agy_card_run, mail_wake
    sdir = mail_wake._agy_sessions_dir()
    rec = agy_card_run.load_session(box, sessions_dir=sdir)
    if rec is None and AGY_SID_RE.fullmatch(sid) and sdir.is_dir() and not sdir.is_symlink():
        # Allow addressing an already opted-in unparked conversation via `<role>-agy-<8hex>`
        # even if its registration file was saved under `project_head-<name>.json` (or vice versa).
        prefix8 = sid[len("agy-"):].lower()
        for sf in sorted(sdir.glob("*.json")):
            if sf.is_symlink():
                continue
            cand = agy_card_run.load_session(sf.stem, sessions_dir=sdir)
            if cand and str(cand.get("conversation_id") or "").lower().startswith(prefix8):
                rec = cand
                break
    if rec is None:
        raise ValueError(
            f"no registered, unparked AGY session {box} on this host: register it here "
            f"(tools/agy_card_run.py register --session {box} --conversation <uuid>); "
            "its own AGY hook does it on the conversation's next prompt")
    # An `agy-<8 hex>` box name is derived from the conversation uuid; a record
    # whose uuid does not start with it is not the conversation the sender named.
    # A named PH box (`project_head-bl-autoqueue`) has only its record to go by.
    if AGY_SID_RE.fullmatch(sid) and not str(rec.get("conversation_id") or "").lower().startswith(sid[len("agy-"):]):
        raise ValueError(f"AGY record {box} names a conversation that does not match the box")
    return rec


def _write_agy_letter(letter: dict, role: str, sid: str, *, resume: bool = False) -> dict:
    """A letter for a standalone AGY box on this host: write the inbox, then let
    `mail_wake.wake` start the box's detached runner (`handle_agy`), which drains
    the inbox into one `agy -p --conversation <uuid>` turn. POSIX only: on
    Windows `agy` over the forced command's session has no sign-in (hosts.yaml
    winbox note), so the letter is refused before anything is written."""
    if _is_windows():
        raise ValueError("AGY letters are not delivered on Windows hosts")
    box = f"{role}-{sid}"
    from_role, from_sid = _letter_sender(letter)
    rec = _agy_record(box, sid)
    path = mailbox.send(role, sid, letter["body"], from_role, from_sid, kind="message")
    if not path.is_file():
        raise ValueError(f"letter not on disk after write: {path}")
    if resume:
        from tools import send_to_agy
        try:
            return {"to": box, **send_to_agy._resume_registered_agy(letter, rec)}
        except Exception as exc:
            # Delivery succeeded even if the runner could not start.
            return {"to": box, "woke": False, "why": _redact(str(exc))[:MAX_ERROR_CHARS]}
    from tools import mail_wake
    res = mail_wake.wake(box, label=from_role.upper())   # never raises
    if res.get("woke") is True:
        return {"to": box, "woke": True}
    return {"to": box, "woke": False, "why": _redact(str(res.get("reason") or "not woken"))[:MAX_ERROR_CHARS]}


def _is_ph_agy_box(role: object, sid: object) -> bool:
    """A Project Head living in an AGY conversation on this host (CMO bug, 1 Dec 2026:
    `project_head-agy-5e00df47` fell through to the worker branch and was refused as
    "not a task id"). `agy-<8 hex>` boxes always route here; a named box
    (`project_head-bl-autoqueue`) only when its AGY record exists."""
    if role != "project_head" or not isinstance(sid, str) or not _SAFE_TOKEN_RE.fullmatch(sid):
        return False
    if AGY_SID_RE.fullmatch(sid):
        return True
    if TASK_ID_RE.fullmatch(sid):
        return False
    from tools import agy_card_run, mail_wake
    return agy_card_run.load_session(f"{role}-{sid}", sessions_dir=mail_wake._agy_sessions_dir()) is not None


def _is_paseo_ph(sid: object) -> bool:
    from tools import paseo_ph
    return (isinstance(sid, str) and SESSION_ID_RE.fullmatch(sid) is not None
            and paseo_ph.read_claim(sid) is not None)


def _write_paseo_ph_letter(letter: dict) -> dict:
    """A letter for a Project Head in this host's Paseo daemon: only the lane in
    the PH's owner record briefs it (send_to_cxo.authorize's rule, applied here
    because the record is here). The sender's lane is `letters.from_role`, a
    column the sending host fills from its own session identity
    (send_to_cxo._mailbox_identity), never from the body. The hub does not verify
    it: whoever holds ORG_DB_URL can write it, as for every letter.
    _write_clevel_letter stores the letter first and then wakes."""
    from tools import send_to_cxo
    from tools.agent_transport import Identity
    sid = letter["to_session"]
    try:
        owner = send_to_cxo._owner_of(Identity("cxo", roles.PH_ROLE, sid))
    except (OSError, UnicodeError):
        owner = None
    if owner is None or owner.kind != "cxo" or letter.get("from_role") != owner.role:
        raise ValueError(f"only the lane that owns {roles.PH_ROLE}-{sid} may send it a letter")
    # before _write_clevel_letter could pick another session for a dead one
    if not _clevel_session_live(roles.PH_ROLE, sid):
        raise ValueError(f"no live session {roles.PH_ROLE}-{sid} on this host")
    out = _write_clevel_letter(letter, roles.PH_ROLE)
    if out.get("woke") is False:
        out["why"] = ": ".join(filter(None, ("stored, not woken", out.get("why"))))
    return out


def _letter_id_kw(letter: dict) -> dict:
    """Stable `letter_id` kwarg for `mailbox.send` (ORG-283133 S2 Part C).

    Passed whenever the letter carries a numeric hub `id`, so a crash between
    inbox write and hub `mark_letter_delivered` leaves strictly one copy.
    Omitted for id-less legacy test dicts so older fakes keep passing.
    """
    lid = letter.get("id")
    if lid is None or lid == "":
        return {}
    try:
        from lib import letter_delivery
        return {"letter_id": letter_delivery.stable_hub_letter_key(int(lid))}
    except (TypeError, ValueError):
        return {}


def _codex_session_registered(role: str, sid: str) -> bool:
    """True only when Codex session `(role, sid)` is registered on THIS host.

    Accepts either an open `c_level_sessions` row hosted here, a live `.lock`
    file (via `lib.proc.pid_alive`), or a `.paseo` claim in `paseo_ph.LOCKS_DIR`.
    """
    here = _self_host()
    try:
        from tools import paseo_ph
        ldir = Path(paseo_ph.LOCKS_DIR)
        paseo_claim = ldir / f"{role}-{sid}.paseo"
        if paseo_claim.is_file():
            return True
        lock_file = ldir / f"{role}-{sid}.lock"
        if lock_file.is_file():
            raw = lock_file.read_text(encoding="utf-8").strip()
            pid = int(raw.splitlines()[0].strip()) if raw else 0
            if pid > 0 and proc.pid_alive(pid):
                return True
    except (OSError, ValueError):
        pass
    try:
        with db.get_conn(readonly=True) as conn:
            row = conn.execute(
                "SELECT 1 FROM c_level_sessions WHERE role=? AND session_id=? AND status='open' AND host=?",
                (role, sid, here),
            ).fetchone()
            return row is not None
    except Exception:
        return False


def _write_codex_letter(letter: dict, role: str, sid: str) -> dict:
    """Deliver a letter directly to a Codex session mailbox (`state/inbox/<role>-codex-<uuid>/`).

    ORG-283133 S2 Part F (behind `ORG_LETTER_OUTBOX`, default off): refuse if the
    Codex session is not registered on this host.
    """
    from lib import letter_delivery
    if letter_delivery.outbox_enabled() and not _codex_session_registered(role, sid):
        raise ValueError(f"Codex session {role}-{sid} is not registered on host {_self_host()}")
    from_role, from_sid = _letter_sender(letter)
    path = mailbox.send(role, sid, letter["body"], from_role, from_sid, kind="message", **_letter_id_kw(letter))
    if not path.is_file():
        raise ValueError(f"letter not on disk after write: {path}")
    return {"to": f"{role}-{sid}", "woke": False}


def _write_letter(letter: dict) -> dict:
    role = letter.get("to_role")
    sid = letter.get("to_session")
    if (isinstance(role, str) and _SAFE_TOKEN_RE.fullmatch(role)
            and isinstance(sid, str) and CODEX_SID_RE.fullmatch(sid)):
        return _write_codex_letter(letter, role, sid)
    if _is_ph_agy_box(role, sid):
        return _write_agy_letter(letter, role, sid)
    if role == roles.PH_ROLE and _is_paseo_ph(sid):
        return _write_paseo_ph_letter(letter)
    if role in config.live_c_level_roles():
        if isinstance(sid, str) and AGY_SID_RE.fullmatch(sid):
            return _write_agy_letter(letter, role, sid)
        return _write_clevel_letter(letter, role)
    return _write_worker_letter(letter, role)


def verb_agy_list() -> dict:
    """Read-only: this host's AGY conversations, one row each, with exactly
    box, uuid, cwd, last_activity, title and surface (App or CLI). The row is
    built field by field, so nothing else a scan finds (an AGY language-server
    address or CSRF token, a model, a mode) can reach the reply, and the title
    is one line, cut and secret-redacted: the sender gets who and where, never
    a conversation. `send_to_agy list` calls it over the mesh for the Mac,
    which has no admin ssh alias."""
    from tools import send_to_agy
    here = _self_host()
    rows = []
    for c in send_to_agy.scan_local_host(here, limit=AGY_LIST_LIMIT):
        title = _redact(" ".join(str(c.get("title") or c.get("box") or "").split()))
        rows.append({
            "box": str(c.get("box") or "")[:128],
            "uuid": str(c.get("conversation_id") or "")[:36],
            "cwd": str(c.get("cwd") or "")[:256],
            "last_activity": str(c.get("last_activity") or "")[:32],
            "title": title[:AGY_TITLE_CHARS],
            "surface": "App" if c.get("surface") == "App" else "CLI",
        })
    return {"host": here, "conversations": rows}


# One delivery slot per letter (W2.7, task-42fdcda7). Two overlapping
# deliver_letter calls for one id both passed the "not delivered" read and both
# wrote the letter: 20 of 20 measured, with a window of at least 0.7 s (the
# wake's own sleeps) on every delivery. Overlap is ordinary: send_to_cxo's first
# dial and the watchdog's retry, or a retry after lib.mesh gave up at 30 s while
# the far side was still writing. The slot is one row in the existing `locks`
# table, taken by an INSERT the primary key lets exactly one caller win (SQLite
# and Postgres alike). A slot older than the TTL belongs to a call that died.
LETTER_CLAIM_TTL_S = 120


def _claim(key: str, ttl_s: int) -> str | None:
    """One `locks` row as a slot: the slot's token, or None when another call
    holds it live. A single INSERT ... ON CONFLICT DO NOTHING RETURNING on the
    primary key, so two callers cannot both win (SQLite and Postgres)."""
    token = uuid.uuid4().hex
    now = datetime.now(timezone.utc)
    expires = (now + timedelta(seconds=ttl_s)).isoformat(timespec="seconds")
    with db.get_conn() as conn:
        conn.execute("DELETE FROM locks WHERE key=? AND expires_at<=?",
                     (key, now.isoformat(timespec="seconds")))
        row = conn.execute(
            "INSERT INTO locks (key, owner, expires_at) VALUES (?, ?, ?) "
            "ON CONFLICT(key) DO NOTHING RETURNING owner",
            (key, token, expires),
        ).fetchone()
    return token if row is not None else None


def _release(key: str, token: str) -> None:
    try:  # a slot that cannot be freed now frees itself at the TTL
        db.release_lock(key, token)
    except Exception as e:
        print(f"node_dispatch: release of {key} failed: {e}", file=sys.stderr)


def _hold(key: str, token: str, seconds: int) -> None:
    """Keep a slot this call owns for `seconds` from now instead of freeing it."""
    expires = (datetime.now(timezone.utc) + timedelta(seconds=seconds)).isoformat(timespec="seconds")
    try:  # on failure the row keeps its claim TTL, which is longer
        with db.get_conn() as conn:
            conn.execute("UPDATE locks SET expires_at=? WHERE key=? AND owner=?",
                         (expires, key, token))
    except Exception as e:
        print(f"node_dispatch: hold of {key} failed: {e}", file=sys.stderr)


def _letter_claim_key(lid: int) -> str:
    return f"letter:{lid}:delivery"


def _claim_letter(lid: int) -> str | None:
    """The slot's token, or None when another call holds a live slot."""
    return _claim(_letter_claim_key(lid), LETTER_CLAIM_TTL_S)


def _release_letter(lid: int, token: str) -> None:
    _release(_letter_claim_key(lid), token)


def verb_agy_resume(letter_id: str) -> dict:
    """Deliver and resume one registered Mac AGY room, naming only a hub letter."""
    if _self_host() != "mac":
        raise Refusal("agy_resume is only available on mac")
    return verb_deliver_letter(letter_id, resume_agy=True)


def verb_deliver_letter(letter_id: str, *, resume_agy: bool = False) -> dict:
    lid = int(letter_id)
    letter = db.get_letter(lid)
    if not letter:
        raise Refusal(f"no such letter {lid}")
    here = _self_host()
    if letter["to_host"] != here:
        raise Refusal(f"letter {lid} is for host {letter['to_host']!r}, this host is {here!r}")
    if letter["status"] == "delivered":
        return {"letter_id": lid, "already_delivered": True}
    token = _claim_letter(lid)
    if token is None:
        raise Refusal(f"letter {lid} is being delivered by another call")
    try:
        # Read again under the slot: a call that finished between the first
        # read and the claim has already written this letter.
        if (db.get_letter(lid) or {}).get("status") == "delivered":
            return {"letter_id": lid, "already_delivered": True}
        try:
            if resume_agy:
                role, sid = letter.get("to_role"), letter.get("to_session")
                if not (role in config.live_c_level_roles() or role == "project_head") or not isinstance(sid, str) or not _SAFE_TOKEN_RE.fullmatch(sid):
                    raise Refusal("agy_resume requires a registered AGY box")
                where = _write_agy_letter(letter, role, sid, resume=True)
            else:
                where = _write_letter(letter)
            if not db.mark_letter_delivered(lid):
                return {"letter_id": lid, "already_delivered": True}
        except Exception as e:
            db.record_letter_attempt(lid, _redact(f"{type(e).__name__}: {e}")[:MAX_ERROR_CHARS])
            raise Failure(f"letter {lid} not delivered: {e}")
    finally:
        _release_letter(lid, token)
    return {"letter_id": lid, "delivered": True, **where}


# ---------------------------------------------------------------------------
# Dispatch table -- the security core. An unknown verb is a refusal.
# ---------------------------------------------------------------------------

def verb_steward_reap(payload):
    from tools.remote_maintenance import reap
    return reap(payload)


def verb_worker_completion(payload):
    from tools.remote_maintenance import completion
    return completion(payload)


def verb_publish_ph(payload):
    from tools.remote_maintenance import publish
    return publish(payload, ph=True)


def _shadow_allowed_rooms(config_path: Path | None = None, locks_dir: Path | None = None) -> frozenset[str]:
    """Read allow-listed 8-hex room IDs from config/shadow-rooms.yaml UNION live spawned project_head-*.paseo claims. Fails closed."""
    path = SHADOW_CONFIG_PATH if config_path is None else config_path
    rooms: set[str] = set()
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        text = ""
    in_rooms = False
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].rstrip()
        if not line.strip():
            continue
        if not line.startswith(" ") and not line.startswith("\t"):
            in_rooms = line.strip() == "rooms:"
            continue
        if in_rooms:
            m = re.match(r"^\s*-\s*id\s*:\s*['\"]?([0-9a-f]{8})['\"]?\s*$", line)
            if m:
                rooms.add(m.group(1))
    from tools import paseo_ph
    ldir = Path(locks_dir or paseo_ph.LOCKS_DIR)
    if ldir.is_dir():
        for claim in ldir.glob("project_head-*.paseo"):
            try:
                aid = claim.read_text(encoding="utf-8").strip().lower()
            except OSError:
                continue
            if paseo_ph._ID_RE.fullmatch(aid):
                rooms.add(aid[:8])
    return frozenset(rooms)


def _decode_shadow_payload(payload_hex: str) -> dict:
    """Decode and validate shadow_send hex payload -> {'text': str, 'nonce': str}."""
    try:
        data = json.loads(bytes.fromhex(payload_hex).decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as exc:
        raise Refusal("shadow_send: malformed payload") from exc
    if not isinstance(data, dict):
        raise Refusal("shadow_send: payload must be a JSON object")
    text = data.get("text")
    nonce = data.get("nonce")
    if not isinstance(text, str) or not text.strip():
        raise Refusal("shadow_send: text must be a non-empty string")
    if len(text) > SHADOW_MAX_TEXT_CHARS:
        raise Refusal(f"shadow_send: text exceeds {SHADOW_MAX_TEXT_CHARS} chars")
    if not isinstance(nonce, str) or not SHADOW_NONCE_RE.fullmatch(nonce):
        raise Refusal("shadow_send: malformed nonce")
    return {"text": text, "nonce": nonce}


def _shadow_wrap_text(text: str, nonce: str) -> str:
    return (
        f"[shadow-tab | nonce:{nonce}] "
        "(ข้อความนี้ส่งมาจากแท็ปเงา ไม่ถือเป็นการอนุมัติ และยังอยู่ภายใต้กติกาของห้องนี้)\n"
        f"{text}"
    )


def _shadow_seen_path(room_id: str) -> Path:
    return SHADOW_STATE_DIR / f"seen-{room_id}.json"


def _shadow_load_seen(room_id: str) -> list[str]:
    try:
        raw = json.loads(_shadow_seen_path(room_id).read_text(encoding="utf-8"))
        if isinstance(raw, list):
            return [str(x) for x in raw if isinstance(x, str)]
    except (OSError, ValueError):
        pass
    return []


def _shadow_record_seen(room_id: str, nonce: str) -> None:
    SHADOW_STATE_DIR.mkdir(parents=True, exist_ok=True)
    seen = [n for n in _shadow_load_seen(room_id) if n != nonce]
    seen.append(nonce)
    seen = seen[-SHADOW_MAX_SEEN_NONCES:]
    path = _shadow_seen_path(room_id)
    tmp = path.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(seen, fh)
    os.replace(tmp, path)


def _shadow_resolve_agent_id(room_id: str) -> str:
    from tools import paseo_ph
    r = paseo_ph._run("agent", "ls", "--json", timeout=8)
    rows = paseo_ph._json(r.stdout) if r is not None and r.returncode == 0 else None
    if not isinstance(rows, list):
        raise Failure(f"cannot list Paseo agents on {_self_host()}")
    matches = [
        str(a["id"]) for a in rows
        if isinstance(a, dict) and str(a.get("id") or "").lower().startswith(room_id) and not a.get("archivedAt")
    ]
    if not matches:
        raise Refusal(f"room {room_id} not found on {_self_host()} Paseo")
    if len(matches) > 1:
        raise Failure(f"multiple active Paseo agents match {room_id}")
    return matches[0]


def _shadow_item_key(item: dict, raw_type: str, text: str) -> str:
    raw_id = item.get("messageId") or item.get("id")
    if isinstance(raw_id, str) and raw_id:
        if _SHADOW_SAFE_KEY_RE.fullmatch(raw_id):
            return raw_id
        return f"m-{hashlib.sha256(raw_id.encode('utf-8')).hexdigest()[:16]}"
    digest = hashlib.sha256(f"{raw_type}|{text[:200]}".encode("utf-8")).hexdigest()[:16]
    return f"h-{digest}"


def _shadow_check_inspect(room_id: str, info: object) -> dict:
    if not isinstance(info, dict):
        raise Failure(f"paseo agent inspect failed or returned invalid JSON on {_self_host()}")
    aid = str(info.get("Id") or info.get("id") or "").lower()
    if aid and not aid.startswith(room_id):
        raise Refusal(f"inspect returned agent {aid!r}, expected prefix {room_id!r}")
    if info.get("Archived") is True:
        raise Failure(f"room {room_id} is archived on {_self_host()} Paseo")
    return info


def _shadow_send_to_room(room_id: str, wrapped_text: str) -> dict:
    from tools import paseo_ph
    insp = paseo_ph._run("agent", "inspect", room_id, "--json", timeout=8)
    info = paseo_ph._json(insp.stdout) if insp is not None and insp.returncode == 0 else None
    _shadow_check_inspect(room_id, info)
    r = paseo_ph._run("agent", "send", "--no-wait", "--behavior", "queue", room_id, "--", wrapped_text, timeout=15)
    if r is None or r.returncode != 0:
        raise Failure(f"paseo agent send failed on {_self_host()}")
    return {"sent": True}


def _shadow_provider_models(provider: str) -> list[dict]:
    """Read live model list, display names, descriptions, and thinking options from Paseo CLI."""
    from tools import paseo_ph
    r = paseo_ph._run("provider", "models", provider, "--thinking", "--json", timeout=10)
    rows = paseo_ph._json(r.stdout) if r is not None and r.returncode == 0 else None
    if not isinstance(rows, list):
        return []
    out: list[dict] = []
    for m in rows:
        if not isinstance(m, dict):
            continue
        mid = m.get("id")
        if not isinstance(mid, str) or not SHADOW_MODEL_RE.fullmatch(mid):
            continue
        # Paseo CLI puts the display name in `model`; keep `name` fallback for older stubs/tests.
        raw_name = m.get("model") if isinstance(m.get("model"), str) and m.get("model").strip() else m.get("name")
        name = raw_name.strip() if isinstance(raw_name, str) and raw_name.strip() else mid
        raw_desc = m.get("description")
        desc = raw_desc.strip() if isinstance(raw_desc, str) and raw_desc.strip() else ""
        raw_opts = m.get("thinkingOptionIds")
        opts = [str(o) for o in raw_opts if isinstance(o, str) and SHADOW_EFFORT_RE.fullmatch(o)] if isinstance(raw_opts, list) else []
        raw_think = m.get("thinkingOptions")
        thinking_labels: dict[str, str] = {}
        if isinstance(raw_think, list):
            for t in raw_think:
                if not isinstance(t, dict):
                    continue
                tid = t.get("id")
                tlabel = t.get("label") if isinstance(t.get("label"), str) and t.get("label").strip() else t.get("name")
                if isinstance(tid, str) and SHADOW_EFFORT_RE.fullmatch(tid):
                    if tid not in opts:
                        opts.append(tid)
                    if isinstance(tlabel, str) and tlabel.strip():
                        thinking_labels[tid] = tlabel.strip()
        entry: dict = {"id": mid, "name": name, "thinking_options": opts}
        if desc:
            entry["description"] = desc
        if thinking_labels:
            entry["thinking_labels"] = thinking_labels
        out.append(entry)
    return out


def _shadow_room_models(room_id: str) -> dict:
    """Return room's current provider/model/effort plus live available models per family."""
    from tools import paseo_ph
    insp = paseo_ph._run("agent", "inspect", room_id, "--json", timeout=8)
    info = paseo_ph._json(insp.stdout) if insp is not None and insp.returncode == 0 else None
    info = _shadow_check_inspect(room_id, info)
    status = str(info.get("Status") or "").lower()
    running = status in SHADOW_BUSY_STATUSES
    pending = info.get("PendingPermissions")
    waiting_perm = isinstance(pending, list) and len(pending) > 0
    provider = str(info.get("Provider") or "").lower()
    model = info.get("Model") if isinstance(info.get("Model"), str) else None
    effort = info.get("ThinkingOption") if isinstance(info.get("ThinkingOption"), str) else (
        info.get("Thinking") if isinstance(info.get("Thinking"), str) else None
    )
    models: dict[str, list[dict]] = {}
    with ThreadPoolExecutor(max_workers=len(SHADOW_FAMILY_TO_PROVIDER)) as pool:
        futs = {family: pool.submit(_shadow_provider_models, prov) for family, prov in SHADOW_FAMILY_TO_PROVIDER.items()}
        for family, fut in futs.items():
            models[family] = fut.result()
    return {
        "room_id": room_id,
        "running": running,
        "waiting_permission": waiting_perm,
        "current": {
            "provider": provider or None,
            "family": SHADOW_PROVIDER_TO_FAMILY.get(provider),
            "model": model,
            "effort": effort or "default",
        },
        "models": models,
    }


def _shadow_apply_model(room_id: str, provider: str, model_id: str, effort: str) -> dict:
    """Run the fixed-arg node helper using @getpaseo/client beside paseo_ph's CLI."""
    from tools import paseo_ph
    node = shutil.which("node")
    if not node:
        raise Refusal(f"shadow_set_model: node is not installed on {_self_host()}")
    if not SHADOW_SET_MODEL_HELPER.is_file():
        raise Refusal("shadow_set_model: helper shadow-set-model.mjs is missing")
    cli = paseo_ph._cli()
    env = {k: v for k, v in os.environ.items() if k != "PASEO_AGENT_ID"}
    env["PATH"] = os.pathsep.join(filter(None, (env.get("PATH"), "/opt/homebrew/bin", "/usr/local/bin")))
    try:
        r = subprocess.run(
            [node, str(SHADOW_SET_MODEL_HELPER), room_id, provider, model_id, effort, "--cli", cli],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=20, env=env, stdin=subprocess.DEVNULL,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise Failure(f"shadow_set_model helper failed: {type(exc).__name__}") from exc
    data = paseo_ph._json(r.stdout) if r.stdout else None
    if r.returncode == 2:
        err = (data or {}).get("error") if isinstance(data, dict) else (r.stderr or r.stdout).strip()[:200]
        raise Refusal(f"shadow_set_model: {err}")
    if r.returncode != 0 or not isinstance(data, dict) or not data.get("ok"):
        err = (data or {}).get("error") if isinstance(data, dict) else (r.stderr or r.stdout).strip()[:200]
        raise Failure(f"shadow_set_model failed: {err}")
    return data


def _shadow_read_room(room_id: str, after_key: str) -> dict:
    if after_key == SHADOW_MODELS_AFTER:
        return _shadow_room_models(room_id)
    from tools import paseo_ph
    with ThreadPoolExecutor(max_workers=2) as pool:
        f_insp = pool.submit(paseo_ph._run, "agent", "inspect", room_id, "--json", timeout=8)
        f_logs = pool.submit(paseo_ph._run, "agent", "logs", room_id, "--tail", str(SHADOW_LOG_TAIL), "--json", timeout=8)
        insp = f_insp.result()
        lr = f_logs.result()

    info = paseo_ph._json(insp.stdout) if insp is not None and insp.returncode == 0 else None
    info = _shadow_check_inspect(room_id, info)
    status = str(info.get("Status") or "").lower()
    running = status in SHADOW_BUSY_STATUSES
    pending = info.get("PendingPermissions")
    waiting_perm = isinstance(pending, list) and len(pending) > 0

    data = paseo_ph._json(lr.stdout) if lr is not None and lr.returncode == 0 else None
    if not isinstance(data, dict) or not isinstance(data.get("items"), list):
        raise Failure(f"paseo agent logs failed or returned invalid JSON on {_self_host()}")

    raw_items = data["items"]
    last_idx = len(raw_items) - 1
    key_counts: dict[str, int] = {}
    entries: list[dict] = []
    for idx, m in enumerate(raw_items):
        if not isinstance(m, dict):
            continue
        raw_type = str(m.get("type") or "").lower()
        if raw_type in _SHADOW_USER_TYPES:
            role = "user"
        elif raw_type in _SHADOW_ASSISTANT_TYPES:
            role = "assistant"
        else:
            continue
        raw_text = m.get("text")
        if not isinstance(raw_text, str) or not raw_text.strip():
            continue
        # Only emit an assistant item once it is finished (a later item exists, or room stopped running).
        if role == "assistant" and running and idx == last_idx:
            continue
        base_key = _shadow_item_key(m, raw_type, raw_text)
        count = key_counts.get(base_key, 0) + 1
        key_counts[base_key] = count
        key = base_key if count == 1 else f"{base_key}-{count}"
        body = _redact(raw_text)
        item: dict = {"id": key, "role": role, "text": body}
        nm = SHADOW_NONCE_TAG_RE.search(body)
        if nm:
            item["nonce"] = nm.group(1)
        entries.append(item)

    if after_key == "0":
        selected = entries[-SHADOW_TAIL_MESSAGES:]
    else:
        pos = next((i for i, e in enumerate(entries) if e["id"] == after_key), None)
        if pos is not None:
            selected = entries[pos + 1:]
        else:
            # Cursor fell out of the tail window: return only the last SHADOW_TAIL_MESSAGES, never the whole log.
            selected = entries[-SHADOW_TAIL_MESSAGES:]
    cursor = selected[-1]["id"] if selected else (entries[-1]["id"] if entries else after_key)
    raw_upd = (
        info.get("UpdatedAt")
        or info.get("updatedAt")
        or info.get("statusUpdatedAt")
        or info.get("StatusUpdatedAt")
    )
    out = {
        "room_id": room_id,
        "cursor": cursor,
        "running": running,
        "waiting_permission": waiting_perm,
        "messages": selected,
    }
    if isinstance(raw_upd, (str, int, float)) and raw_upd:
        out["updated_at"] = raw_upd
    if any(k in info for k in ("QueuedCount", "queuedCount", "queued")):
        out["queued"] = bool(info.get("QueuedCount") or info.get("queuedCount") or info.get("queued"))
    return out


def _check_shadow_room(verb: str, room_id: str) -> None:
    if _self_host() not in ("mac", "winbox"):
        raise Refusal(f"{verb} is only available on mac and winbox")
    if room_id not in _shadow_allowed_rooms():
        raise Refusal(f"{verb}: room {room_id} is not allowed")


def _find_ph_room_by_labels(rows: list[dict], ph_sid: str, paseo_ph_mod) -> str | None:
    for row in rows:
        labels = row.get("labels")
        if (
            isinstance(labels, dict)
            and labels.get("org.role") == "project_head"
            and labels.get("org.sid") == ph_sid
        ):
            cand = str(row.get("id") or "").strip()
            if paseo_ph_mod._ID_RE.fullmatch(cand):
                return cand
    return None


def _ph_lock_or_tmux_alive(ldir: Path, ph_sid: str) -> str | None:
    lock_file = ldir / f"project_head-{ph_sid}.lock"
    if lock_file.is_file():
        try:
            raw = lock_file.read_text(encoding="utf-8").strip()
            pid = int(raw.splitlines()[0].strip()) if raw else 0
        except (OSError, ValueError):
            pid = 0
        if pid > 0 and proc.pid_alive(pid):
            return f"lock_pid:{pid}"
    try:
        r = subprocess.run(
            ["tmux", "has-session", "-t", f"project_head-{ph_sid}"],
            capture_output=True,
            timeout=5,
        )
        if r is not None and r.returncode == 0:
            return "tmux"
    except (OSError, subprocess.SubprocessError):
        pass
    return None


def verb_close_paseo_ph(lane: str, owner_sid: str, ph_sid: str) -> dict:
    """Close a spawned Paseo PH owned by `cxo:<lane>:<owner_sid>` only after proving the room is archived.

    Never deletes the handoff file or `.uuid` resume id. Keeps a `.closed` record (owner + timestamp)
    so a retry after a lost reply returns `closed: true, verified: true, already: true` for the same
    owner only when neither `.paseo` nor `.spawned_by` exists beside `.closed`.
    """
    from datetime import datetime, timezone
    from tools import paseo_names, paseo_ph

    ldir = Path(paseo_ph.LOCKS_DIR)
    spawned_path = ldir / f"project_head-{ph_sid}.spawned_by"
    paseo_file = ldir / f"project_head-{ph_sid}.paseo"
    closed_path = ldir / f"project_head-{ph_sid}.closed"
    uuid_path = ldir / f"project_head-{ph_sid}.uuid"
    handoff = paseo_ph.ROOT / "state" / "handoff" / f"project_head-{ph_sid}.md"
    expected = f"cxo:{lane}:{owner_sid}"

    def _handoff_or_none(cand: object = None) -> str | None:
        if cand and Path(str(cand)).is_file():
            return str(cand)
        return str(handoff) if handoff.is_file() else None

    def _archive_and_prove(target_aid: str) -> None:
        r = paseo_names.close(target_aid)
        if r is None or r.returncode != 0:
            rows = paseo_names._rows("agent")
            if rows is None:
                rc_txt = "timeout" if r is None else str(r.returncode)
                raise Failure(f"close_paseo_ph: archive failed (rc={rc_txt}) and agent list unreadable for project_head-{ph_sid}")
            if any(row.get("id") == target_aid for row in rows):
                rc_txt = "timeout" if r is None else str(r.returncode)
                raise Failure(f"close_paseo_ph: archive failed (rc={rc_txt}) and room still active for project_head-{ph_sid}")

    # Review 2 #2: only take the `already: True` shortcut when BOTH `.spawned_by`
    # AND `.paseo` are gone. If `.paseo` still exists beside `.closed` (no `.spawned_by`),
    # take the owner from `.closed` and run the FULL archive + prove path first!
    closed_owner: str | None = None
    closed_rec: dict | None = None
    if closed_path.is_file() and not spawned_path.exists():
        try:
            closed_rec = json.loads(closed_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise Refusal(f"close_paseo_ph: unreadable closed record for project_head-{ph_sid}") from exc
        if not isinstance(closed_rec, dict) or closed_rec.get("owner") != expected:
            raise Refusal(f"close_paseo_ph: owner mismatch for project_head-{ph_sid}")
        closed_owner = closed_rec.get("owner")
        if not paseo_file.exists():
            # No live claim left: finish cleaning any stray non-closed/non-uuid sidecars.
            for p in ldir.glob(f"project_head-{ph_sid}.*"):
                if p not in (closed_path, uuid_path):
                    p.unlink(missing_ok=True)
            return {
                "closed": True,
                "verified": True,
                "already": True,
                "session_id": ph_sid,
                "handoff": _handoff_or_none(closed_rec.get("handoff")),
            }

    if spawned_path.exists():
        try:
            recorded = spawned_path.read_text(encoding="utf-8").strip()
        except OSError as exc:
            raise Refusal(f"close_paseo_ph: no owner record for project_head-{ph_sid}") from exc
        if recorded != expected:
            raise Refusal(f"close_paseo_ph: owner mismatch for project_head-{ph_sid}")
    elif closed_owner is not None:
        recorded = closed_owner
    else:
        # Check live claim file FIRST before listing rooms: a claim without owner must refuse
        # immediately without touching `paseo_ph._run` / `agent ls`.
        if paseo_file.exists():
            raise Refusal(f"close_paseo_ph: no owner record and paseo claim still present for project_head-{ph_sid}")
        # Old remote close may have archived the room and dropped sidecars without writing `.closed`.
        # Return proven `already_absent` ONLY when list is readable, room label absent, no claim, and no live process.
        rows = paseo_names._rows("agent")
        if rows is None:
            raise Refusal(f"close_paseo_ph: no owner record and agent list unreadable for project_head-{ph_sid}")
        if _find_ph_room_by_labels(rows, ph_sid, paseo_ph):
            raise Refusal(f"close_paseo_ph: no owner record and room still present for project_head-{ph_sid}")
        alive = _ph_lock_or_tmux_alive(ldir, ph_sid)
        if alive:
            raise Refusal(f"close_paseo_ph: no owner record and {alive} still alive for project_head-{ph_sid}")
        return {
            "closed": True,
            "verified": True,
            "already": True,
            "already_absent": True,
            "session_id": ph_sid,
            "handoff": _handoff_or_none(),
        }

    aid = paseo_ph.read_claim(ph_sid, locks_dir=ldir)
    resolved_aid: str | None = None
    if aid and paseo_ph._ID_RE.fullmatch(aid):
        resolved_aid = aid
        _archive_and_prove(resolved_aid)
    else:
        rows = paseo_names._rows("agent")
        if rows is None:
            raise Failure(f"close_paseo_ph: no usable claim and agent list unreadable for project_head-{ph_sid}")
        found_aid = _find_ph_room_by_labels(rows, ph_sid, paseo_ph)
        if found_aid:
            resolved_aid = found_aid
            _archive_and_prove(resolved_aid)
        else:
            alive = _ph_lock_or_tmux_alive(ldir, ph_sid)
            if alive:
                raise Failure(f"close_paseo_ph: room absent from list but {alive} still alive for project_head-{ph_sid}")
            if paseo_file.exists():
                raise Failure(f"close_paseo_ph: unreadable paseo claim for project_head-{ph_sid}")

    handoff_out = _handoff_or_none()
    rec = {
        "owner": expected,
        "closed_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "session_id": ph_sid,
        "agent_id": resolved_aid,
        "handoff": handoff_out,
    }
    tmp_closed = ldir / f".project_head-{ph_sid}.closed.tmp"
    tmp_closed.write_text(json.dumps(rec, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(tmp_closed, closed_path)

    # Delete every other sidecar first, then `.spawned_by` strictly LAST so a crash
    # mid-cleanup never leaves an active claim without its owner record.
    for p in ldir.glob(f"project_head-{ph_sid}.*"):
        if p not in (closed_path, uuid_path, spawned_path):
            p.unlink(missing_ok=True)
    spawned_path.unlink(missing_ok=True)
    try:
        subprocess.run(["git", "worktree", "prune"], cwd=str(paseo_ph.ROOT), capture_output=True, timeout=15)
    except (OSError, subprocess.SubprocessError):
        pass
    return {
        "closed": True,
        "verified": True,
        "already": False,
        "session_id": ph_sid,
        "handoff": handoff_out,
    }


def verb_shadow_send(room_id: str, payload_hex: str) -> dict:
    """Queue one shadow-tab text message into an allow-listed Mac room."""
    _check_shadow_room("shadow_send", room_id)
    payload = _decode_shadow_payload(payload_hex)
    nonce = payload["nonce"]
    if nonce in _shadow_load_seen(room_id):
        return {"room_id": room_id, "sent": False, "duplicate": True}
    # Record nonce BEFORE sending so an ambiguous timeout can never double-send.
    _shadow_record_seen(room_id, nonce)
    wrapped = _shadow_wrap_text(payload["text"], nonce)
    _shadow_send_to_room(room_id, wrapped)
    return {"room_id": room_id, "sent": True, "duplicate": False}


def verb_shadow_read(room_id: str, after_key: str) -> dict:
    """Read redacted messages after `after_key` (or live model catalog for `__models__`) from an allow-listed Mac room."""
    _check_shadow_room("shadow_read", room_id)
    return _shadow_read_room(room_id, after_key)


def verb_shadow_set_model(room_id: str, family: str, model_id: str, effort: str) -> dict:
    """Switch provider/model/thinking of an idle allow-listed Mac room via fixed-arg daemon-client helper."""
    _check_shadow_room("shadow_set_model", room_id)
    provider = SHADOW_FAMILY_TO_PROVIDER.get(family)
    if not provider:
        raise Refusal(f"shadow_set_model: unknown family {_show(family)}")
    from tools import paseo_ph
    insp = paseo_ph._run("agent", "inspect", room_id, "--json", timeout=8)
    info = paseo_ph._json(insp.stdout) if insp is not None and insp.returncode == 0 else None
    info = _shadow_check_inspect(room_id, info)
    status = str(info.get("Status") or "").lower()
    if status in SHADOW_BUSY_STATUSES:
        raise Refusal("shadow_set_model: room is working; wait until idle")
    pending = info.get("PendingPermissions")
    if isinstance(pending, list) and len(pending) > 0:
        raise Refusal("shadow_set_model: room is waiting for permission")
    available = _shadow_provider_models(provider)
    entry = next((m for m in available if m["id"] == model_id), None)
    if entry is None:
        raise Refusal(f"shadow_set_model: model {_show(model_id)} is not available for {provider}")
    if effort != "default" and effort not in entry["thinking_options"]:
        raise Refusal(f"shadow_set_model: effort {_show(effort)} is not offered for {_show(model_id)}")
    applied = _shadow_apply_model(room_id, provider, model_id, effort)
    return {
        "room_id": room_id,
        "family": family,
        "provider": provider,
        "model": model_id,
        "effort": effort,
        "changed": True,
        "switched_provider": bool(applied.get("switched_provider")),
    }


HANDLERS = {
    "steward_reap": verb_steward_reap,
    "worker_completion": verb_worker_completion,
    "publish_ph": verb_publish_ph,
    "probe": verb_probe,
    "kit": verb_kit,
    "pid_alive": verb_pid_alive,
    "spawn_worker": verb_spawn_worker,
    "kill_worker": verb_kill_worker,
    "start_clevel": verb_start_clevel,
    "spawn_ph": verb_spawn_ph,
    "stop_clevel": verb_stop_clevel,
    "deliver_letter": verb_deliver_letter,
    "agy_list": verb_agy_list,
    "agy_resume": verb_agy_resume,
    "publish_branch": verb_publish_branch,
    "shadow_send": verb_shadow_send,
    "shadow_read": verb_shadow_read,
    "shadow_set_model": verb_shadow_set_model,
    "close_paseo_ph": verb_close_paseo_ph,
}

# Exact argument patterns, in order. start_clevel has its own parser above.
_ARGSPEC = {
    "steward_reap": (PAYLOAD_RE,),
    "worker_completion": (PAYLOAD_RE,),
    "publish_ph": (PAYLOAD_RE,),
    "probe": (),
    "kit": (),
    "pid_alive": (TASK_ID_RE,),
    "spawn_worker": (TASK_ID_RE,),
    "kill_worker": (TASK_ID_RE,),
    "stop_clevel": (_SAFE_TOKEN_RE, SESSION_ID_RE),
    "spawn_ph": (_SAFE_TOKEN_RE, SESSION_ID_RE, roles.PH_PROJECT_RE),
    "deliver_letter": (LETTER_ID_RE,),
    "agy_list": (),
    "agy_resume": (LETTER_ID_RE,),
    "publish_branch": (TASK_ID_RE,),
    "shadow_send": (SHADOW_ROOM_RE, SHADOW_PAYLOAD_RE),
    "shadow_read": (SHADOW_ROOM_RE, SHADOW_AFTER_RE),
    "shadow_set_model": (SHADOW_ROOM_RE, SHADOW_FAMILY_RE, SHADOW_MODEL_RE, SHADOW_EFFORT_RE),
    "close_paseo_ph": (_SAFE_TOKEN_RE, SESSION_ID_RE, SESSION_ID_RE),
}
_TASK_VERBS = frozenset({"pid_alive", "spawn_worker", "kill_worker", "publish_branch"})


def _check_payload(verb: str, arg: str, task_id: str | None = None) -> None:
    """The payload must decode to a JSON object that names what the verb acts
    on. The handlers check the rest (host, paths, branch binding) again."""
    from tools.remote_maintenance import decode
    try:
        row = decode(arg)
    except (ValueError, TypeError) as exc:
        raise Refusal(f"{verb}: malformed payload") from exc
    if verb == "worker_completion":
        good = isinstance(row.get("id"), str) and TASK_ID_RE.fullmatch(row["id"])
    elif verb == "publish_branch":
        good = row.get("id") == task_id
    elif verb == "publish_ph":
        sid = row.get("session_id")
        good = isinstance(sid, str) and re.fullmatch(r"[0-9a-f]{8}", sid)
    else:
        tasks = row.get("tasks")
        good = isinstance(tasks, list) and len(tasks) <= MAX_REAP_TASKS
    if not good:
        raise Refusal(f"{verb}: payload does not name its target")


def _check_args(verb: str, args: list[str]) -> tuple:
    if verb == "publish_branch" and len(args) == 2:
        if not TASK_ID_RE.fullmatch(args[0]) or not PAYLOAD_RE.fullmatch(args[1]):
            raise Refusal("publish_branch: malformed argument")
        _check_payload(verb, args[1], args[0])
        return tuple(args)
    if verb == "start_clevel":
        return _parse_start_clevel(args)
    spec = _ARGSPEC[verb]
    if verb == "spawn_ph" and len(args) == 4 and args[3] == "paseo":   # the optional runner
        spec = (*spec, re.compile("paseo"))
    if len(args) != len(spec):
        raise Refusal(f"{verb} takes {len(spec)} argument(s), got {len(args)}")
    for arg, pattern in zip(args, spec):
        if not pattern.fullmatch(arg):
            raise Refusal(f"{verb}: malformed argument {_show(arg)}")
    if verb in PAYLOAD_VERBS:
        _check_payload(verb, args[0])
    if verb == "shadow_send":
        _decode_shadow_payload(args[1])
    if verb == "stop_clevel" and args[0] not in config.live_c_level_roles():
        raise Refusal(f"stop_clevel: unknown role {_show(args[0])}")
    if verb == "spawn_ph":
        why = roles.ph_lane_refusal(args[0]) or roles.ph_project_refusal(args[2])
        if why:
            raise Refusal(f"spawn_ph: {why}")
    return tuple(args)


def _audit(verb, args: list, ok: bool, error: str | None, *,
           task_id: str | None = None, raw: str | None = None) -> None:
    payload = {
        "verb": verb,
        "args": [str(a)[:MAX_COMMAND_CHARS] for a in args[:MAX_LOG_ARGS]],
        "caller": _caller(),
        "ok": ok,
        "error": _redact(error)[:MAX_ERROR_CHARS] if error else None,
    }
    if raw is not None:
        payload["raw"] = _redact(raw[:MAX_COMMAND_CHARS])
    try:
        with db.get_conn() as conn:
            db.log_event(conn, task_id, ACTOR, "dispatch", payload)
        return
    except Exception as e:  # a lost audit row must not turn a spawn into a retry
        failure = e
    if verb in LOCAL_AUDIT_VERBS and _self_host() in {"winbox", "mac"}:
        # winbox and the Mac hold no DB secret: these verbs audit to a local
        # file instead of needing one.
        try:
            MAINTENANCE_AUDIT_DIR.mkdir(parents=True, exist_ok=True)
            with (MAINTENANCE_AUDIT_DIR / "maintenance.jsonl").open("a", encoding="utf-8") as stream:
                stream.write(json.dumps(payload) + "\n")
            return
        except OSError as e:
            failure = e
    print(f"node_dispatch: audit write failed: {failure}", file=sys.stderr)


def _run(verb: object, args: object) -> tuple[dict, int]:
    shown = verb[:64] if isinstance(verb, str) else None
    log_args = list(args) if isinstance(args, (list, tuple)) else []
    task_id = None
    try:
        if not isinstance(verb, str):
            raise Refusal("verb must be a string")
        if not isinstance(args, (list, tuple)) or not all(isinstance(a, str) for a in args):
            raise Refusal("args must be a list of strings")
        args = list(args)
        if verb not in HANDLERS:
            known = ", ".join(HANDLERS)
            if len(known) > 180:
                known = known[:177] + "..."
            raise Refusal(f"unknown verb {_show(verb)}. Known: {known}")
        parsed = _check_args(verb, args)
        if verb in _TASK_VERBS:
            task_id = args[0]
        out = {"ok": True, "verb": shown, "result": HANDLERS[verb](*parsed)}
        code = 0
    except Refusal as e:
        out, code = {"ok": False, "verb": shown, "error": str(e)}, 2
    except Failure as e:
        out, code = {"ok": False, "verb": shown, "error": str(e)}, 1
    except Exception as e:  # a backend that raised ran and failed
        out, code = {"ok": False, "verb": shown, "error": f"{type(e).__name__}: {e}"}, 1
    if out.get("error"):
        out["error"] = _redact(out["error"])
    _audit(shown, log_args, out["ok"], out.get("error"), task_id=task_id)
    return out, code


def dispatch(verb: str, args: list[str]) -> dict:
    """In-process entry for W2.3: same dict the CLI prints as its JSON line."""
    return _run(verb, args)[0]


def parse_command(raw: str) -> list[str]:
    """SSH_ORIGINAL_COMMAND -> [verb, *args], or Refusal."""
    if not isinstance(raw, str) or not raw.strip():
        raise Refusal("empty command")
    first = raw.split(" ", 1)[0]
    if first == "shadow_send" and raw.count(" ") == 2:
        limit = SHADOW_COMMAND_CHARS
    else:
        payload_form = first in PAYLOAD_VERBS or (first == "publish_branch" and raw.count(" ") == 2)
        limit = PAYLOAD_COMMAND_CHARS if payload_form else MAX_COMMAND_CHARS
    if len(raw) > limit:
        raise Refusal(f"command longer than {limit} chars")
    if any(ord(c) < 32 or ord(c) == 127 for c in raw):
        raise Refusal("control character (NUL, newline, tab, ...) in command")
    try:
        parts = shlex.split(raw)
    except ValueError as e:
        raise Refusal(f"cannot parse command: {e}")
    if not parts:
        raise Refusal("empty command")
    return parts


def run_command(raw: str) -> tuple[dict, int]:
    try:
        parts = parse_command(raw)
    except Refusal as e:
        _audit(None, [], False, str(e),
               raw=raw if isinstance(raw, str) else repr(raw))
        return {"ok": False, "verb": None, "error": str(e)}, 2
    return _run(parts[0], parts[1:])


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    raw = os.environ.get("SSH_ORIGINAL_COMMAND")
    if raw is None:
        raw = shlex.join(argv)
    # Exactly one JSON line on stdout: while a verb runs, fd 1 points at
    # stderr so nothing a backend or child prints can share the channel.
    sys.stdout.flush()
    saved_out, saved_in = os.dup(1), os.dup(0)
    devnull = os.open(os.devnull, os.O_RDONLY)
    try:
        os.dup2(2, 1)
        os.dup2(devnull, 0)
        out, code = run_command(raw)
    finally:
        sys.stdout.flush()
        sys.stderr.flush()
        os.dup2(saved_out, 1)
        os.dup2(saved_in, 0)
        for fd in (saved_out, saved_in, devnull):
            os.close(fd)
    sys.stdout.write(json.dumps(out, ensure_ascii=True, default=str) + "\n")
    sys.stdout.flush()
    return code


if __name__ == "__main__":
    sys.exit(main())
