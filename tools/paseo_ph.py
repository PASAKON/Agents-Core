"""A Project Head that runs inside a Paseo daemon (scripts/paseo/ORG-ADAPTER.md).

Opt-in: only `spawn_ph --runner paseo` writes the claim file
state/locks/project_head-<sid>.paseo. Every function here answers "not mine" for
a session without one, so tmux sessions behave as before.

The claim holds the Paseo agent id, or `label:<sid>` while the start is not
confirmed. Liveness rule: dead only when Paseo says so (agent archived or not
found). A daemon that cannot be asked means ALIVE: unknown is not dead.

    bash scripts/hub/org-python.sh -m tools.paseo_ph configure   # write providers into Paseo's config.json
"""
from __future__ import annotations

import json
import os
import re
import shutil
import stat
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

LOCKS_DIR = ROOT / "state" / "locks"
PH = "project_head"
# clevel_gate.live_lock returns a launcher pid; a Paseo session has none. Nothing
# signals the value, callers only test it.
NO_PID = 1
_ID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
CLAUDE_WRAPPER = ROOT / "scripts" / "paseo" / "as" / "claude"  # runs org-claude.sh
CODEX_WRAPPER = ROOT / "scripts" / "paseo" / "as" / "codex"  # runs org-other.sh codex
OTHER_WRAPPER = ROOT / "scripts" / "paseo" / "org-other.sh"
# Providers a chat could be switched to that have no org wrapper.
UNWRAPPED = ("copilot", "opencode", "pi", "omp", "muse")


class LaunchFailed(Exception):
    """No Paseo agent exists for this start."""


class LaunchUnknown(Exception):
    """An agent may or may not exist; the claim must stay."""


SHARED_HOME = Path("/opt/mooniex-paseo/home")   # contabo.sh installs there, mac.sh in the user's home


def _is_nt() -> bool:
    return os.name == "nt"


def home() -> Path:
    """The daemon's home on this host; scripts/paseo/room.sh has the same rule."""
    if os.environ.get("ORG_PASEO_HOME"):
        return Path(os.environ["ORG_PASEO_HOME"])
    if _is_nt():
        local_app = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return Path(local_app) / "mooniex-paseo" / "home"
    mine = Path.home() / ".local/share/mooniex-paseo/home"
    if SHARED_HOME.is_dir() and (not mine.is_dir() or ((SHARED_HOME / "org-on").exists() and not (mine / "org-on").exists())):
        return SHARED_HOME
    return mine


def _cli() -> str:
    if os.environ.get("ORG_PASEO_CLI"):
        return os.environ["ORG_PASEO_CLI"]
    if _is_nt():
        return str(home().parent / "app/node_modules/@getpaseo/cli/bin/paseo")
    return str(home().parent / "app/node_modules/.bin/paseo")


def _run_detail(*args: str, timeout: float = 20) -> tuple[subprocess.CompletedProcess | None, str | None]:
    env = {k: v for k, v in os.environ.items() if k != "PASEO_AGENT_ID"}
    cli = _cli()
    if _is_nt():
        local_app = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        app_data = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
        env["PATH"] = os.pathsep.join(filter(None, (
            env.get("PATH"),
            str(Path(local_app) / "agy" / "bin"),
            str(Path(app_data) / "npm"),
            str(Path.home() / ".local" / "bin"),
            r"C:\Program Files\nodejs",
        )))
        cmd_prefix = (
            [cli] if cli.lower().endswith((".exe", ".cmd", ".bat"))
            else [shutil.which("node") or "node.exe", cli]
        )
    else:
        # The CLI is a `#!/usr/bin/env node` script. An ssh forced command (the mesh)
        # has a short PATH without Homebrew; appended, so a node already there wins.
        env["PATH"] = os.pathsep.join(filter(None, (env.get("PATH"), "/opt/homebrew/bin", "/usr/local/bin")))
        cmd_prefix = [cli]
    try:
        n = 1 if args[0] == "run" else 2  # --home goes right after the subcommand
        # The CLI writes UTF-8. Windows would decode it as cp1252, and one Thai byte leaves stdout None.
        return (
            subprocess.run([*cmd_prefix, *args[:n], "--home", str(home()), *args[n:]],
                           capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=timeout, env=env),
            None,
        )
    except subprocess.TimeoutExpired:
        return None, f"timeout after {timeout:g}s"
    except (OSError, subprocess.SubprocessError) as exc:
        return None, f"{type(exc).__name__}: {' '.join(str(exc).split())[:120]}"


def _run(*args: str, timeout: float = 20) -> subprocess.CompletedProcess | None:
    return _run_detail(*args, timeout=timeout)[0]


_DEFAULT_RUN = _run


def _json(text: str):
    """The first JSON value that starts a line: the CLI may print notes before it."""
    m = re.search(r"^[\[{]", text or "", re.MULTILINE)
    if not m:
        return None
    try:
        return json.JSONDecoder().raw_decode(text[m.start():])[0]
    except ValueError:
        return None


def enabled() -> bool:
    """The one switch: the file <paseo home>/org-on. Without it no Project Head starts
    or runs under Paseo. Existing claims still count: switching off frees nothing."""
    return (home() / "org-on").exists()


def claim_path(sid: str, locks_dir: Path | None = None, role: str = PH) -> Path:
    """`role` is a C-level only for tools/paseo_clevel.py; every other caller means a Project Head."""
    return Path(locks_dir or LOCKS_DIR) / f"{role}-{sid}.paseo"


# A claim file that is there and cannot be read: it cannot be checked, so it is alive.
UNREADABLE = "?"


def read_claim(sid: str, locks_dir: Path | None = None, role: str = PH) -> str | None:
    """None only when there is no claim file."""
    try:
        return claim_path(sid, locks_dir, role).read_text(encoding="utf-8").strip() or UNREADABLE
    except FileNotFoundError:
        return None
    except (OSError, UnicodeError):
        return UNREADABLE


def _write_claim(path: Path, value: str) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(value, encoding="utf-8")
    os.replace(tmp, path)


LABEL_RETRY_ATTEMPTS = 3
LABEL_RETRY_DELAY_S = 2.0


def _find_by_label(sid: str) -> list[str] | None:
    """Ids of the unarchived agents labelled with this session; None = cannot ask."""
    r = _run("agent", "ls", "--label", f"org.sid={sid}", "--json")
    rows = _json(r.stdout) if r is not None and r.returncode == 0 else None
    if not isinstance(rows, list):
        return None
    return [str(a["id"]) for a in rows
            if isinstance(a, dict) and _ID_RE.fullmatch(str(a.get("id"))) and not a.get("archivedAt")]


def _find_by_label_with_retry(
    sid: str,
    *,
    attempts: int | None = None,
    delay_s: float | None = None,
) -> list[str] | None:
    """Retry `_find_by_label(sid)` briefly after a launch timeout so a slow daemon registration still resolves."""
    tries = max(1, LABEL_RETRY_ATTEMPTS if attempts is None else int(attempts))
    wait_s = LABEL_RETRY_DELAY_S if delay_s is None else float(delay_s)
    last: list[str] | None = None
    for i in range(tries):
        found = _find_by_label(sid)
        if found:
            return found
        last = found
        if i + 1 < tries and wait_s > 0:
            time.sleep(wait_s)
    return last


def recover_pending_claim(
    sid: str,
    *,
    locks_dir: Path | None = None,
    role: str = PH,
    attempts: int | None = None,
    delay_s: float | None = None,
) -> str | None:
    """If `<role>-<sid>.paseo` is stuck at `label:<sid>`, resolve the live agent via `org.sid` and persist the claim."""
    if read_claim(sid, locks_dir, role) != f"label:{sid}":
        return None
    found = _find_by_label_with_retry(sid, attempts=attempts, delay_s=delay_s)
    if found is not None and len(found) == 1:
        aid = found[0]
        _write_claim(claim_path(sid, locks_dir, role), aid)
        return aid
    return None


def agent_id(sid: str, locks_dir: Path | None = None, role: str = PH) -> str | None:
    claim = read_claim(sid, locks_dir, role)
    if claim is None or claim == UNREADABLE:
        return None
    if _ID_RE.fullmatch(claim):
        return claim
    found = _find_by_label(sid)
    return found[0] if found else None


def alive(sid: str, locks_dir: Path | None = None, role: str = PH) -> bool:
    """True when this session holds a Paseo agent that is not known to be gone.
    An idle agent Paseo has closed is alive: a message reopens it."""
    claim = read_claim(sid, locks_dir, role)
    if claim is None:
        return False
    if claim == UNREADABLE:
        return True
    if not _ID_RE.fullmatch(claim):
        found = _find_by_label(sid)
        return found is None or bool(found)
    r = _run("agent", "inspect", claim, "--json")
    if r is None:
        return True
    if r.returncode == 0:
        info = _json(r.stdout)
        return not (isinstance(info, dict) and info.get("Archived") is True)
    for text in (r.stderr, r.stdout):
        err = _json(text)
        if isinstance(err, dict) and (err.get("error") or {}).get("code") == "AGENT_NOT_FOUND":
            return False
    return True


STUCK_ROOM_THRESHOLD_S = 1200.0


def _parse_iso_or_epoch(val) -> float | None:
    if isinstance(val, (int, float)) and val > 0:
        return val / 1000.0 if val > 1e12 else float(val)
    if isinstance(val, str) and val.strip():
        from datetime import datetime, timezone
        s = val.strip()
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        try:
            dt = datetime.fromisoformat(s)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.timestamp()
        except ValueError:
            return None
    return None


def check_room_stall(
    info: dict | None,
    *,
    now: float | None = None,
    threshold_s: float = STUCK_ROOM_THRESHOLD_S,
) -> str | None:
    """Return UTC ISO timestamp if room status is 'running' and updatedAt is older than threshold_s."""
    if not isinstance(info, dict):
        return None
    status = str(info.get("Status") or info.get("status") or "").strip().lower()
    if status != "running":
        return None
    raw_upd = (
        info.get("UpdatedAt")
        or info.get("updatedAt")
        or info.get("statusUpdatedAt")
        or info.get("StatusUpdatedAt")
    )
    upd_ts = _parse_iso_or_epoch(raw_upd)
    if upd_ts is None:
        return None
    now_ts = time.time() if now is None else float(now)
    if (now_ts - upd_ts) > threshold_s:
        from datetime import datetime, timezone
        return datetime.fromtimestamp(upd_ts, tz=timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
    return None


_ROOM_LOCKS_GUARD = __import__("threading").Lock()
_ROOM_LOCKS: dict[str, object] = {}
_RELOAD_LOCK_TIMEOUT_S = 20.0
_RELOAD_LOCK_POLL_S = 0.05


def _room_thread_lock(aid: str):
    import threading
    with _ROOM_LOCKS_GUARD:
        lk = _ROOM_LOCKS.get(aid)
        if lk is None:
            lk = threading.Lock()
            _ROOM_LOCKS[aid] = lk
        return lk


def _room_reload_lock(locks_dir: Path, aid: str, *, timeout_s: float | None = None):
    """Per-room thread + file lock serializing inspect -> reload -> send (Review 2 #1, Review 3).

    Yields `True` when both locks were acquired within `timeout_s`, or `False` on
    timeout / mkdir / open / locking OSError (never raises). Callers MUST NOT reload
    a `closed` room when yielded `False`.
    """
    import contextlib

    @contextlib.contextmanager
    def _cm():
        limit = _RELOAD_LOCK_TIMEOUT_S if timeout_s is None else float(timeout_s)
        deadline = time.monotonic() + max(0.0, limit)
        tlk = _room_thread_lock(aid)
        t_acquired = tlk.acquire(timeout=max(0.0, deadline - time.monotonic()))
        if not t_acquired:
            yield False
            return
        fh = None
        f_acquired = False
        try:
            try:
                lock_dir = Path(locks_dir)
                lock_dir.mkdir(parents=True, exist_ok=True)
                safe_aid = re.sub(r"[^A-Za-z0-9_-]", "_", str(aid))[:80]
                fpath = lock_dir / f".reload-{safe_aid}.lock"
                fh = open(fpath, "a+b")
            except OSError:
                yield False
                return

            while True:
                try:
                    if _is_nt():
                        import msvcrt
                        fh.seek(0)
                        msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                    else:
                        import fcntl
                        fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    f_acquired = True
                    break
                except OSError:
                    rem = deadline - time.monotonic()
                    if rem <= 0:
                        yield False
                        return
                    time.sleep(min(_RELOAD_LOCK_POLL_S, rem))

            yield True
        finally:
            if f_acquired and fh is not None:
                try:
                    if _is_nt():
                        import msvcrt
                        fh.seek(0)
                        msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
                    else:
                        import fcntl
                        fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
                except OSError:
                    pass
            if fh is not None:
                try:
                    fh.close()
                except OSError:
                    pass
            tlk.release()

    return _cm()


def _reload_timeout_s() -> float:
    """Timeout in seconds for reloading an asleep Paseo room (config/letter-delivery.yaml)."""
    try:
        import yaml  # type: ignore
        raw = yaml.safe_load((ROOT / "config" / "letter-delivery.yaml").read_text(encoding="utf-8"))
        val = ((raw or {}).get("reload") or {}).get("timeout_s", 60)
        return max(10.0, float(val))
    except Exception:
        return 60.0


def _inspect_info_and_alive(call_run, target_id: str) -> tuple[bool, dict | None]:
    r_insp, _ = call_run("agent", "inspect", target_id, "--json")
    if r_insp is None:
        return True, None
    if r_insp.returncode == 0:
        parsed = _json(r_insp.stdout)
        info = parsed if isinstance(parsed, dict) else None
        archived = bool(
            isinstance(info, dict)
            and (info.get("Archived") is True or info.get("archived") is True or info.get("archivedAt"))
        )
        return (not archived), info
    for body in (r_insp.stderr, r_insp.stdout):
        err = _json(body)
        if isinstance(err, dict) and (err.get("error") or {}).get("code") == "AGENT_NOT_FOUND":
            return False, None
    return True, None


NO_SESSION_YET = "lacks persistence"  # Paseo's words when `agent reload` finds no stored session
WAKE_DEDUP_TTL_S = 1200.0  # 20m, matching room stall window


def _inbox_drain_token(box_dir: Path) -> str:
    """Read `<box>/.drained` (written by lib.mailbox.drain on every turn start),
    without following symlinks or blocking on FIFOs."""
    if not box_dir.is_dir() or box_dir.is_symlink():
        return "no_box"
    marker = box_dir / ".drained"
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(str(marker), flags)
    except OSError:
        return "0"
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            return "0"
        val = os.read(fd, 64).decode("utf-8", "replace").strip()
        return val or str(st.st_mtime_ns)
    except OSError:
        return "0"
    finally:
        os.close(fd)


def wake_detail(
    sid: str,
    text: str,
    locks_dir: Path | None = None,
    role: str = PH,
    *,
    now: float | None = None,
) -> dict | None:
    """Queue `text` in the session's Paseo chat and report whether the room looks stuck.

    Returns None when not a Paseo session.

    ORG-283133 S2 Part D + Review 2 #1: take a per-room lock around inspect ->
    (if still `closed` and not archived: reload once with a longer timeout) -> send.
    NEVER reloads a `running` or `idle` room, and never reloads twice concurrently.
    """
    def _call_run(*args: str, timeout: float = 20) -> tuple[subprocess.CompletedProcess | None, str | None]:
        if text == RESTARTED:
            timeout = max(timeout, 120 if args[:2] == ("agent", "reload") else 60)
        if _run is _DEFAULT_RUN:
            return _run_detail(*args, timeout=timeout)
        res = _run(*args, timeout=timeout)
        return res, (None if res is not None else f"command returned None (timeout>{timeout:g}s or spawn error)")

    claim = read_claim(sid, locks_dir, role)
    if claim is None:
        return None
    if claim == UNREADABLE:
        is_alive = True
    elif not _ID_RE.fullmatch(claim):
        found = _find_by_label(sid)
        is_alive = found is None or bool(found)
    else:
        is_alive = True
    if not is_alive:
        return None
    aid = agent_id(sid, locks_dir, role)
    if aid is None:
        return {"woke": False, "stuck_since": None, "agent_id": None, "reloaded": False, "error": "missing agent_id"}

    ldir = Path(locks_dir or LOCKS_DIR)
    is_wake_nudge = text.startswith("[New message from ")
    marker_path = ldir / f".paseo-wake-queued-{aid}.json"
    if is_wake_nudge:
        inbox_root = ldir.parent / "inbox"
        box_dir = inbox_root / f"{role}-{sid}"
        if box_dir.is_dir():
            from lib import mailbox
            if not mailbox.peek(role, sid, root=inbox_root):
                try:
                    marker_path.unlink(missing_ok=True)
                except OSError:
                    pass
                return {
                    "woke": True,
                    "deduped": True,
                    "reason": "inbox_empty",
                    "stuck_since": None,
                    "agent_id": aid,
                    "reloaded": False,
                    "error": None,
                }

    with _room_reload_lock(ldir, aid) as lock_acquired:
        # Inspect INSIDE the lock so a second concurrent wake observes the room
        # AFTER the first wake reloaded and sent (never double-reloading a running room).
        is_alive, info = _inspect_info_and_alive(_call_run, aid)
        if not is_alive:
            return None

        reloaded = False
        status = str((info or {}).get("Status") or (info or {}).get("status") or "").strip().lower()
        updated_at = str((info or {}).get("updatedAt") or (info or {}).get("UpdatedAt") or "")
        if isinstance(info, dict) and status == "closed":
            if not lock_acquired:
                return {
                    "woke": False,
                    "stuck_since": None,
                    "agent_id": aid,
                    "reloaded": False,
                    "error": "reload lock busy",
                }
            r_rel, rel_err = _call_run("agent", "reload", aid, timeout=_reload_timeout_s())
            if r_rel is None or r_rel.returncode != 0:
                said = f"{r_rel.stderr or ''} {r_rel.stdout or ''}" if r_rel is not None else ""
                # A room whose provider was just switched has no session to reload yet; `agent send` opens its first.
                if NO_SESSION_YET not in said:
                    tail = rel_err or " ".join(str((r_rel.stderr or r_rel.stdout) if r_rel else "").split())[:160]
                    return {
                        "woke": False,
                        "stuck_since": None,
                        "agent_id": aid,
                        "reloaded": False,
                        "error": f"reload failed: {tail or 'unknown'}",
                    }
            else:
                reloaded = True

        stuck_since = check_room_stall(info, now=now)
        if is_wake_nudge and isinstance(info, dict) and status == "error":
            # Do not pile up un-switched queue items behind a dead/rate-limited runtime:
            # Paseo holds the queue (`held=1`) on dispatch error, blocking User UI provider switches.
            # The letter is already persisted in `state/inbox/<role>-<sid>/` and drains on next turn.
            try:
                marker_path.unlink(missing_ok=True)
            except OSError:
                pass
            return {
                "woke": False,
                "stuck_since": stuck_since,
                "agent_id": aid,
                "reloaded": False,
                "error": "room status is error; skipped queueing wake nudge to avoid holding provider switch queue",
            }
        now_ts = float(now if now is not None else time.time())
        cur_drain = _inbox_drain_token(ldir.parent / "inbox" / f"{role}-{sid}")
        if is_wake_nudge:
            if status == "running":
                m: dict | None = None
                if marker_path.is_file() and not marker_path.is_symlink():
                    try:
                        parsed = json.loads(marker_path.read_text(encoding="utf-8"))
                        if isinstance(parsed, dict):
                            m = parsed
                    except (OSError, ValueError):
                        m = None
                if m is not None:
                    deduped = False
                    if "queued_at" in m:
                        q_at = m.get("queued_at")
                        if (
                            isinstance(q_at, (int, float))
                            and not isinstance(q_at, bool)
                            and 0 <= (now_ts - float(q_at)) < WAKE_DEDUP_TTL_S
                            and m.get("drain_token") == cur_drain
                        ):
                            deduped = True
                    elif updated_at and m.get("updated_at") == updated_at:
                        # Legacy marker written before queued_at + drain_token existed.
                        deduped = True
                    if deduped:
                        return {
                            "woke": True,
                            "deduped": True,
                            "stuck_since": stuck_since,
                            "agent_id": aid,
                            "reloaded": False,
                            "error": None,
                        }
            else:
                try:
                    marker_path.unlink(missing_ok=True)
                except OSError:
                    pass

        r, run_err = _call_run("agent", "send", "--no-wait", "--behavior", "queue", aid, "--", text)
        woke = r is not None and r.returncode == 0
        if is_wake_nudge and status == "running" and woke:
            try:
                marker_path.parent.mkdir(parents=True, exist_ok=True)
                marker_path.write_text(
                    json.dumps(
                        {"queued_at": now_ts, "drain_token": cur_drain, "updated_at": updated_at}
                    )
                    + "\n",
                    encoding="utf-8",
                )
            except OSError:
                pass

    error: str | None = None
    if not woke:
        if r is None:
            error = run_err or "paseo agent send returned None"
        else:
            tail = " ".join(str(r.stderr or r.stdout or "").split())[:160]
            error = f"rc={r.returncode}: {tail}" if tail else f"rc={r.returncode}"
    return {
        "woke": woke,
        "stuck_since": stuck_since,
        "agent_id": aid,
        "reloaded": reloaded,
        "error": error,
    }


def wake(sid: str, text: str, locks_dir: Path | None = None, role: str = PH) -> bool | None:
    """Queue `text` in the session's Paseo chat. None = not a Paseo session
    (the caller wakes it the usual way)."""
    detail = wake_detail(sid, text, locks_dir=locks_dir, role=role)
    return None if detail is None else bool(detail["woke"])


_DEFAULT_WAKE = wake


SHADOW_ROOMS_CONFIG = ROOT / "config" / "shadow-rooms.yaml"
DYNAMIC_SHADOW_ROOMS_PATH = ROOT / "state" / "shadow-tab" / "dynamic-rooms.json"
SHADOW_TABS_DIR = ROOT / "state" / "shadow-tab" / "tabs"
SHADOW_ROOMS_DIR = ROOT / "state" / "shadow-tab" / "rooms"


def _load_dynamic_shadow_rooms(dynamic_path: Path | None = None) -> list[dict]:
    """Read state/shadow-tab/dynamic-rooms.json -> list of valid room entry dicts."""
    path = DYNAMIC_SHADOW_ROOMS_PATH if dynamic_path is None else dynamic_path
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    rows = raw.get("rooms") if isinstance(raw, dict) else None
    if not isinstance(rows, list):
        return []
    return [
        r for r in rows
        if isinstance(r, dict) and isinstance(r.get("id"), str) and re.fullmatch(r"[0-9a-f]{8}", r["id"])
    ]


def _save_dynamic_shadow_rooms(rooms: list[dict], dynamic_path: Path | None = None) -> None:
    """Write state/shadow-tab/dynamic-rooms.json atomically (0600)."""
    path = DYNAMIC_SHADOW_ROOMS_PATH if dynamic_path is None else dynamic_path
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump({"rooms": rooms}, fh, ensure_ascii=False, indent=2)
        fh.write("\n")
    os.replace(tmp, path)


def _shadow_rooms_by_ph(
    config_path: Path | None = None,
    dynamic_path: Path | None = None,
) -> dict[str, dict]:
    """Merge static config/shadow-rooms.yaml with dynamic-rooms.json -> {ph_sid: entry}."""
    path = SHADOW_ROOMS_CONFIG if config_path is None else config_path
    entries: list[dict] = []
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        lines = []
    cur: dict | None = None
    in_rooms = False
    for raw in lines:
        line = raw.split("#", 1)[0].rstrip()
        if not line.strip():
            continue
        if not line.startswith((" ", "\t")):
            in_rooms = line.strip() == "rooms:"
            cur = None
            continue
        if not in_rooms:
            continue
        m_id = re.match(r"^\s*-\s*id\s*:\s*['\"]?([0-9a-f]{8})['\"]?\s*$", line)
        if m_id:
            cur = {"id": m_id.group(1)}
            entries.append(cur)
            continue
        if cur is None:
            continue
        m_kv = re.match(r"^\s*(ph_sid|host|label)\s*:\s*(.+?)\s*$", line)
        if m_kv:
            val = m_kv.group(2).strip().strip("'\"")
            cur[m_kv.group(1)] = val
    out: dict[str, dict] = {}
    for e in entries:
        ph_sid = e.get("ph_sid", "")
        if re.fullmatch(r"[0-9a-f]{8}", ph_sid):
            out[ph_sid] = e
    for d in _load_dynamic_shadow_rooms(dynamic_path):
        ph_sid = str(d.get("ph_sid") or "")
        if re.fullmatch(r"[0-9a-f]{8}", ph_sid):
            out[ph_sid] = d
    return out


def _shadow_providers_map() -> dict[str, dict]:
    """Return {provider_name: spec} for enabled shadow-tab providers in home()/config.json."""
    try:
        cfg = json.loads((home() / "config.json").read_text(encoding="utf-8"))
        provs = cfg.get("agents", {}).get("providers", {})
    except (OSError, ValueError, AttributeError):
        return {}
    if not isinstance(provs, dict):
        return {}
    return {name: spec for name, spec in provs.items() if _is_shadow_tab(spec)}


def _find_shadow_tab_agent(room_id: str, tabs_dir: Path | None = None) -> str | None:
    """Locate the live, unarchived Contabo Paseo shadow tab agentId for `room_id`."""
    r = _run("agent", "ls", "--json")
    rows = _json(r.stdout) if r is not None and r.returncode == 0 else None
    if not isinstance(rows, list):
        return None
    live = [a for a in rows if isinstance(a, dict) and not a.get("archivedAt") and _ID_RE.fullmatch(str(a.get("id") or ""))]
    if not live:
        return None
    live_ids = {str(a["id"]) for a in live}

    # 1. Recorded tab -> room binding files written by shadow-acp.py.
    tdir = SHADOW_TABS_DIR if tabs_dir is None else tabs_dir
    if tdir.is_dir():
        for p in sorted(tdir.glob("*.json")):
            if p.stem not in live_ids:
                continue
            try:
                data = json.loads(p.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if isinstance(data, dict) and data.get("room_id") == room_id:
                return p.stem

    shadow_provs = _shadow_providers_map()
    pinned_provs = {
        name for name, spec in shadow_provs.items()
        if (spec.get("command") or [])[-2:] == ["--room", room_id]
    }
    marker = f"Editor#{room_id[:3]}"

    # 2. Label match, legacy pinned provider match, or title + shadow provider match.
    for a in live:
        labels = a.get("labels") if isinstance(a.get("labels"), dict) else {}
        if labels.get("org.shadow_room") == room_id:
            return str(a["id"])
    for a in live:
        prov = str(a.get("provider") or a.get("Provider") or "")
        if prov in pinned_provs:
            return str(a["id"])
    for a in live:
        prov = str(a.get("provider") or a.get("Provider") or "")
        title = str(a.get("title") or a.get("name") or a.get("Name") or "")
        if prov in shadow_provs and marker in title:
            return str(a["id"])
    return None


def shadow_tab_send(
    ph_sid: str,
    text: str,
    *,
    config_path: Path | None = None,
    tabs_dir: Path | None = None,
) -> bool | None:
    """Queue `text` into the live Contabo Paseo shadow tab mapped to `ph_sid`.

    Returns:
      True  - queued into the shadow tab (`shadow-acp.py` forwards to the Mac room).
      False - a live shadow tab was found, but `paseo agent send` failed.
      None  - `ph_sid` is not mapped, Paseo is disabled, or no live shadow tab exists.
    """
    if len(text) > 8000:
        raise ValueError(f"shadow_tab_send text too long ({len(text)} > 8000 chars)")
    if not enabled():
        return None
    entry = _shadow_rooms_by_ph(config_path).get(ph_sid)
    if not entry:
        return None
    aid = _find_shadow_tab_agent(entry["id"], tabs_dir=tabs_dir)
    if not aid:
        return None
    tdir = SHADOW_TABS_DIR if tabs_dir is None else tabs_dir
    if not (tdir / f"{aid}.json").exists():
        try:
            _write_shadow_tab_binding(tdir, aid, {
                "tab_agent_id": aid,
                "room_id": entry["id"],
                "ph_sid": entry.get("ph_sid", ph_sid),
                "host": entry.get("host"),
                "label": entry.get("label"),
            })
        except OSError:
            pass
    r = _run("agent", "send", "--no-wait", "--behavior", "queue", aid, "--", text)
    return r is not None and r.returncode == 0


def _git_bash_exe() -> str:
    default_git_bash = Path(r"C:\Program Files\Git\bin\bash.exe")
    if default_git_bash.is_file():
        return str(default_git_bash)
    return shutil.which("bash") or "bash.exe"


def providers() -> dict:
    """The `agents.providers` block that puts the org wrappers on the built-in providers."""
    if _is_nt():
        bash_exe = _git_bash_exe()
        block = {
            "claude": {"command": [bash_exe, str(CLAUDE_WRAPPER)]},
            "codex": {"command": [bash_exe, str(CODEX_WRAPPER)]},
            "antigravity": {"command": [bash_exe, str(OTHER_WRAPPER), "agy", "acp"]},
        }
    else:
        block = {
            "claude": {"command": [str(CLAUDE_WRAPPER)]},
            "codex": {"command": [str(CODEX_WRAPPER)]},
            "antigravity": {"command": [str(OTHER_WRAPPER), "agy", "acp"]},
        }
    block.update({name: {"enabled": False} for name in UNWRAPPED})
    return block


def shadow_providers(
    hosts: tuple[str, ...] = ("mac", "winbox"),
    families: tuple[str, ...] = ("claude", "codex", "agy"),
) -> dict[str, dict]:
    """Shared zero-model shadow connector providers for config.json."""
    venv_py = str(ROOT / ".venv/bin/python")
    acp = str(ROOT / "scripts/paseo/shadow-acp.py")
    fam_labels = {"claude": "Claude", "codex": "Codex", "agy": "Antigravity"}
    host_labels = {"mac": "Mac", "winbox": "Windows"}
    out: dict[str, dict] = {}
    for h in hosts:
        if h not in host_labels:
            continue
        short = "win" if h == "winbox" else h
        for f in families:
            if f not in fam_labels:
                continue
            out[f"{short}-{f}"] = {
                "extends": "acp",
                "label": f"{fam_labels[f]} \u00b7 {host_labels[h]}",
                "command": [venv_py, acp, "--host", h, "--family", f],
            }
    return out


def ensure_shadow_providers(
    hosts: tuple[str, ...] = ("mac", "winbox"),
    families: tuple[str, ...] = ("claude", "codex", "agy"),
    *,
    reload: bool = True,
) -> dict[str, dict]:
    """Register shared shadow connector providers in home()/config.json and reload daemon."""
    path = home() / "config.json"
    cfg = json.loads(path.read_text(encoding="utf-8"))
    added = shadow_providers(hosts=hosts, families=families)
    provs = cfg.setdefault("agents", {}).setdefault("providers", {})
    for key in added:
        provs.pop(key, None)
    provs.update(added)
    tmp = path.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(cfg, fh, indent=2)
        fh.write("\n")
    os.replace(tmp, path)
    if reload:
        _run("reload")
    return added


def _write_shadow_tab_binding(tdir: Path, tab_aid: str, payload: dict) -> Path:
    tdir.mkdir(parents=True, exist_ok=True)
    tpath = tdir / f"{tab_aid}.json"
    tmp = tpath.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2)
        fh.write("\n")
    os.replace(tmp, tpath)
    return tpath


def _find_existing_shadow_tab(rows: list, room_id: str) -> str | None:
    """The live tab of this room. Matched on the room only: a tab of the same PH on another room
    has that other room as its cwd, so reusing it would wire the letters to the wrong chat."""
    for a in rows:
        if not isinstance(a, dict) or a.get("archivedAt"):
            continue
        aid = str(a.get("id") or "")
        if not _ID_RE.fullmatch(aid):
            continue
        labels = a.get("labels") if isinstance(a.get("labels"), dict) else {}
        if labels.get("org.shadow_room") == room_id:
            return aid
    return None


def _retry_agent_ls(*, attempts: int = 3, delay_s: float = 2.0, timeout: float = 60) -> list | None:
    """List Contabo Paseo agents with retries for slow daemon timeouts (20s -> 60s)."""
    tries = max(1, int(attempts))
    for i in range(tries):
        r = _run("agent", "ls", "--json", timeout=timeout)
        rows = _json(r.stdout) if r is not None and r.returncode == 0 else None
        if isinstance(rows, list):
            return rows
        if i + 1 < tries and delay_s > 0:
            time.sleep(delay_s)
    return None


def open_shadow_tab(
    *,
    ph_sid: str,
    room_id: str,
    host: str,
    lane: str,
    owner_sid: str,
    project: str,
    family: str = "agy",
    dynamic_path: Path | None = None,
    tabs_dir: Path | None = None,
    rooms_dir: Path | None = None,
    locks_dir: Path | None = None,
    attempts: int = 3,
    delay_s: float = 2.0,
) -> dict:
    """Open the Contabo chat of a remote Project Head or worker.

    A C-level's own helper (a project with a position in session_names.PH_POSITIONS, or a `Cto...` one) is a
    worker: a tab inside the owning CXO's workspace. Any other project is a Project Head the CEO talks to
    himself: its own row on the home page, under Projects (CEO 27 Dec 2026, on the app's two screens)."""
    if not re.fullmatch(r"[0-9a-f]{8}", ph_sid or ""):
        raise ValueError(f"invalid ph_sid {ph_sid!r}")
    if not re.fullmatch(r"[0-9a-f]{8}", room_id or ""):
        raise ValueError(f"invalid room_id {room_id!r}")
    if host not in ("mac", "winbox"):
        raise ValueError(f"invalid host {host!r}")
    if family not in ("agy", "codex", "claude"):
        raise ValueError(f"invalid family {family!r}")

    owner_aid = agent_id(owner_sid, locks_dir=locks_dir, role=lane)
    if not owner_aid:
        raise LaunchFailed(f"owning CXO {lane}-{owner_sid} has no Paseo agent id on Contabo")
    rows = _retry_agent_ls(attempts=attempts, delay_s=delay_s, timeout=60)
    if not isinstance(rows, list):
        raise LaunchFailed("cannot list Contabo Paseo agents to locate owning CXO workspace")
    cxo_ws_id = next(
        (str(a.get("workspaceId") or "") for a in rows if isinstance(a, dict) and a.get("id") == owner_aid and not a.get("archivedAt")),
        "",
    )
    if not cxo_ws_id:
        raise LaunchFailed(f"cannot find active workspaceId for owning CXO {lane}-{owner_sid} ({owner_aid})")

    from lib import session_names
    host_short = "win" if host == "winbox" else host
    host_emoji = "🖥️" if host == "winbox" else "💻"
    prov_name = f"{host_short}-{family}"
    pos = session_names.ph_position(project)
    home_row = pos == "PH" and not project.casefold().startswith(lane.casefold())
    if pos == "PH" and not home_row:
        pos = "Dev"
    short_proj = project[3:] if project.startswith("Cto") and len(project) > 3 else project
    if home_row:
        # Home-page Project Head names do not change (CEO 2026-12-29, ORG-283133 §4f).
        title = f"{host_emoji} {pos}#{ph_sid[:3]} - {short_proj}"
    else:
        # Drawer-tab worker uses the single builder in lib/session_names.py.
        worker_role = session_names.worker_role_for_position(pos)
        title = session_names.worker_name(worker_role, ph_sid, lane, project, host=host)
    ws_id = cxo_ws_id
    if home_row:
        from tools import paseo_clevel
        ws_id = paseo_clevel.own_room(title, home_screen_ph=True)

    # Write dynamic-rooms.json, rooms/<room_id>/binding.json BEFORE `paseo run` so shadow-acp
    # binds on the very first prompt even before `tabs/<agent_id>.json` exists.
    dyn_rooms = [r for r in _load_dynamic_shadow_rooms(dynamic_path) if r.get("id") != room_id and r.get("ph_sid") != ph_sid]
    dyn_rooms.append({
        "id": room_id,
        "ph_sid": ph_sid,
        "host": host,
        "owner_role": lane,
        "owner_sid": owner_sid,
        "project": project,
        "work_name": project,
        "label": title,
    })
    _save_dynamic_shadow_rooms(dyn_rooms, dynamic_path)

    rdir = (SHADOW_ROOMS_DIR if rooms_dir is None else rooms_dir) / room_id
    rdir.mkdir(parents=True, exist_ok=True)
    binding_payload = {
        "host": host,
        "room_id": room_id,
        "ph_sid": ph_sid,
        "workspace_id": ws_id,
        "home_row": home_row,
        "owner_role": lane,
        "owner_sid": owner_sid,
        "project": project,
        "work_name": project,
        "family": family,
    }
    bpath = rdir / "binding.json"
    btmp = bpath.with_suffix(".tmp")
    bfd = os.open(btmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(bfd, "w", encoding="utf-8") as bfh:
        json.dump(binding_payload, bfh, ensure_ascii=False, indent=2)
        bfh.write("\n")
    os.replace(btmp, bpath)

    # A room that already has a live tab keeps it: a second open must not make a duplicate.
    tab_aid = _find_existing_shadow_tab(rows, room_id) or ""
    tries = max(1, int(attempts))
    for i in range(tries):
        if tab_aid:
            break
        run_res = _run(
            "run", "--no-wait", "--json",
            "--workspace", ws_id,
            "--cwd", str(rdir),
            "--provider", prov_name,
            "--title", title,
            "--label", f"org.shadow_room={room_id}",
            "--label", f"org.ph_sid={ph_sid}",
            "--", f"เชื่อมต่อกล่องเงา {project} บน {host} พร้อมรับคำสั่ง",
            timeout=60,
        )
        out = _json(run_res.stdout) if run_res is not None and run_res.returncode == 0 else None
        cand = str(out.get("agentId")) if isinstance(out, dict) else ""
        if _ID_RE.fullmatch(cand):
            tab_aid = cand
            break
        if delay_s > 0:
            time.sleep(delay_s)
        # The call may have timed out here while the daemon still made the tab, the last try included.
        check_rows = _retry_agent_ls(attempts=attempts, delay_s=delay_s, timeout=60)
        if not isinstance(check_rows, list):
            break  # cannot tell whether it exists: running again could make a duplicate
        tab_aid = _find_existing_shadow_tab(check_rows, room_id) or ""

    if not _ID_RE.fullmatch(tab_aid):
        raise LaunchFailed(f"paseo run failed for shadow tab {room_id} ({prov_name})")

    tdir = SHADOW_TABS_DIR if tabs_dir is None else tabs_dir
    _write_shadow_tab_binding(tdir, tab_aid, binding_payload)

    # Update ONLY the agent name; NEVER rename the owning CXO's shared workspace.
    _run("agent", "update", tab_aid, "--name", title)
    return {
        "tab_agent_id": tab_aid,
        "workspace_id": ws_id,
        "room_id": room_id,
        "ph_sid": ph_sid,
        "provider": prov_name,
        "title": title,
    }


def _ls_rows(kind: str) -> list[dict] | None:
    """Return Paseo's unarchived rows for `agent` or `workspace`, or None if unreadable."""
    r = _run(kind, "ls", "--json")
    rows = _json(r.stdout) if r is not None and r.returncode == 0 else None
    return [x for x in rows if isinstance(x, dict)] if isinstance(rows, list) else None


def _write_closing_marker(
    closing_file: Path,
    error: str,
    *,
    prev: dict | None = None,
    remote_verified: bool = False,
    tab_archived: bool = False,
) -> dict:
    """Atomically write/update `.closing` marker (attempts, last_error, tab_archived)."""
    from datetime import datetime, timezone

    prev_attempts = int((prev or {}).get("attempts") or 0)
    rec = {
        "updated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "attempts": prev_attempts + 1,
        "last_error": error,
        "remote_verified": bool(remote_verified),
        "tab_archived": bool(tab_archived or (prev or {}).get("tab_archived")),
    }
    closing_file.parent.mkdir(parents=True, exist_ok=True)
    tmp = closing_file.parent / f".{closing_file.name}.tmp"
    tmp.write_text(json.dumps(rec, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(tmp, closing_file)
    return rec


def close_shadow_ph(
    ph_sid: str,
    *,
    dynamic_path: Path | None = None,
    tabs_dir: Path | None = None,
    rooms_dir: Path | None = None,
    locks_dir: Path | None = None,
    config_path: Path | None = None,
) -> dict:
    """Close a remote Paseo PH via mesh only when verified, archive its Contabo shadow tab, and reclaim local state."""
    if not re.fullmatch(r"[0-9a-f]{8}", ph_sid or ""):
        raise ValueError(f"invalid ph_sid {ph_sid!r}")
    ldir = Path(locks_dir or LOCKS_DIR)
    tdir = SHADOW_TABS_DIR if tabs_dir is None else tabs_dir
    rroot = SHADOW_ROOMS_DIR if rooms_dir is None else rooms_dir

    entry = _shadow_rooms_by_ph(config_path=config_path, dynamic_path=dynamic_path).get(ph_sid) or {}
    room_id = str(entry.get("id") or "")
    host = str(entry.get("host") or "")
    lane = str(entry.get("owner_role") or "")
    owner_sid = str(entry.get("owner_sid") or "")

    remote_file = ldir / f"{PH}-{ph_sid}.remote"
    spawned_file = ldir / f"{PH}-{ph_sid}.spawned_by"
    closing_file = ldir / f"{PH}-{ph_sid}.closing"
    if not host and remote_file.is_file():
        host = remote_file.read_text(encoding="utf-8").strip()
    if (not lane or not owner_sid) and spawned_file.is_file():
        sp = spawned_file.read_text(encoding="utf-8").strip()
        parts = sp.split(":")
        if len(parts) == 3 and parts[0] == "cxo":
            lane, owner_sid = lane or parts[1], owner_sid or parts[2]

    tab_aid = _find_shadow_tab_agent(room_id, tabs_dir=tdir) if room_id else None
    if not tab_aid and tdir.is_dir():
        for p in sorted(tdir.glob("*.json")):
            try:
                data = json.loads(p.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if isinstance(data, dict) and data.get("ph_sid") == ph_sid:
                tab_aid = p.stem
                room_id = room_id or str(data.get("room_id") or "")
                break

    if not host:
        if tab_aid:
            return {
                "closed": False,
                "verified": False,
                "local_only": True,
                "reason": "local_only_tab",
                "ph_sid": ph_sid,
                "room_id": room_id or None,
                "tab_agent_id": tab_aid,
                "host": None,
                "remote": None,
            }
        return {
            "closed": False,
            "verified": False,
            "reason": "missing_host",
            "ph_sid": ph_sid,
            "room_id": room_id or None,
            "tab_agent_id": None,
            "host": None,
            "remote": None,
        }

    if not lane or not owner_sid:
        return {
            "closed": False,
            "verified": False,
            "reason": "missing_owner",
            "ph_sid": ph_sid,
            "room_id": room_id or None,
            "tab_agent_id": tab_aid,
            "host": host,
            "remote": None,
        }

    prev_closing: dict = {}
    if closing_file.is_file():
        try:
            loaded = json.loads(closing_file.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                prev_closing = loaded
        except (OSError, ValueError):
            prev_closing = {}

    # Always ask the remote again on each retry (cheap & idempotent when genuinely closed,
    # and catches a PH reopened under the same sid instead of trusting a stale cached flag).
    from lib import mesh
    try:
        remote_res = mesh.dispatch(host, "close_paseo_ph", lane, owner_sid, ph_sid, timeout=60)
    except Exception as exc:  # noqa: BLE001 -- preserve route & tab on unreachable/failed dispatch
        reason = f"remote_error: {type(exc).__name__}: {exc}"
        _write_closing_marker(closing_file, reason, prev=prev_closing, remote_verified=False)
        return {
            "closed": False,
            "verified": False,
            "reason": reason,
            "ph_sid": ph_sid,
            "room_id": room_id or None,
            "tab_agent_id": tab_aid,
            "host": host,
            "remote": None,
        }

    res_inner = remote_res.get("result") if isinstance(remote_res, dict) else None
    is_proven = (
        isinstance(remote_res, dict)
        and remote_res.get("ok") is True
        and isinstance(res_inner, dict)
        and res_inner.get("closed") is True
        and res_inner.get("verified") is True
    )
    if not is_proven:
        if isinstance(remote_res, dict) and remote_res.get("ok") is False:
            reason = f"remote_refused: {remote_res.get('error') or 'ok=false'}"
        else:
            reason = "remote_unverified: missing verified=true"
        _write_closing_marker(closing_file, reason, prev=prev_closing, remote_verified=False)
        return {
            "closed": False,
            "verified": False,
            "reason": reason,
            "ph_sid": ph_sid,
            "room_id": room_id or None,
            "tab_agent_id": tab_aid,
            "host": host,
            "remote": remote_res,
        }

    tab_archived = bool(prev_closing.get("tab_archived"))
    if tab_aid:
        try:
            tab = json.loads((tdir / f"{tab_aid}.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            tab = {}
        if not tab_archived:
            ar = _run("agent", "archive", tab_aid, timeout=60)
            if ar is None or ar.returncode != 0:
                rows = _ls_rows("agent")
                if rows is not None and not any(row.get("id") == tab_aid for row in rows):
                    tab_archived = True
                else:
                    reason = f"local_tab_archive_failed: rc={'timeout' if ar is None else ar.returncode}"
                    _write_closing_marker(
                        closing_file, reason, prev=prev_closing,
                        remote_verified=True, tab_archived=False,
                    )
                    return {
                        "closed": False,
                        "verified": False,
                        "remote_verified": True,
                        "reason": reason,
                        "ph_sid": ph_sid,
                        "room_id": room_id or None,
                        "tab_agent_id": tab_aid,
                        "host": host,
                        "remote": remote_res,
                    }
            else:
                tab_archived = True
        if isinstance(tab, dict) and tab.get("home_row") is True and tab.get("workspace_id"):
            ws_id = str(tab["workspace_id"])
            wr = _run("workspace", "archive", ws_id, timeout=60)
            if wr is None or wr.returncode != 0:
                ws_rows = _ls_rows("workspace")
                if ws_rows is None or any(row.get("workspaceId") == ws_id or row.get("id") == ws_id for row in ws_rows):
                    reason = f"local_workspace_archive_failed: rc={'timeout' if wr is None else wr.returncode}"
                    _write_closing_marker(
                        closing_file, reason, prev=prev_closing,
                        remote_verified=True, tab_archived=True,
                    )
                    return {
                        "closed": False,
                        "verified": False,
                        "remote_verified": True,
                        "reason": reason,
                        "ph_sid": ph_sid,
                        "room_id": room_id or None,
                        "tab_agent_id": tab_aid,
                        "host": host,
                        "remote": remote_res,
                    }
        (tdir / f"{tab_aid}.json").unlink(missing_ok=True)

    if room_id:
        shutil.rmtree(rroot / room_id, ignore_errors=True)
    remote_file.unlink(missing_ok=True)
    spawned_file.unlink(missing_ok=True)
    closing_file.unlink(missing_ok=True)

    dyn_rooms = [r for r in _load_dynamic_shadow_rooms(dynamic_path) if r.get("ph_sid") != ph_sid and (not room_id or r.get("id") != room_id)]
    _save_dynamic_shadow_rooms(dyn_rooms, dynamic_path)

    return {
        "closed": True,
        "verified": True,
        "ph_sid": ph_sid,
        "room_id": room_id or None,
        "tab_agent_id": tab_aid,
        "host": host or None,
        "remote": remote_res,
        "handoff": res_inner.get("handoff") if isinstance(res_inner, dict) else None,
        "already": bool(res_inner.get("already")) if isinstance(res_inner, dict) else False,
    }


def _is_shadow_tab(spec: object) -> bool:
    """A shadow tab runs no AI: it connects to an allowed room on another host.
    Only its exact command counts, with nothing added (an `env` could load other code).
    Supports both the legacy `--room <8-hex>` form and the shared `--host <mac|winbox> --family <claude|codex|agy>` form."""
    if not isinstance(spec, dict) or set(spec) - {"extends", "label", "command"} or spec.get("extends") != "acp":
        return False
    cmd = spec.get("command")
    if not isinstance(cmd, list) or not all(isinstance(c, str) for c in cmd):
        return False
    prefix = [str(ROOT / ".venv/bin/python"), str(ROOT / "scripts/paseo/shadow-acp.py")]
    if len(cmd) == 4 and cmd[:3] == [*prefix, "--room"]:
        return re.fullmatch(r"[0-9a-f]{8}", cmd[3]) is not None
    if len(cmd) == 6 and cmd[:2] == prefix and cmd[2] == "--host" and cmd[4] == "--family":
        return cmd[3] in ("mac", "winbox") and cmd[5] in ("claude", "codex", "agy")
    return False


def config_problem() -> str | None:
    """Why this daemon's config.json could let a Project Head run without the wrappers."""
    try:
        cfg = json.loads((home() / "config.json").read_text(encoding="utf-8"))
        have = cfg.get("agents", {}).get("providers", {})
    except (OSError, ValueError, AttributeError):
        return f"cannot read {home() / 'config.json'}"
    wrong = [name for name, want in providers().items()
             if not all((have.get(name) or {}).get(k) == v for k, v in want.items())]
    wrong += [name for name, spec in have.items()
              if name not in providers() and (spec or {}).get("enabled") is not False and not _is_shadow_tab(spec)]
    if wrong:
        return (f"Paseo providers without the org wrapper: {', '.join(sorted(wrong))} "
                "(run python -m tools.paseo_ph configure, disable any provider of your own, restart the daemon)")
    return None


def agy_engine(project: str | None, default_model: str | None = None) -> tuple[str, str | None] | None:
    """(model, thinking) when the CEO named an AGY model for this project (`ph_brain_models`), else default_model/env.
    Paseo lists an AGY model and its effort apart: gemini-helium-medium is gemini-helium + medium."""
    from tools import ph_brain
    model = ph_brain.project_model(project) or default_model or (os.environ.get("ORG_PH_DEFAULT_AGY_MODEL") or "").strip() or None
    if not model:
        return None
    base, _, effort = model.rpartition("-")
    return (base, effort) if effort in EFFORTS else (model, None)


def preflight(agy: bool = False) -> str | None:
    """None when a Project Head can be started in Paseo now. Run before any claim. `agy`: the chat itself runs on
    AGY, so the shell of ORG_PH_AGY_BRAIN has no part in it; AGY has its own switch (org-other.sh)."""
    from lib import org_flags
    if not enabled():
        return f"Project Heads under Paseo are switched off (turn on: touch {home() / 'org-on'})"
    if agy and not (home() / "org-agy-ph-on").exists():
        return f"AGY is switched off for Project Heads under Paseo (turn on: touch {home() / 'org-agy-ph-on'})"
    if not agy and org_flags.on("ORG_PH_AGY_BRAIN"):
        return "ORG_PH_AGY_BRAIN is on: its shell Project Head runs under tmux only"
    why = config_problem()
    if why:
        return why
    r = _run("agent", "ls", "--json")
    if r is None or r.returncode != 0:
        return f"the Paseo daemon at {home()} does not answer"
    return None


def state_file(sid: str) -> Path:
    return ROOT / "state" / "handoff" / f"{PH}-{sid}.md"


def brief_note(sid: str) -> str:
    """Appended to the brief of a Paseo Project Head."""
    return (f"\n## State file (you run inside Paseo)\n\nThe AI behind this chat can be switched, and only "
            f"the last part of the chat goes with it. Keep {state_file(sid)} current: goal and definition of "
            "done, task ids with status, branch and PR, what is done and verified, what is not, the exact "
            "next step, open cards and unread letters, limits you were given, which AI wrote it and when. "
            "No secrets. After a switch or a restart, read it first and check it against git status and "
            "the task ledger before you act.\n")


EFFORTS = ("low", "medium", "high", "xhigh", "max")


def thinking(model: str | None, effort: str | None) -> str | None:
    """`effort` if Paseo takes it for `model`, else None (claude then uses the
    model's default). `paseo run` accepts an unknown id and the chat only fails
    afterwards, so it is checked here, before any claim."""
    if not effort:
        return None
    known = EFFORTS
    r = _run("provider", "models", "claude", "--thinking")
    listed = _json(r.stdout) if r is not None and r.returncode == 0 else None
    base = (model or "").removesuffix("[1m]")  # Paseo lists no [1m] id for newer models
    for m in listed if isinstance(listed, list) else []:
        if isinstance(m, dict) and m.get("id") in (model, base) and m.get("thinkingOptionIds"):
            known = m["thinkingOptionIds"]
            if m.get("id") == model:
                break
    if effort in known:
        return effort
    print(f"[paseo_ph] effort {effort!r} is not offered for {model}; starting with the model's default",
          file=sys.stderr)
    return None


def launch(sid: str, *, env: dict, model: str | None, title: str, prompt: str,
           effort: str | None = None, locks_dir: Path | None = None, role: str = PH, cwd: Path = ROOT,
           provider: str = "claude", mode: str = "auto", workspace: str | None = None,
           exclude_ids: set[str] | frozenset[str] = frozenset()) -> str:
    """Start the agent and record it in the claim file. Returns the agent id."""
    path = claim_path(sid, locks_dir, role)
    _write_claim(path, f"label:{sid}")
    args = ["run", "--no-wait", "--json", "--cwd", str(cwd), "--provider", provider,
            "--mode", mode, "--title", title,
            "--label", f"org.sid={sid}", "--label", f"org.role={role}"]
    if workspace:
        args += ["--workspace", workspace]
    if model:
        args += ["--model", model]
    if effort:
        args += ["--thinking", effort]
    for key, value in env.items():
        args += ["--env", f"{key}={value}"]
    r = _run(*args, "--", prompt, timeout=60)
    out = _json(r.stdout) if r is not None and r.returncode == 0 else None
    aid = str(out.get("agentId")) if isinstance(out, dict) else ""
    if not _ID_RE.fullmatch(aid):
        found = _find_by_label_with_retry(sid) if r is None else _find_by_label(sid)
        others = [x for x in found if x not in exclude_ids] if found is not None else None
        if others is not None and len(others) == 1:
            aid = others[0]
        elif others is not None and len(others) > 1:
            raise LaunchUnknown(f"multiple agents with org.sid={sid}: {', '.join(others)}")
        elif others == [] and r is not None:
            detail = (r.stderr or r.stdout or "").strip()
            suffix = f": {detail[:240]}" if detail else ""
            raise LaunchFailed(f"paseo run failed (exit {r.returncode}){suffix}")
        else:
            raise LaunchUnknown("paseo run did not confirm the start and the daemon cannot say whether "
                                "an agent exists")
    _write_claim(path, aid)
    from tools import paseo_names
    paseo_names.give(aid, title)
    try:
        from tools import room_hibernate
        room_hibernate.refresh_policy_map_quiet(locks_dir=locks_dir)
    except Exception:
        pass
    return aid


RESTARTED = ("Paseo was restarted (a reboot, a crash or an update), and your claude process ended with it. Your "
             "timers, waits and background jobs are gone; nobody will report their results. Read your state file, "
             "check what was running, and start again what is still needed. Then go on with your work, or stop here "
             "if there is none.")


def tell_restarted(gap_s: float = 20, wait_s: float = 900) -> int:
    """Wake every org session of this host after the daemon started. One at a time, with a gap: each one
    starts a claude, and all at once would need all their memory together. A loaded host needs about
    100 s from the start of the service to an answer (Contabo, 2026-12-23)."""
    end = time.monotonic() + wait_s
    while (r := _run("agent", "ls", "--json")) is None or r.returncode != 0:
        if time.monotonic() >= end:
            print("[paseo_ph] the daemon does not answer; nobody was told", file=sys.stderr)
            return 1
        time.sleep(3)
    told = 0
    closed = 0
    failed = 0
    for path in sorted(LOCKS_DIR.glob("*.paseo")):
        role, _, sid = path.stem.rpartition("-")
        if role == "coo":
            continue  # untagged text would run with the CEO's rights; its bridge sends the open messages again
        try:
            detail = wake_detail(sid, RESTARTED, role=role)
        except Exception as exc:  # noqa: BLE001 -- one broken room must not hide the others
            detail = {"woke": False, "error": f"{type(exc).__name__}: {exc}"}
        if detail is None:
            closed += 1
            print(f"[paseo_ph] {role}-{sid}: closed", flush=True)
        elif detail.get("woke"):
            told += 1
            print(f"[paseo_ph] {role}-{sid}: told", flush=True)
            time.sleep(gap_s)
        else:
            failed += 1
            reason = str(detail.get("error") or "").strip()
            suffix = f" ({reason})" if reason else ""
            print(f"[paseo_ph] {role}-{sid}: NOT told{suffix}", flush=True)
    print(f"[paseo_ph] summary: told={told} closed={closed} not_told={failed}", flush=True)
    return 1 if failed else 0


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv == ["restarted"]:
        return tell_restarted()
    if len(argv) == 3 and argv[0] == "close-shadow" and argv[1] == "--ph":
        res = close_shadow_ph(argv[2])
        print(json.dumps(res, ensure_ascii=False))
        return 0 if res.get("closed") is True else 1
    if argv and argv[0] == "open-shadow":
        import argparse
        ap = argparse.ArgumentParser(prog="paseo_ph open-shadow")
        ap.add_argument("--ph", required=True)
        ap.add_argument("--room", required=True)
        ap.add_argument("--project", required=True)
        ap.add_argument("--host", default=None)
        ap.add_argument("--lane", default=None)
        ap.add_argument("--owner-sid", default=None)
        ap.add_argument("--family", default="agy")
        args = ap.parse_args(argv[1:])
        host = args.host
        lane = args.lane
        owner_sid = args.owner_sid
        if not host:
            rem = LOCKS_DIR / f"{PH}-{args.ph}.remote"
            if rem.is_file():
                host = rem.read_text(encoding="utf-8").strip()
        if not lane or not owner_sid:
            sp = LOCKS_DIR / f"{PH}-{args.ph}.spawned_by"
            if sp.is_file():
                parts = sp.read_text(encoding="utf-8").strip().split(":", 2)
                if len(parts) == 3:
                    lane = lane or parts[1]
                    owner_sid = owner_sid or parts[2]
        if not host or not lane or not owner_sid:
            print(
                "open-shadow needs --host, --lane, --owner-sid (or existing .remote and .spawned_by records)",
                file=sys.stderr,
            )
            return 2
        res = open_shadow_tab(
            ph_sid=args.ph,
            room_id=args.room,
            host=host,
            lane=lane,
            owner_sid=owner_sid,
            project=args.project,
            family=args.family,
        )
        print(json.dumps(res, ensure_ascii=False))
        return 0
    if argv in (["configure"], ["configure", "--with-shadow"]):
        path = home() / "config.json"
        cfg = json.loads(path.read_text(encoding="utf-8"))
        cfg.setdefault("agents", {}).setdefault("providers", {}).update(providers())
        tmp = path.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(cfg, fh, indent=2)
            fh.write("\n")
        os.replace(tmp, path)
        if "--with-shadow" in argv:
            ensure_shadow_providers(reload=True)
            print(f"wrote providers + shadow connectors to {path} and reloaded daemon")
        else:
            print(f"wrote providers to {path}; restart the daemon to load them")
        return 0
    print(
        "usage: python -m tools.paseo_ph configure [--with-shadow] | restarted | "
        "open-shadow --ph <sid> --room <id> --project <name> [--host mac|winbox] [--lane <role>] [--owner-sid <sid>] [--family agy|codex|claude] | "
        "close-shadow --ph <sid>",
        file=sys.stderr,
    )
    return 2


if __name__ == "__main__":
    sys.exit(main())
