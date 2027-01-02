"""Decides each tool call of a Gemini (AGY) room by rule, so that the CEO never sees an Allow button.

CEO, 25 Dec 2026 (O-20261225-1640-a464): no permission prompt in a room, not even once; only something very
important comes to him, as a Run card. So a call has two outcomes: it runs, or it is refused with a sentence
that says what to do instead. Two callers: scripts/hook-agy-guard-bridge.py refuses before AGY asks (the agent
reads the reason and goes on), and scripts/paseo/acp-default-mode.py answers whatever AGY still asks.

What runs: reading inside HQ; writing in a worktree, in Work/ or in docs/plans; git on our own branches; opening
a PR; the org's own tools named below; anything at all inside scripts/paseo/box.sh, which has no network, no
secret and no write access outside those folders. This is a guard against mistakes, not against an attacker:
tests of a worktree run outside the box, as they did before.
Whatever cannot be read for certain is refused.

The COS works for the family too, so its chats, their pictures and its memory are closed to every Gemini room. Its own
room may answer the CEO, read the partner numbers and write drafts; nothing it does reaches another person. A customer
or a transfer goes on a Run card.
"""
from __future__ import annotations

import glob
import json
import ntpath
import os
import posixpath
import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
# A worktree has its own copy of this file; the live checkout is what the rules are about.
ROOT = Path(str(REPO).replace("\\", "/").split("/worktrees/")[0])
HQ = ROOT.parents[1]
WIN_HQ = r"C:\Users\passg\mooniex"
BRAIN = Path.home() / ".gemini" / "antigravity-cli" / "brain"
APP_BRAIN = Path.home() / ".gemini" / "antigravity" / "brain"      # the AGY app's own rooms, on the Mac: read only
READS = (HQ, Path("/tmp"), BRAIN, APP_BRAIN, BRAIN.parent / "builtin", Path("/usr/share"), Path.home() / ".fonts")
WRITES = (ROOT / "worktrees", ROOT / "docs" / "plans", ROOT / "state" / "ph-briefs", HQ / "Work", BRAIN)
KEEP = (HQ / "Work" / "LunarAgent",)       # inside WRITES, but not a room's
SOMPONG = HQ / "Projects" / "MoonieX" / "SomPong"
# What people sent to SomPong, and what it remembers of them. work/media/<folder>/ is the COS's own work.
FAMILY = (SOMPONG / "state", SOMPONG / "work" / "memory", SOMPONG / "work" / "media")
# Events, files and private chats that are the CEO's own, by the inbox's record (scripts/paseo/coo-agy.py writes it).
CEO_IDS = Path.home() / ".cache" / "org-coo-ceo-ids"
BRANCH = re.compile(r"(ctodesk|ctotools|cmo|ph|agent|kit/contabo)/[A-Za-z0-9_][A-Za-z0-9_.-]*")
SECRET = re.compile(
    r"(^|/)(\.env(?!\.(example|sample|template)$)[^/]*|[^/]*\.env|[^/]*\.(key|pem|p12)|\.ssh|\.aws|\.git-credentials"
    r"|\.netrc|infisical|rclone\.conf|hosts\.yml|credentials[^/]*\.json|\.credentials\.json|auth\.json"
    r"|[^/]*oauth-token|org-coo\.json|environ|\.codex|\.claude/projects)(/|$)", re.IGNORECASE)

WIN_DENIED_PROGS = frozenset({"powershell", "pwsh", "cmd", "taskkill", "shutdown", "schtasks", "reg"})
_WIN_UNC_RE = re.compile(r"^([\\/]{2}|\\\?\?\\|//\?\?/)")
_WIN_DRIVE_PREFIX_RE = re.compile(r"^([A-Za-z]):(/|$)")
_WIN_BARE_DRIVE_RE = re.compile(r"^([A-Za-z]):(?![/\\]|$)")
_WIN_GITBASH_DRIVE_RE = re.compile(r"^/([A-Za-z])(/|$)")
_WIN_SHORT_NAME_RE = re.compile(r"[^/\\]+~[0-9]+", re.IGNORECASE)
_WIN_MT5_RE = re.compile(r"^c:/program files(?:\s*\(x86\))?/metatrader 5(?:/|$)", re.IGNORECASE)
_WIN_PROTECTED_RE = re.compile(r"(^|/)(mt5-bt|[^/]*ea-live[^/]*)(/|$)", re.IGNORECASE)

# Scoped exception strictly for project_head-7d219706 on winbox (CEO card Q-20261227-0209-58ba).
EA_WINBOX_SESSION = "7d219706"
EA_WINBOX_HOST = "winbox"
EA_WINBOX_ROOT = r"C:\Users\passg\ea-v846"
EA_WINBOX_WRAPPER = "scripts/windows/ea-backtest.ps1"
EA_PUBLIC_REPO_DENIED_EXTS = (".mq5", ".mqh", ".ex5", ".set")
# Scoped grant Q-20261230-0925-e2fa strictly for project_head-7d219706 on winbox.
EA_MT5_LIVE_ROOT = "c:/users/passg/mt5-xm-micro"
EA_MT5_LIVE_READONLY_FILES = frozenset({
    "c:/users/passg/mt5-xm-micro/mql5/files/xm_micro_status.json",
    "c:/users/passg/mt5-xm-micro/mql5/files/xm_micro_orders.jsonl",
})
EA_MT5_LIVE_HASH_EXACT = frozenset({
    "c:/users/passg/mt5-xm-micro/mql5/experts/moonx_xm_micro_live.ex5",
})
_EA_MT5_LIVE_PRESET_DIR = "c:/users/passg/mt5-xm-micro/mql5/presets"
_EA_MT5_LIVE_PRESET_RE = re.compile(r"^xm_micro_[a-z0-9_.-]+\.set$", re.IGNORECASE)
_EA_HASH_PATH_TOKEN = r"[^\s;&|`$<>\"'\r\n*?]+"
_EA_HASH_CMD_RE = re.compile(
    rf"(?:sha256sum\s+(?P<s_path>{_EA_HASH_PATH_TOKEN})"
    rf"|certutil\s+-hashfile\s+(?P<c_path>{_EA_HASH_PATH_TOKEN})\s+SHA256)\Z",
    re.IGNORECASE,
)
_EA_MERGE_SHA_RE = re.compile(r"^[0-9a-fA-F]{40}$")
_EA_MERGE_REPO = "PASAKON/MoonieX-ExpertAdvisor"
_EA_SAFE_NAME_RE = r"[A-Za-z0-9][A-Za-z0-9_.-]*"
_EA_CMD_RE = re.compile(
    rf"powershell -NoProfile -ExecutionPolicy Bypass -File "
    rf"(?P<abs>C:/Users/passg/mooniex/org/)?scripts/windows/ea-backtest\.ps1 "
    rf"(?:compile (?P<mq5>{_EA_SAFE_NAME_RE}\.mq5)|backtest (?P<ini>{_EA_SAFE_NAME_RE}\.ini))\Z"
)
_INI_FORBIDDEN_KEY_RE = re.compile(
    r"^\s*(?:login|password|server|certpassword|proxylogin|proxypassword)\s*=",
    re.IGNORECASE | re.MULTILINE,
)
_INI_ALLOW_DLL_RE = re.compile(r"^\s*allowdllimport\s*=\s*(?!0\s*$).+", re.IGNORECASE | re.MULTILINE)
_INI_ALLOW_LIVE_RE = re.compile(r"^\s*allowlivetrading\s*=\s*(?!0\s*$).+", re.IGNORECASE | re.MULTILINE)
_INI_EXPERT_LINE_RE = re.compile(r"^\s*expert\s*=\s*(.+?)\s*$", re.IGNORECASE | re.MULTILINE)
_INI_EXPERT_SAFE_RE = re.compile(r"^V846\\[A-Za-z0-9][A-Za-z0-9_.-]*(?:\.ex5)?$", re.IGNORECASE)
_MQL_DLL_IMPORT_RE = re.compile(r"#\s*import\s+[\"'][^\"']*\.dll", re.IGNORECASE)
_INI_MT5_RE = re.compile(r"program files(?:\s*\(x86\))?/metatrader 5", re.IGNORECASE)
_EA_SECRET_NAME_RE = re.compile(r"\.env($|\.)|\.(key|pem|p12)\b", re.IGNORECASE)

# CFO read-only spend_ledger status (exact form only).
_SPEND_LEDGER_UNITS = frozenset({"usd", "flow_credits", "colab_cu", "elevenlabs_chars", "flow_images"})
_SPEND_LEDGER_CAP_RE = re.compile(r"\d+(?:\.\d+)?")
_BROKER_REVENUE_MONTH_RE = re.compile(r"\d{4}-\d{2}")
_BROKER_REVENUE_BROKERS = frozenset({"xm", "exness", "all"})


def _valid_cfo_broker_revenue_args(rest: list[str]) -> bool:
    """Allow strictly `--month YYYY-MM [--broker xm|exness|all] [--api-only]` (no `--config`/paths)."""
    month_val: str | None = None
    saw_broker = False
    i = 0
    while i < len(rest):
        tok = rest[i]
        if tok == "--month":
            if month_val is not None or i + 1 >= len(rest):
                return False
            cand = rest[i + 1]
            if not _BROKER_REVENUE_MONTH_RE.fullmatch(cand):
                return False
            month_val = cand
            i += 2
        elif tok == "--broker":
            if saw_broker or i + 1 >= len(rest) or rest[i + 1] not in _BROKER_REVENUE_BROKERS:
                return False
            saw_broker = True
            i += 2
        elif tok == "--api-only":
            i += 1
        else:
            return False
    return month_val is not None

BOX = "bash scripts/paseo/box.sh <<'BOX'\n<your commands>\nBOX"
CARD = ("If it is really important and no allowed way exists, raise a Run card: bash scripts/hub/org-python.sh "
        "tools/ask_run.py create --help. Otherwise go on without it.")
HINT = (f" Nobody is asked and the CEO sees no button. Any script, test or build runs in the box, without "
        f"network:\n{BOX}\nDrive is read with: bash scripts/hub/org-python.sh tools/drive_look.py ls|find|get\n{CARD}")
WIN_HINT = (
    " Nobody is asked and the CEO sees no button. On Windows the shell is PowerShell 5.1 (not bash): "
    "use ; (not && or ||), use C:/... paths (not /c/...), and write long commit messages to a file "
    "in your worktree then commit with git commit -F <file>. Example: "
    "git -C C:/Users/passg/mooniex/org/worktrees/<name> status ; "
    "there is no box.sh on Windows, so push your branch and let CI run the tests.\n"
    f"{CARD}"
)
_WIN_CURLY_QUOTES_RE = re.compile(r"[\u2018-\u201b\u201c-\u201e]")
_WIN_GITBASH_IN_CMD_RE = re.compile(r"(?:^|[\s'\"=])/[a-zA-Z]/|^\s*cd\s+/[a-zA-Z](?:\s|$)")

_BOX = re.compile(r"bash (?:%s/)?scripts/paseo/box\.sh <<'BOX'\n(.*)\nBOX" % re.escape(str(ROOT)), re.DOTALL)
_QUIET = re.compile(r"(2>&1|(?:2|&|1)?>\s?/dev/null)(?=[\s;|&)]|$)")
_CAT = re.compile(r"\$\(cat ([A-Za-z0-9_./-]+)\)")
_NEXT = re.compile(r"&&|\|\||;(?!;)|\|(?!&)|\n")
_VAR = re.compile(r"\$(?:([A-Za-z_][A-Za-z0-9_]*)|\{([A-Za-z_][A-Za-z0-9_]*)\})")
_HEREDOC = re.compile(r"<<\s?(?:'([A-Za-z_][A-Za-z0-9_]*)'|\"([A-Za-z_][A-Za-z0-9_]*)\")(?=[\s;|&>]|$)")
# Names the shell or a program reads itself: setting one changes what a later command does.
_SHELL_VARS = re.compile(r"(PATH|IFS|HOME|ENV|SHELL|SHELLOPTS|CDPATH|GLOBIGNORE|EDITOR|VISUAL|PAGER|TMPDIR|(BASH|LD|GIT|GH|"
                         r"PYTHON|NODE|NPM|ORG|CXO|CTO|PASEO|INFISICAL|LC|TAR|GREP|LESS|XDG|SSH|FF)_?\w*)")


class No(Exception):
    """Refused; the text says why."""


def _is_nt() -> bool:
    return os.name == "nt"


def _hint(role: str = "") -> str:
    if _is_nt():
        return WIN_HINT
    return re.sub(r"(?<= )(scripts|tools)/", rf"{ROOT}/\1/", HINT) if role == "coo" else HINT


def _win_check_raw(path: str) -> None:
    if not path or "\0" in path:
        raise No("path could not be read on Windows")
    if _WIN_UNC_RE.match(path):
        raise No(f"{path} is a UNC or device path and is refused on Windows")
    if _WIN_BARE_DRIVE_RE.match(path):
        raise No(f"{path} is a drive-relative path and is refused on Windows")
    slash = path.replace("\\", "/")
    if m := _WIN_DRIVE_PREFIX_RE.match(slash):
        rest = slash[m.end():]
    elif m := _WIN_GITBASH_DRIVE_RE.match(slash):
        rest = slash[m.end():]
    else:
        rest = slash
    if ":" in rest:
        raise No(f"{path} uses an alternate data stream (:) and is refused on Windows")
    for part in slash.split("/"):
        if not part or part in (".", ".."):
            continue
        if _WIN_SHORT_NAME_RE.search(part):
            raise No(f"{path} uses an 8.3 short name and is refused on Windows")
        if part.endswith((".", " ")):
            raise No(f"{path} ends with a dot or space and is refused on Windows")


def _win_check_forbidden(norm: str, raw: str) -> None:
    if _WIN_MT5_RE.match(norm) or _WIN_PROTECTED_RE.search(norm):
        raise No(f"{raw} is a protected MT5/EA path on Windows")
    if SECRET.search(norm):
        raise No(f"{raw} can hold a secret")


def _win_to_posix_abs(path: str) -> str:
    """Convert a single absolute Windows/Git-Bash path to lowercase `c:/...` form (no cwd join)."""
    _win_check_raw(path)
    slash = path.replace("\\", "/")
    if m := _WIN_GITBASH_DRIVE_RE.match(slash):
        slash = f"{m[1].lower()}:/{slash[m.end():]}"
    elif m := _WIN_DRIVE_PREFIX_RE.match(slash):
        slash = f"{m[1].lower()}:/{slash[m.end():]}"
    else:
        raise No(f"{path} is not an absolute Windows path")
    # ntpath normalizes repeated slashes and .. segments without touching host POSIX semantics.
    drive, tail = slash[:2], slash[2:]
    tail_norm = posixpath.normpath("/" + tail.lstrip("/"))
    norm = (drive + tail_norm).lower()
    if len(norm) > 3:
        norm = norm.rstrip("/")
    return norm


def _win_norm(path: str, cwd: str = "") -> str:
    _win_check_raw(path)
    if path == "~" or path.startswith(("~/", "~\\")):
        home = str(Path.home())
        _win_check_raw(home)
        raw = ntpath.join(home, path[2:]) if len(path) > 2 else home
    else:
        raw = path
    slash = raw.replace("\\", "/")
    if _WIN_GITBASH_DRIVE_RE.match(slash) or _WIN_DRIVE_PREFIX_RE.match(slash):
        joined = slash
    else:
        base = cwd or WIN_HQ
        _win_check_raw(base)
        base_norm = _win_to_posix_abs(base)
        if slash.startswith("/"):
            joined = base_norm[:2] + slash
        else:
            joined = base_norm.rstrip("/") + "/" + slash
    norm = _win_to_posix_abs(joined)
    _win_check_forbidden(norm, path)
    if os.path is ntpath:
        real_raw = os.path.realpath(norm.replace("/", "\\"))
        real_norm = _win_to_posix_abs(real_raw)
        _win_check_forbidden(real_norm, path)
        return real_norm
    return norm


def _win_in(norm: str, roots: tuple[str, ...]) -> bool:
    for r in roots:
        rn = r.rstrip("/")
        if norm == rn or norm.startswith(rn + "/"):
            return True
    return False


def _win_parent(norm: str) -> str:
    parent = posixpath.dirname(norm.rstrip("/"))
    if re.fullmatch(r"[a-z]:", parent):
        return parent + "/"
    return parent


def _win_hq() -> str:
    return _win_to_posix_abs(WIN_HQ)


def _win_root() -> str:
    hq_n = _win_hq()
    try:
        r_n = _win_to_posix_abs(str(ROOT))
        if _win_in(r_n, (hq_n,)):
            return r_n
    except No:
        pass
    return hq_n + "/org"


def _win_ea_root() -> str:
    return _win_to_posix_abs(EA_WINBOX_ROOT)


def session_id_from_env(environ) -> str:
    """Session id from env; fails closed if CXO_SESSION_ID and ORG_PASEO_PH disagree."""
    sid = (environ.get("CXO_SESSION_ID") or "").strip()
    ph_sid = (environ.get("ORG_PASEO_PH") or "").strip()
    if sid and ph_sid and sid.lower() != ph_sid.lower():
        return ""
    return sid or ph_sid


def _is_ea_winbox_ph(role: str = "", session_id: str = "", host: str = "") -> bool:
    """True only for project_head-7d219706 running on winbox (Windows)."""
    if not _is_nt():
        return False
    if (role or "").strip().lower() != "project_head":
        return False
    if (session_id or "").strip().lower() != EA_WINBOX_SESSION:
        return False
    h = (host or "").strip().lower()
    if h and h != EA_WINBOX_HOST:
        return False
    return True


def _ea_backtest_command_ok(text: str, cwd: str) -> bool:
    """Exact command form only for scripts/windows/ea-backtest.ps1 (Q-20261227-0209-58ba)."""
    if "\0" in text or "\r" in text or "\n" in text:
        return False
    m = _EA_CMD_RE.match(text)
    if not m:
        return False
    name = m.group("mq5") or m.group("ini") or ""
    if ".." in name or "/" in name or "\\" in name:
        return False
    if _WIN_SHORT_NAME_RE.search(name) or _WIN_PROTECTED_RE.search(name) or SECRET.search(name) or _EA_SECRET_NAME_RE.search(name):
        return False
    if not m.group("abs"):
        try:
            if _win_norm(cwd) != _win_root():
                return False
        except No:
            return False
    else:
        try:
            if _win_norm("C:/Users/passg/mooniex/org/" + EA_WINBOX_WRAPPER, cwd) != _win_root() + "/" + EA_WINBOX_WRAPPER:
                return False
        except No:
            return False
    return True


def _ea_winbox_hash_path_ok(raw_path: str, cwd: str) -> bool:
    """Q-20261230-0925-e2fa read-only hash allowlist for project_head-7d219706 on winbox."""
    try:
        norm = _win_norm(raw_path, cwd)
    except No:
        return False
    ea_root = _win_ea_root()
    if _win_in(norm, (ea_root,)) and norm != ea_root:
        base = posixpath.basename(norm).lower()
        if base.startswith("start-") and base.endswith(".ini"):
            return False
        return True
    if norm in EA_MT5_LIVE_HASH_EXACT:
        return True
    if _win_parent(norm) == _EA_MT5_LIVE_PRESET_DIR:
        base = posixpath.basename(norm).lower()
        if ".." not in base and _EA_MT5_LIVE_PRESET_RE.fullmatch(base):
            return True
    return False


def _ea_winbox_hash_command_ok(text: str, cwd: str) -> bool:
    """Exact read-only sha256sum / certutil -hashfile ... SHA256 check (Q-20261230-0925-e2fa)."""
    if "\0" in text or "\r" in text or "\n" in text:
        return False
    m = _EA_HASH_CMD_RE.match(text)
    if not m:
        return False
    raw_path = m.group("s_path") or m.group("c_path") or ""
    return _ea_winbox_hash_path_ok(raw_path, cwd)


def _extract_write_texts(args: dict) -> list[str]:
    out: list[str] = []
    for key in ("Content", "Target", "Replacement", "CodeContent", "ReplacementContent"):
        val = args.get(key)
        if isinstance(val, str):
            out.append(val)
    for list_key in ("Edits", "ReplacementChunks"):
        items = args.get(list_key)
        if isinstance(items, list):
            for item in items:
                if isinstance(item, dict):
                    for k in ("Target", "Replacement", "TargetContent", "ReplacementContent"):
                        v = item.get(k)
                        if isinstance(v, str):
                            out.append(v)
    return out


def _check_ea_write_content(path: str, args: dict, cwd: str) -> None:
    norm = _win_norm(path, cwd)
    texts = _extract_write_texts(args)
    if norm.endswith(".ini"):
        for t in texts:
            if _INI_FORBIDDEN_KEY_RE.search(t):
                raise No("real account/login/password/server settings are refused in .ini files")
            if _INI_ALLOW_DLL_RE.search(t):
                raise No("AllowDllImport must be 0 in .ini files")
            if _INI_ALLOW_LIVE_RE.search(t):
                raise No("AllowLiveTrading must be 0 in .ini files")
            for m in _INI_EXPERT_LINE_RE.finditer(t):
                val = m.group(1).strip()
                if ".." in val or "/" in val or ":" in val or "~" in val or not _INI_EXPERT_SAFE_RE.match(val):
                    raise No(f"Expert path must be directly under V846\\ ({val})")
            if _INI_MT5_RE.search(t.replace("\\", "/")):
                raise No("Program Files MetaTrader 5 is refused in .ini files")
            if re.search(r"(?i)ea-live", t):
                raise No("ea-live is refused in .ini files")
            if re.search(r"(?i)(\.env($|\.)|\.(key|pem|p12)\b)", t):
                raise No("secret file references are refused in .ini files")
    if norm.endswith((".mq5", ".mqh")):
        for t in texts:
            if _MQL_DLL_IMPORT_RE.search(t):
                raise No("EA source #import of a .dll is refused")
    if _win_in(norm, (_win_root(),)):
        for t in texts:
            if _INI_FORBIDDEN_KEY_RE.search(t):
                raise No("account/login/password/server secrets are refused in the public org repo")


def _win_check_ps51(text: str) -> None:
    """Fail-closed PowerShell 5.1 pre-check before split() on Windows."""
    if "\0" in text:
        raise No("a zero byte")
    if "\r" in text:
        raise No("raw CR is refused in PowerShell 5.1")
    if _WIN_CURLY_QUOTES_RE.search(text):
        raise No("curly/smart quotes are refused in PowerShell 5.1; use plain ASCII ' or \"")
    if '\\"' in text:
        raise No('escaped double quote (\\") is refused in PowerShell 5.1; write long messages to a file and use -F')
    if "`" in text:
        raise No("backtick (`) is refused in PowerShell 5.1")
    if "--%" in text:
        raise No("stop-parsing token (--%) is refused in PowerShell 5.1")
    if "''" in text or '""' in text:
        raise No("doubled quotes ('' or \"\") are refused in PowerShell 5.1")
    if "&&" in text or "||" in text:
        raise No("&& and || are not supported in PowerShell 5.1; use ; instead")
    if "2>/dev/null" in text or "/dev/null" in text:
        raise No("2>/dev/null is refused in PowerShell 5.1")
    if "<<" in text:
        raise No("heredoc (<<) is refused in PowerShell 5.1; write a file in your worktree instead")
    if _WIN_GITBASH_IN_CMD_RE.search(text):
        raise No("Git-Bash path /c/... is refused in PowerShell 5.1 run_command; use C:/... instead")
    quote: str | None = None
    for ch in text:
        if quote is None:
            if ch in ("'", '"'):
                quote = ch
            elif ch == "$":
                raise No("$ is refused outside single quotes in PowerShell 5.1")
            elif ch == ",":
                raise No("unquoted comma is refused in PowerShell 5.1")
        elif quote == "'":
            if ch == "'":
                quote = None
        else:
            if ch == "$":
                raise No("$ is refused outside single quotes in PowerShell 5.1")
            elif ch == '"':
                quote = None
    if quote is not None:
        raise No("an open quote")


def _win_reads() -> tuple[str, ...]:
    out = [_win_hq()]
    for p in (BRAIN, APP_BRAIN, BRAIN.parent / "builtin"):
        try:
            out.append(_win_to_posix_abs(str(p)))
        except No:
            continue
    return tuple(out)


def _win_writes() -> tuple[str, ...]:
    r = _win_root()
    return (r + "/worktrees", r + "/docs/plans", r + "/state/ph-briefs")


# ---------------------------------------------------------------- reading a command line

def split(text: str) -> list[tuple[str, list[str], list[str]]]:
    """The simple commands of a line as (sign in front, words, files it writes with > or >>).

    Raises No for shell syntax that is not plain. NAME=value on its own is remembered and $NAME becomes that value.
    "$(cat FILE)" stays in its word as \\0FILE\\0, so that the caller can check the file.
    """
    out: list[tuple[str, list[str], list[str]]] = []
    known: dict[str, str] = {}
    words: list[str] = []
    files: list[str] = []
    word: list[str] | None = None
    sign, i, n = "", 0, len(text)
    bare = named = False    # every sign of the word so far is unquoted; it starts with an unquoted NAME=
    into = False            # the next word is the file of a > or >>
    ends: list[str] = []    # heredocs that start after this line
    if "\0" in text:
        raise No("a zero byte")

    def value(at: int, quoted: bool) -> int:
        if m := _CAT.match(text, at):
            if not quoted:
                raise No('$(cat file) needs double quotes around it')
            word.append(f"\0{m[1]}\0")
            return m.end()
        m = _VAR.match(text, at)
        if not m or (m[1] or m[2]) not in known:
            raise No("a command with $ or ` cannot be read for certain; write the value itself")
        got = known[m[1] or m[2]]
        if not quoted and not re.fullmatch(r"[A-Za-z0-9_./:=@%+,-]+", got):
            raise No(f"put double quotes around ${m[1] or m[2]}")
        word.append(got)
        return m.end()

    def end_word() -> None:
        nonlocal word, into
        if word is not None:
            (files if into else words).append("".join(word))
            into = False
        word = None

    def end_command(by: str) -> None:
        nonlocal words, files, sign, named
        end_word()
        if into:
            raise No("> with no file behind it")
        if not words and not files:
            if by not in ("\n", ""):
                raise No(f"{by} with nothing in front of it")
            return
        if len(words) == 1 and named and not files and (m := re.fullmatch(r"([A-Za-z_][A-Za-z0-9_]*)=(.*)", words[0], re.DOTALL)):
            if _is_nt():
                raise No(f"{m[1]}=... is not supported in PowerShell 5.1")
            # Remembered only where the shell always sets it: not behind a test, not in a pipe.
            if _SHELL_VARS.fullmatch(m[1]) or m[1] in os.environ or "\0" in m[2]:
                raise No(f"{m[1]}= cannot be set here")
            if by in ("|", "||") or sign in ("|", "||") or sign == "&&" and out:
                raise No(f"{m[1]}=... goes on a line of its own")
            known[m[1]] = m[2]
            words, named = [], False
            return      # `sign` stays: A=1 && B=2 is still the start of the line
        out.append((sign, words, files))
        words, files, sign, named = [], [], by, False

    while i < n:
        c = text[i]
        bare = c not in "'\"\\$`" and (bare or word is None)
        if c == "'":
            j = text.find("'", i + 1)
            if j < 0:
                raise No("an open quote")
            word = (word or []) + [text[i + 1:j]]
            i = j + 1
        elif c == '"':
            word = word or []
            i += 1
            while i < n and text[i] != '"':
                if text[i] == "\\" and i + 1 < n and text[i + 1] in '"\\$`\n':
                    word.append("" if text[i + 1] == "\n" else text[i + 1])
                    i += 2
                elif text[i] in "$`":
                    i = value(i, True)
                else:
                    word.append(text[i])
                    i += 1
            if i >= n:
                raise No("an open quote")
            i += 1
        elif c == "\\":
            if _is_nt():
                word = (word or []) + ["\\"]
                i += 1
            else:
                if i + 1 >= n:
                    raise No("a line that ends with \\")
                if text[i + 1] != "\n":
                    word = (word or []) + [text[i + 1]]
                i += 2
        elif c in "$`":
            word = word or []
            i = value(i, False)
        elif c in " \t":
            end_word()
            i += 1
        elif c == "#" and word is None:
            while i < n and text[i] != "\n":
                i += 1
        elif word is None and (m := _QUIET.match(text, i)):
            i = m.end()
        elif word is None and (m := _HEREDOC.match(text, i)):
            ends.append(m[1] or m[2])
            i = m.end()
        elif c == ">" and word is None and not into and (m := re.compile(r">>?(?![>&|(])").match(text, i)):
            into = True
            i = m.end()
        elif m := _NEXT.match(text, i):
            end_command(m[0])
            i = m.end()
            if m[0] == "\n":
                for tag in ends:        # quoted tag: the text below it is only text
                    k = re.compile(rf"(?:.*\n)*?{re.escape(tag)}(?:\n|\Z)").match(text, i)
                    if not k:
                        raise No(f"no line {tag} that ends the text")
                    i = k.end()
                ends = []
        elif c in "&<>(){};|\r":
            raise No(f"the shell sign {c!r} is not plain")
        else:
            named = named or c == "=" and bare and bool(word) and not words
            word = (word or []) + [c]
            i += 1
    if ends:
        raise No("the text behind << is missing")
    end_command("")
    return out


# ---------------------------------------------------------------- paths

def _real(path: str, cwd: str) -> Path:
    return Path(os.path.realpath(os.path.join(cwd, os.path.expanduser(path))))


def _in(path: Path, roots) -> bool:
    return any(path == r or r in path.parents for r in (Path(os.path.realpath(r)) for r in roots))


def ceo_ids() -> set[str]:
    try:
        return set(CEO_IDS.read_text(encoding="utf-8").split())
    except OSError:
        return set()


def _cos_unified_on(environ=os.environ) -> bool:
    return environ.get("SOMPONG_COO_SESSION") == "1" and environ.get("ORG_COS_UNIFIED_GATE") == "1"


def _cos_family_gate():
    import sys as _sys
    paseo_dir = str(ROOT / "scripts" / "paseo")
    if paseo_dir not in _sys.path:
        _sys.path.insert(0, paseo_dir)
    import cos_family_gate as _cfg
    return _cfg


def not_family(real: Path, role: str = "") -> None:
    if _in(real, (HQ / "Projects" / "MoonieX" / "ComfyRunpod" / "studio" / "data",)):
        raise No("the studio's pictures are not for a room to look at")
    state, memory, media = (Path(os.path.realpath(f)) for f in FAMILY)
    if role == "coo" and _cos_unified_on():
        if _in(real, (state,)):
            raise No("SomPong/state is internal to sompong-inbox; use sompong/history")
        return
    if _in(real, (state, memory)) or real == media:
        raise No("the chats and the memory of SomPong are for Claude only")
    if media in real.parents:
        folder = real.relative_to(media).parts[0]
        if real.parent == media and not real.is_dir():
            if real.stem not in ceo_ids():
                raise No("this file did not come from the CEO")
        elif folder == "mail" and not CEO_IDS.exists():
            raise No("the CEO's mail is for the COS only")


def not_above_family(path: str, cwd: str, role: str = "") -> None:
    """For a program that goes through a whole folder."""
    if _is_nt():
        norm = _win_norm(path, cwd)
        sp_n = _win_root().rsplit("/", 2)[0] + "/projects/mooniex/sompong"
        if any(norm == f or norm.startswith(f + "/") or f.startswith(norm + "/") for f in (sp_n + "/state", sp_n + "/work/memory", sp_n + "/work/media")):
            raise No("the chats of SomPong are below this folder; name a narrower one")
        return
    real = _real(path, cwd)
    guarded = (FAMILY[0],) if (role == "coo" and _cos_unified_on()) else FAMILY
    if any(real == f or real in f.parents for f in (Path(os.path.realpath(x)) for x in guarded)):
        raise No("the chats of SomPong are below this folder; name a narrower one")


def readable(path: str, cwd: str, role: str = "", *, session_id: str = "", host: str = "",
             exact_ea_live_read: bool = False) -> None:
    if _is_nt():
        norm = _win_norm(path, cwd)
        if _win_in(norm, _win_reads()):
            return
        if _is_ea_winbox_ph(role, session_id, host):
            if _win_in(norm, (_win_ea_root(),)):
                return
            if exact_ea_live_read and norm in EA_MT5_LIVE_READONLY_FILES:
                return
        raise No(f"{path} is outside the folders you may read")
    real = _real(path, cwd)
    if SECRET.search(path) or SECRET.search(str(real)):
        raise No(f"{path} can hold a secret")
    if not _in(real, READS):
        raise No(f"{path} is outside the folders you may read")
    not_family(real, role)


COO_FILES = {"", ".md", ".txt", ".json", ".csv", ".html", ".jpg", ".jpeg", ".png", ".webp", ".gif", ".pdf"}


def writable(path: str, cwd: str, role: str = "", *, session_id: str = "", host: str = "") -> None:
    if _is_nt():
        norm = _win_norm(path, cwd)
        if re.search(r"[*?\[\0]", path):
            raise No("a file that is written needs its full name")
        if _is_ea_winbox_ph(role, session_id, host):
            if _win_in(norm, (EA_MT5_LIVE_ROOT,)):
                raise No(f"{path} is read-only live MT5 path and may never be written")
            ea_root = _win_ea_root()
            if _win_in(norm, (ea_root,)) and norm != ea_root:
                return
            if _win_in(norm, (_win_root(),)) and norm.endswith(EA_PUBLIC_REPO_DENIED_EXTS):
                raise No(f"{path} is an EA source/binary file and may not be written in the public org repo")
        r_root = _win_root()
        handoff = r_root + "/state/handoff"
        own = role and _win_parent(norm) == handoff and posixpath.basename(norm).startswith(f"{role.lower()}-")
        if own and norm.endswith(".md"):
            return
        if role == PM_ROLE:
            raise No("project_manager may only write its own state/handoff/project_manager-*.md note; use tools/pm_pipe.py")
        if role == CAWO_ROLE:
            raise No("CAWO may only write its own state/handoff/cawo-*.md note on Windows (Q-20261231-1216-4c21)")
        if not _win_in(norm, _win_writes()) or norm == r_root + "/worktrees":
            raise No(f"{path} is not a folder you write in; use worktrees, docs/plans or state/ph-briefs under {WIN_HQ}")
        if "/.git/" in norm or norm.endswith("/.git"):
            raise No("git's own files are changed with git only")
        return
    real = _real(path, cwd)
    if SECRET.search(path) or SECRET.search(str(real)):
        raise No(f"{path} can hold a secret")
    if re.search(r"[*?\[\0]", path):
        raise No("a file that is written needs its full name")
    own = role and real.parent == Path(os.path.realpath(ROOT / "state" / "handoff")) and real.name.startswith(f"{role}-")
    if own and real.suffix == ".md":
        return
    if role == PM_ROLE:
        raise No("project_manager may only write its own state/handoff/project_manager-*.md note; use tools/pm_pipe.py")
    if role == CAWO_ROLE:
        report = (real.parent == Path(os.path.realpath(ROOT / "docs" / "plans"))
                  and real.name.startswith("cawo-") and real.suffix in (".md", ".json"))
        if not report and not _in(real, (BRAIN,)):
            raise No("CAWO writes only docs/plans/cawo-*.md|json and its state/handoff/cawo-*.md note")
        return
    if role == "coo" and _in(real, (SOMPONG / "docs", SOMPONG / "work")):
        not_family(real, role)
        if _cos_unified_on() and _in(real, (SOMPONG / "work" / "media" / "mail",)):
            raise No("SomPong/work/media/mail is managed by the mail channel server only")
        if real.suffix.lower() not in COO_FILES:
            raise No(f"{path} is a program; write and run it in the box")
        return
    if _in(real, KEEP):
        raise No(f"{path} belongs to a running service")
    if not _in(real, WRITES) or str(real) in (os.path.realpath(ROOT / "worktrees"), os.path.realpath(HQ / "Work")):
        raise No(f"{path} is not a folder you write in; use your worktree, Work/ or docs/plans")
    if ".git" in real.parts:
        raise No("git's own files are changed with git only")


def words_readable(words: list[str], cwd: str, files_only: bool = False, role: str = "",
                   *, session_id: str = "", host: str = "") -> None:
    """Checks each word that names a path. `files_only`: free text, only a "$(cat FILE)" in it is a path."""
    for w in words:
        for path in w.split("\0")[1::2]:
            readable(path, cwd, role, session_id=session_id, host=host)
        if files_only or "\0" in w:
            continue
        value = w.split("=", 1)[1] if w.startswith("-") and "=" in w else w
        check_val = value.replace("\\", "/") if _is_nt() else value
        if SECRET.search(check_val) or (_is_nt() and SECRET.search(check_val.rstrip(". "))):
            raise No(f"{value} can hold a secret")
        if _is_nt():
            if (_WIN_UNC_RE.match(value) or _WIN_SHORT_NAME_RE.search(value) or _WIN_BARE_DRIVE_RE.match(value)
                    or any(p.endswith((".", " ")) for p in check_val.split("/") if p and p not in (".", ".."))):
                _win_check_raw(value)
            # Check alternate data streams (any ':' outside a single drive letter).
            if ":" in (_WIN_DRIVE_PREFIX_RE.sub("", check_val, count=1)):
                _win_check_raw(value)
        start = re.split(r"[*?\[]", value)[0]       # a glob is judged by the folder it starts in
        win_path_like = _is_nt() and (bool(_WIN_DRIVE_PREFIX_RE.match(start.replace("\\", "/"))) or "\\" in start)
        if _is_nt() and (start.startswith(("/", "~")) or win_path_like or ".." in start.replace("\\", "/").split("/")):
            readable(start, cwd, role, session_id=session_id, host=host)
            continue
        # A plain name, or a folder inside it, can still be a link to a place outside.
        there = any(os.path.lexists(os.path.join(cwd, x)) for x in (start, os.path.dirname(start)) if x)
        if start and (start.startswith(("/", "~")) or ".." in start.split("/") or there):
            readable(start, cwd, role)
        if start != value:
            for k, hit in enumerate(glob.iglob(os.path.join(cwd, os.path.expanduser(value)), recursive=True)):
                if k > 5000:
                    raise No(f"{value} names too many files")
                not_family(Path(os.path.realpath(hit)), role)


# ---------------------------------------------------------------- programs

READERS = set("ls cat head tail wc pwd echo printf true false hostname uniq diff nl cut basename dirname stat file tr "
              "fc-list df du free column md5sum sha256sum cmp jq which test ffprobe identify".split())
GREPS = {"grep", "egrep", "fgrep"}


def _without(words: list[str], bad: tuple[str, ...], what: str) -> None:
    for w in words:
        for b in bad:
            if w == b or w.startswith(b + "=") or (len(b) == 2 and re.match(rf"-[A-Za-z]*{b[1]}", w)):
                raise No(f"{what} {w} is not only reading")
            # GNU programs accept a long option cut short
            if b.startswith("--") and w.startswith("--") and len(w) > 3 and b.startswith(w.split("=", 1)[0]):
                raise No(f"{what} {w} is not only reading")


def _no_pattern(words: list[str]) -> list[str]:
    """grep's words without its pattern, which may look like a path."""
    if any(re.match(r"-[A-Za-z]*[ef]", w) and not w.startswith("--") or w.startswith(("--regexp", "--file")) for w in words):
        return words
    k = next((k for k, w in enumerate(words) if not w.startswith("-")), None)
    return words if k is None else words[:k] + words[k + 1:]


def git(words: list[str], cwd: str, role: str = "") -> None:
    if len(words) > 1 and words[0] == "-C":
        if _is_nt():
            cwd, words = _win_norm(words[1], cwd), words[2:]
        else:
            cwd, words = str(_real(words[1], cwd)), words[2:]
    if not words or words[0].startswith("-"):
        raise No("git with a global option")
    verb, rest = words[0], words[1:]
    if _is_nt():
        here_n = _win_norm(cwd)
        if not _win_in(here_n, (_win_hq(),)):
            raise No("git runs inside HQ only, and never in the SomPong repo")
        tree = _win_in(here_n, (_win_root() + "/worktrees",)) and here_n != _win_root() + "/worktrees"
    else:
        here = Path(os.path.realpath(cwd))
        if not _in(here, (HQ,)) or _in(here, (SOMPONG,)):
            raise No("git runs inside HQ only, and never in the SomPong repo")
        tree = _in(here, (ROOT / "worktrees",)) and str(here) != os.path.realpath(ROOT / "worktrees")
    line = " ".join(rest)
    if verb in ("status", "log", "show", "diff", "rev-parse", "ls-files", "ls-tree", "grep", "blame", "merge-base",
                "cat-file", "rev-list", "describe", "shortlog", "check-ignore", "name-rev"):
        _without(rest, ("--output", "--ext-diff", "--textconv", "--no-index", "--filters"), "git")
        if verb == "grep":
            _without(rest, ("--open-files-in-pager", "-O"), "git grep")
            rest = _no_pattern(rest)
        for w in rest:      # origin/main:path is a path too
            if _is_nt() and _WIN_DRIVE_PREFIX_RE.match(w.replace("\\", "/")):
                words_readable([w], cwd)
            else:
                words_readable([w, w.rsplit(":", 1)[-1]], cwd)
        return
    if role == PM_ROLE:
        raise No(f"project_manager is read-only and cannot run git {verb}")
    if role == CAWO_ROLE:
        raise No(f"CAWO is read-only in git and cannot run git {verb} (can_push=false); send the CTO a report letter")
    if verb == "ls-remote" and re.fullmatch(r"((--heads|--tags|-q) )*origin( [A-Za-z0-9_./*-]+)*", line):
        return
    if verb == "fetch" and re.fullmatch(r"(-q )?origin( main)?( -q)?", line):
        return
    if verb == "branch" and re.fullmatch(r"(--show-current|-a|-r|-v|-vv|--list( [^ ]+)?|)", line):
        return
    if (verb, line) in (("remote", "-v"), ("worktree", "list"), ("stash", "list"), ("sparse-checkout", "list")):
        return
    if verb == "worktree":
        m = re.fullmatch(r"add( -q)?( --no-checkout)?( -q)? -b (\S+) (\S+) origin/main", line)
        if _is_nt():
            ok_dest = m and _win_parent(_win_norm(m[5], cwd)) == _win_root() + "/worktrees"
        else:
            ok_dest = m and str(_real(m[5], cwd).parent) == os.path.realpath(ROOT / "worktrees")
        if m and BRANCH.fullmatch(m[4]) and ok_dest:
            return
        raise No("a new worktree is: git worktree add -q --no-checkout -b ph/<name> worktrees/<name> origin/main")
    if not tree:
        raise No(f"git {verb} works only inside your worktree (git -C worktrees/<name> {verb} ...)")
    if verb == "add" and rest and all(w in ("-A", "-u", "--") or not w.startswith("-") for w in rest):
        words_readable(rest, cwd)
        return
    if verb == "commit" and rest:
        k = 0
        while k < len(rest):
            if rest[k] in ("-m", "-F", "-am", "-qm") and k + 1 < len(rest):
                if rest[k] == "-F":
                    readable(rest[k + 1], cwd)
                words_readable([rest[k + 1]], cwd, files_only=True)
                k += 2
            elif rest[k] in ("-q", "-a"):
                k += 1
            else:
                raise No("a commit is: git commit -m '...'")
        return
    if verb == "push":
        names = [w for w in rest if w not in ("-q", "-u")]
        if len(names) == 2 and names[0] == "origin" and BRANCH.fullmatch(names[1]):
            return
        raise No("a push goes to your own branch only: git push -u origin ph/<name>")
    if verb == "sparse-checkout" and re.fullmatch(r"(set|add)( --(no-)?cone)?( [A-Za-z0-9_.][A-Za-z0-9_./-]*)+", line):
        return
    if verb == "update-index" and re.fullmatch(r"--chmod=[+-]x( [A-Za-z0-9_.][A-Za-z0-9_./-]*)+", line):
        return
    if verb == "merge" and re.fullmatch(r"((-q|--no-edit) )*origin/main", line):
        return
    if verb == "checkout" and line in ("", "-q"):
        return
    raise No(f"git {verb} in this form is not on the list")


GH_SHORT = {"-R": "--repo", "-B": "--base", "-H": "--head", "-t": "--title", "-b": "--body", "-F": "--body-file"}


def gh(words: list[str], cwd: str, role: str = "", *, session_id: str = "", host: str = "") -> None:
    what, opts = " ".join(words[:2]), words[2:]
    if what in ("pr view", "pr checks", "pr diff", "pr list", "pr status", "run view", "run list", "issue view",
                "issue list", "repo view"):
        if "--web" in opts or "-w" in opts:
            raise No("gh --web opens a browser")
        return
    if role == PM_ROLE:
        raise No(f"project_manager is read-only and cannot run gh {what}")
    if role == CAWO_ROLE:
        raise No(f"CAWO is read-only on GitHub and cannot run gh {what}; send the CTO a report letter")
    if what == "pr merge":
        if not _is_ea_winbox_ph(role, session_id, host):
            raise No("gh reads, opens a PR or files an issue; a merge is your C-level's: write one `report` letter")
        if not opts or not re.fullmatch(r"[1-9][0-9]*", opts[0]):
            raise No("gh pr merge requires a numeric PR number")
        k, seen_repo, seen_sha, saw_merge = 1, None, None, False
        while k < len(opts):
            name, eq, value = opts[k].partition("=")
            name = GH_SHORT.get(name, name)
            if name == "--merge" and not eq:
                saw_merge = True
                k += 1
                continue
            if name not in ("--repo", "--match-head-commit"):
                raise No(f"gh pr merge flag {opts[k]} is not allowed (only -R/--repo, --merge, --match-head-commit)")
            if not eq:
                k += 1
                if k >= len(opts):
                    raise No(f"gh pr merge: {name} has no value")
                value = opts[k]
            if name == "--repo":
                if seen_repo is not None:
                    raise No("gh pr merge: duplicate --repo")
                seen_repo = value
            else:
                if seen_sha is not None:
                    raise No("gh pr merge: duplicate --match-head-commit")
                seen_sha = value
            k += 1
        if seen_repo != _EA_MERGE_REPO:
            raise No(f"gh pr merge is restricted strictly to {_EA_MERGE_REPO}")
        if not saw_merge:
            raise No("gh pr merge requires --merge")
        if not seen_sha or not _EA_MERGE_SHA_RE.fullmatch(seen_sha):
            raise No("gh pr merge requires --match-head-commit <40hex>")
        return
    if what not in ("pr create", "pr edit", "issue create"):
        raise No("gh reads, opens a PR or files an issue; a merge is your C-level's: write one `report` letter")
    k, seen = 0, {}
    if what == "pr edit" and opts and opts[0].isdigit():
        k = 1
    while k < len(opts):
        name, eq, value = opts[k].partition("=")
        name = GH_SHORT.get(name, name)
        if name == "--draft":
            k += 1
            continue
        if name not in (*GH_SHORT.values(), "--label"):
            raise No(f"gh {what} with {opts[k]}")
        if not eq:
            k += 1
            if k >= len(opts):
                raise No(f"gh {what}: {name} has no value")
            value = opts[k]
        seen[name] = value
        k += 1
    if "--repo" in seen and not re.fullmatch(r"PASAKON/[A-Za-z0-9._-]+", seen["--repo"]):
        raise No("only our own repos (PASAKON/...)")
    if seen.get("--base", "main") != "main" or ("--head" in seen and not BRANCH.fullmatch(seen["--head"])):
        raise No("a PR goes from your own branch to main")
    if "--body-file" in seen:
        readable(seen["--body-file"], cwd)
    words_readable(list(seen.values()), cwd, files_only=True)


# The org's own tools: every subcommand, or only the named ones. A tool that spends, deletes, deploys or sends to a
# customer is not here: it has its own Run card.
TOOLS: dict[str, set[str] | None] = {
    "session_charter": None, "letters": {"list", "read"}, "send_to_cxo": None,
    "send_to_agy": {"list", "send", "reply"}, "host_fill": None, "mesh_check": None, "runner_fit": None,
    "clip_review": None, "kit_overlap": None,
    # The one way a room moves an episode to and from Drive (CEO, Q-20261213-1754-0163): it checks each md5 by id, and
    # it clears a work folder only after that.
    "episode_kit": {"env", "archive", "pull"}, "drive_look": {"ls", "find", "get"},
    "portfolio": {"show", "beat", "milestone", "block", "unblock", "report", "monitor", "order", "stage",
                  "decided", "plan", "replan", "eta-stats", "edit"},
    # A command card runs nothing by itself: the CEO reads it and taps.
    "ask_run": {"create", "ask", "wait", "list", "tail", "cancel", "comment-images", "remind", "cancel-reminder"},
    "send_image_card": None,
    "client_copy_card": None,
    "mooniex_poster": {"submit", "update-media", "status", "watch-card"},
    "org_pipes": {"list", "check"},
    "pm_pipe": None,
    "cgo_experiments": {"list", "due", "export-arms", "upsert", "activate", "status"},
    "take1_prediction": {"prior"},
}
PM_ROLE = "project_manager"
PH_ROLE = "project_head"
CLEVELS = ("cto", "cmo", "coo", "cfo", "cgo", "cawo")
_G2_QUEUE_ROLES = frozenset(r for r in CLEVELS if r != "cawo")
_G2_QUEUE_SUBCMDS = frozenset({"add", "status"})
_LEAD_MAGNET_BIND_ROLES = frozenset(r for r in CLEVELS if r not in ("cgo", "cfo", "cawo"))
_LEAD_MAGNET_BIND_SUBCMDS = frozenset({"list", "check", "bind"})
_LINE_GROUP_POST_ROLES = frozenset(r for r in CLEVELS if r not in ("cgo", "cfo", "cawo"))
_LINE_GROUP_POST_SUBCMDS = frozenset({"preflight", "card", "raise", "card-unsend", "raise-unsend", "posts", "queue"})
_CGO_PIPE_ROLES = frozenset({"cgo", "cto"})
_COS_CHECKPOINT_ROLES = frozenset({"coo", "cto"})
_COS_CHECKPOINT_SUBCMDS = frozenset({"add", "list", "cancel", "update"})
_ROUTINE_REGISTRY_ROLES = frozenset(r for r in CLEVELS if r != "cawo")
_ROUTINE_REGISTRY_SUBCMDS = frozenset({"list", "upsert", "delete"})
_EA_LINE_PROXY_PH_SESSION = "d2edb2cf"
_EA_LINE_PROXY_SUBCMDS = frozenset({"status", "bot-info", "validate-flex", "richmenu-tester", "mock-reset", "logs"})
_EA_LINE_PROXY_DENIED_FLAGS = frozenset({
    "--token", "--secret", "--access-token", "--proxy-token", "--channel-secret", "--id-token", "--db", "--bind-host", "--bind-port",
})
_CAPTURE_OPERATOR_ROLES = frozenset({"cto", "cmo", PH_ROLE})
_CAPTURE_OPERATOR_SUBCMDS = frozenset({"pack", "censor", "archive", "pull", "run", "verify", "validate", "status"})
_CAPTURE_OPERATOR_READ_FLAGS = ("--plan", "--script", "--input", "--shots", "--manifest")
_CAPTURE_OPERATOR_WRITE_FLAGS = ("--out", "--dest")
PM_TOOLS: dict[str, set[str] | None] = {
    "pm_pipe": None,
    "letters": {"list", "read"},
    "send_to_cxo": None,
    "host_fill": None,
    "portfolio": {"show", "report", "monitor", "eta-stats"},
    "org_pipes": {"list", "check"},
}
CAWO_ROLE = "cawo"
CAWO_TOOLS: dict[str, set[str] | None] = {
    "letters": {"list", "read"},
    "send_to_cxo": None,
    "host_fill": None,
    "org_pipes": {"list", "check"},
    "portfolio": {"show", "report", "monitor", "eta-stats"},
    "ask_run": {"ask", "wait", "list", "tail", "cancel"},
    "cgo_experiments": {"list", "due"},
    "runner_fit": {"list", "status-events"},
}
CLEVEL_TOOLS: dict[str, set[str] | None] = {
    "spawn_ph": None,
    "ph_fresh": None,
    "ph_cortex_guard": {"scan", "heal"},
    "paseo_ph": {"close-shadow", "list"},
    "session_status": {"close", "list"},
}
COO_TOOLS: dict[str, set[str] | None] = {"care_approved_reply": {"card", "raise", "posts"},
                                         "bl_dm": {"card-reply"},
                                         "ask_run": TOOLS["ask_run"] | {"payout", "slip"}}
SCRIPTS = {"scripts/live-sessions.sh", "scripts/tab-title.sh", "scripts/session-rename.sh", "scripts/check-post-text.sh"}


def _looks_like_cli_path(word: str) -> bool:
    if not word or " " in word:
        return False
    if word.startswith(("/", "~")):
        return True
    if _is_nt():
        slash = word.replace("\\", "/")
        if _WIN_DRIVE_PREFIX_RE.match(slash) or _WIN_GITBASH_DRIVE_RE.match(slash):
            return True
    return False


def _flag_path_value(word: str) -> str | None:
    if not word.startswith("--") or "=" not in word:
        return None
    rhs = word.split("=", 1)[1]
    return rhs if _looks_like_cli_path(rhs) else None


def org_python(words: list[str], cwd: str, role: str, *, session_id: str = "", host: str = "") -> None:
    is_module_spend = (words[:2] == ["-m", "tools.spend_ledger"])
    is_module_bl_dm = (words[:2] == ["-m", "tools.bl_dm"])
    name = ""
    if words[:1] == ["-m"]:
        words = words[1:]
        if words and words[0].startswith("tools."):
            name = words[0].removeprefix("tools.")
    elif words:
        if _is_nt():
            path_n = _win_norm(words[0], cwd)
            slash_w = words[0].replace("\\", "/")
            if _win_parent(path_n) != _win_root() + "/tools" and slash_w.startswith(("tools/", "./tools/")):
                path_n = _win_norm(words[0], _win_root())
            if _win_parent(path_n) == _win_root() + "/tools" and path_n.endswith(".py"):
                name = posixpath.basename(path_n)[:-3]
        else:
            path = _real(words[0], cwd)
            if str(path.parent) != os.path.realpath(ROOT / "tools") and words[0].startswith(("tools/", "./tools/")):
                path = _real(words[0], str(ROOT))
            if str(path.parent) == os.path.realpath(ROOT / "tools") and path.suffix == ".py":
                name = path.stem
    rest = words[1:]
    if role == CAWO_ROLE:
        if name not in CAWO_TOOLS:
            raise No(f"CAWO cannot run org tool {name or 'you named'} (allow-list only, Q-20261231-1216-4c21)")
        allowed_sub = CAWO_TOOLS[name]
        if allowed_sub is not None and (not rest or rest[0] not in allowed_sub | {"--help", "-h"}):
            raise No(f"CAWO cannot run {name} {rest[0] if rest else ''} (allow-list only, Q-20261231-1216-4c21)")
        if name == "ask_run":
            from lib import cawo_policy
            try:
                cawo_policy.check_ask_run_args(rest)
            except cawo_policy.CawoLimitRefused as exc:
                raise No(str(exc)) from exc
        if name == "send_to_cxo":
            for k, w in enumerate(rest):
                flag, eq, value = w.partition("=")
                if flag.startswith("--sp"):
                    raise No("CAWO cannot open another C-level's session with --spawn")
                if flag.startswith("--fr"):
                    who = value if eq else (rest[k + 1] if k + 1 < len(rest) else "")
                    if not re.fullmatch(r"cawo(-[A-Za-z0-9]+)?", who):
                        raise No("CAWO writes letters only as itself (--from cawo)")
        words_readable(rest, cwd, files_only=True, role=role, session_id=session_id, host=host)
        for k, w in enumerate(rest):
            if _looks_like_cli_path(w):
                readable(w, cwd, role, session_id=session_id, host=host)
            elif (rhs := _flag_path_value(w)) is not None:
                readable(rhs, cwd, role, session_id=session_id, host=host)
            elif w in {"--media", "--image", "--file", "--batch"} and k + 1 < len(rest):
                target = rest[k + 1]
                if target and target != "-" and not target.startswith("-"):
                    readable(target, cwd, role, session_id=session_id, host=host)
        return
    if name == "spend_ledger":
        if (
            role == "cfo"
            and is_module_spend
            and len(rest) == 5
            and rest[0] == "status"
            and rest[1] == "--unit"
            and rest[2] in _SPEND_LEDGER_UNITS
            and rest[3] == "--month-cap"
            and _SPEND_LEDGER_CAP_RE.fullmatch(rest[4])
        ):
            return
        raise No("spend_ledger runs only as cfo: bash scripts/hub/org-python.sh -m tools.spend_ledger status --unit <unit> --month-cap <n>")
    if name == "broker_revenue":
        if role == "cfo" and _valid_cfo_broker_revenue_args(rest):
            return
        raise No("broker_revenue runs only as cfo: bash scripts/hub/org-python.sh tools/broker_revenue.py --month YYYY-MM [--broker xm|exness|all] [--api-only]")
    if name == "cos_checkpoint":
        if role not in _COS_CHECKPOINT_ROLES:
            raise No("cos_checkpoint runs only as coo or cto")
        if not rest or rest[0] not in (_COS_CHECKPOINT_SUBCMDS | {"--help", "-h"}):
            raise No(f"cos_checkpoint {rest[0] if rest else ''} is not on the list for rooms")
        for w in rest[1:]:
            opt, _eq, _value = w.partition("=")
            if opt == "--store" or (opt.startswith("--") and len(opt) > 3 and "--store".startswith(opt)):
                raise No("cos_checkpoint --store override is not allowed in rooms")
            if opt == "--approved-card" or (opt.startswith("--") and len(opt) > 3 and "--approved-card".startswith(opt)):
                raise No("cos_checkpoint --approved-card unlock is allowed only on a CEO /run card")
        words_readable(rest, cwd, files_only=True, role=role)
        return
    if name == "routine_registry":
        if role not in _ROUTINE_REGISTRY_ROLES:
            raise No("routine_registry runs only as a C-level session")
        if not rest or rest[0] not in (_ROUTINE_REGISTRY_SUBCMDS | {"--help", "-h"}):
            raise No(f"routine_registry {rest[0] if rest else ''} is not on the list for rooms")
        for w in rest[1:]:
            opt, _eq, _value = w.partition("=")
            for banned in ("--store", "--seed", "--approved-card"):
                if opt == banned or (opt.startswith("--") and len(opt) > 3 and banned.startswith(opt)):
                    raise No(f"routine_registry {banned} is not allowed in rooms")
        words_readable(rest, cwd, files_only=True, role=role)
        return
    if name == "g2_queue":
        if role not in _G2_QUEUE_ROLES:
            raise No("g2_queue runs only as a C-level session")
        if not rest or rest[0] not in (_G2_QUEUE_SUBCMDS | {"--help", "-h"}):
            raise No(f"g2_queue {rest[0] if rest else ''} is not on the list for rooms")
        if rest[0] == "add":
            for k, w in enumerate(rest[1:], start=1):
                opt, eq, value = w.partition("=")
                if opt == "--clip" or (opt.startswith("--") and len(opt) > 3 and "--clip".startswith(opt)):
                    target = value if eq else (rest[k + 1] if k + 1 < len(rest) else "")
                    if target:
                        readable(target, cwd, role)
        words_readable(rest, cwd, files_only=True, role=role)
        for w in rest:
            if w.startswith(("/", "~")) and " " not in w or w.startswith("--") and "=/" in w:
                readable(w.split("=", 1)[-1] if w.startswith("--") else w, cwd, role)
        return
    if name == "line_group_post":
        if role not in _LINE_GROUP_POST_ROLES:
            raise No("line_group_post runs only as coo, cmo, or cto")
        if not rest or rest[0] not in (_LINE_GROUP_POST_SUBCMDS | {"--help", "-h"}):
            raise No(f"line_group_post {rest[0] if rest else ''} is not on the list for rooms (send/unsend/open-relay run only on a /run card)")
        sub = rest[0]
        if sub not in {"--help", "-h"}:
            for k, w in enumerate(rest[1:], start=1):
                opt, eq, value = w.partition("=")
                if opt in {"--text-file", "--image"} or (
                    opt.startswith("--") and len(opt) > 3 and ("--text-file".startswith(opt) or "--image".startswith(opt))
                ):
                    target = value if eq else (rest[k + 1] if k + 1 < len(rest) else "/")
                    readable(target, cwd, role, session_id=session_id)
        words_readable(rest, cwd, files_only=True, role=role)
        for w in rest:
            if w.startswith(("/", "~")) and " " not in w or w.startswith("--") and "=/" in w:
                readable(w.split("=", 1)[-1] if w.startswith("--") else w, cwd, role, session_id=session_id)
        return
    if name == "lead_magnet_bind":
        if role not in _LEAD_MAGNET_BIND_ROLES:
            raise No("lead_magnet_bind runs only as cmo, coo, or cto")
        if not rest or rest[0] not in (_LEAD_MAGNET_BIND_SUBCMDS | {"--help", "-h"}):
            raise No(f"lead_magnet_bind {rest[0] if rest else ''} is not on the list for rooms")
        sub = rest[0]
        if sub not in {"--help", "-h"}:
            default_cfg = os.path.realpath(ROOT / "config" / "lead-magnets.yaml")
            for k, w in enumerate(rest[1:], start=1):
                opt, eq, value = w.partition("=")
                if opt == "--config" or (opt.startswith("--") and len(opt) > 3 and "--config".startswith(opt)):
                    target = value if eq else (rest[k + 1] if k + 1 < len(rest) else "/")
                    if os.path.realpath(os.path.join(cwd, os.path.expanduser(target))) != default_cfg:
                        if sub == "bind":
                            writable(target, cwd, role)
                        else:
                            readable(target, cwd, role)
        words_readable(rest, cwd, files_only=True, role=role)
        for w in rest:
            if w.startswith(("/", "~")) and " " not in w or w.startswith("--") and "=/" in w:
                target = w.split("=", 1)[-1] if w.startswith("--") else w
                if os.path.realpath(os.path.join(cwd, os.path.expanduser(target))) != os.path.realpath(ROOT / "config" / "lead-magnets.yaml"):
                    readable(target, cwd, role)
        return
    if name == "cgo_daily":
        if role not in _CGO_PIPE_ROLES:
            raise No("cgo_daily runs only as cgo or cto")
        if not rest or rest[0] not in {"digest", "pull", "wake", "--help", "-h"}:
            raise No(f"cgo_daily {rest[0] if rest else ''} is not on the list for rooms")
        if rest[0] in {"pull", "wake"} and "--dry-run" not in rest[1:]:
            raise No(f"cgo_daily {rest[0]} requires --dry-run in rooms (live runs use org-cgo-daily.timer)")
        for k, w in enumerate(rest[1:], start=1):
            opt, eq, value = w.partition("=")
            if opt == "--config" or (opt.startswith("--") and len(opt) > 3 and "--config".startswith(opt)):
                readable(value if eq else (rest[k + 1] if k + 1 < len(rest) else "/"), cwd, role)
        words_readable(rest, cwd, files_only=True, role=role)
        return
    if name == "cgo_intel_store":
        if role not in _CGO_PIPE_ROLES:
            raise No("cgo_intel_store runs only as cgo or cto")
        if not rest or rest[0] not in {"score", "export-latest", "--help", "-h"}:
            raise No(f"cgo_intel_store {rest[0] if rest else ''} is not on the list for rooms")
        if "--sync-db" in rest[1:]:
            raise No("cgo_intel_store --sync-db is not enabled in rooms")
        for k, w in enumerate(rest[1:], start=1):
            opt, eq, value = w.partition("=")
            if opt in {"--store-dir", "--out"} or (
                opt.startswith("--") and len(opt) > 3 and ("--store-dir".startswith(opt) or "--out".startswith(opt))
            ):
                writable(value if eq else (rest[k + 1] if k + 1 < len(rest) else "/"), cwd, role)
        words_readable(rest, cwd, files_only=True, role=role)
        return
    if name == "ea_line_staging_proxy":
        sid_norm = (session_id or "").strip().lower()
        if not (role == "cto" or (role == PH_ROLE and sid_norm == _EA_LINE_PROXY_PH_SESSION)):
            raise No("ea_line_staging_proxy runs only as cto or project_head-d2edb2cf")
        if not rest or rest[0] not in (_EA_LINE_PROXY_SUBCMDS | {"--help", "-h"}):
            raise No(f"ea_line_staging_proxy {rest[0] if rest else ''} is not on the list for rooms")
        sub = rest[0]
        if sub not in {"--help", "-h"}:
            for k, w in enumerate(rest[1:], start=1):
                opt, eq, value = w.partition("=")
                if opt.lower() in _EA_LINE_PROXY_DENIED_FLAGS:
                    raise No(f"ea_line_staging_proxy refuses flag {opt}")
                if opt == "--file" or (opt.startswith("--") and len(opt) > 3 and "--file".startswith(opt)):
                    readable(value if eq else (rest[k + 1] if k + 1 < len(rest) else "/"), cwd, role, session_id=session_id)
        words_readable(rest, cwd, files_only=True, role=role)
        return
    if name == "capture_operator":
        if role not in _CAPTURE_OPERATOR_ROLES:
            raise No("capture_operator runs only as cto, cmo, or project_head")
        if not rest or rest[0] not in (_CAPTURE_OPERATOR_SUBCMDS | {"--help", "-h"}):
            raise No(f"capture_operator {rest[0] if rest else ''} is not on the list for rooms")
        sub = rest[0]
        if sub not in {"--help", "-h"}:
            for k, w in enumerate(rest[1:], start=1):
                opt, eq, value = w.partition("=")
                if any(opt == fl or (opt.startswith("--") and len(opt) > 3 and fl.startswith(opt)) for fl in _CAPTURE_OPERATOR_WRITE_FLAGS):
                    target = value if eq else (rest[k + 1] if k + 1 < len(rest) else "/")
                    writable(target, cwd, role)
                elif opt == "--pack-dir" or (opt.startswith("--") and len(opt) > 3 and "--pack-dir".startswith(opt)):
                    target = value if eq else (rest[k + 1] if k + 1 < len(rest) else "/")
                    if sub in {"censor", "archive"}:
                        writable(target, cwd, role)
                    else:
                        readable(target, cwd, role)
                elif any(opt == fl or (opt.startswith("--") and len(opt) > 3 and fl.startswith(opt)) for fl in _CAPTURE_OPERATOR_READ_FLAGS):
                    target = value if eq else (rest[k + 1] if k + 1 < len(rest) else "/")
                    readable(target, cwd, role)
        words_readable(rest, cwd, files_only=True, role=role)
        for w in rest:
            if w.startswith(("/", "~")) and " " not in w or w.startswith("--") and "=/" in w:
                readable(w.split("=", 1)[-1] if w.startswith("--") else w, cwd, role)
        return
    if name == "bl_dm":
        if not is_module_bl_dm:
            raise No("bl_dm runs only via: bash scripts/hub/org-python.sh -m tools.bl_dm card-reply ...")
        if role != "coo":
            raise No("bl_dm card-reply runs only as coo")
        if not rest or rest[0] not in {"card-reply", "--help", "-h"}:
            raise No(
                f"bl_dm {rest[0] if rest else ''} is not on the list for rooms (send-reply runs only on a /run card)"
            )
        if rest[0] == "card-reply":
            banned_flags = ("--state-dir", "--config", "--cdp-url", "--lock-owner", "--owner", "--lock-wait")
            for w in rest[1:]:
                opt, _eq, _value = w.partition("=")
                for banned in banned_flags:
                    if opt == banned or (opt.startswith("--") and len(opt) > 3 and banned.startswith(opt)):
                        raise No(f"bl_dm card-reply {banned} override is not allowed in rooms")
                if opt in {"--ow", "--own"}:
                    raise No("bl_dm card-reply --owner override is not allowed in rooms")
                if _looks_like_cli_path(w) or _flag_path_value(w) is not None:
                    raise No("bl_dm card-reply does not accept filesystem path arguments in rooms")
            words_readable(rest, cwd, files_only=True, role=role, session_id=session_id, host=host)
        return
    if role == PM_ROLE:
        allowed = PM_TOOLS
    else:
        allowed = {**TOOLS, **(CLEVEL_TOOLS if role in CLEVELS else {}), **(COO_TOOLS if role == "coo" else {})}
    if name not in allowed:
        raise No(f"the org tool {name or 'you named'} is not on the list for rooms")
    if allowed[name] is not None and (not rest or rest[0] not in allowed[name] | {"--help", "-h"}):
        raise No(f"{name} {rest[0] if rest else ''} is not on the list for rooms")
    if name == "drive_look" and rest[0] == "get" and len(rest) > 2:
        writable(rest[2], cwd, role)
    if name == "cgo_experiments":
        sub_writes = rest[0] in {"upsert", "activate", "status"}
        for k, w in enumerate(rest):
            opt, eq, value = w.partition("=")
            if opt.startswith("--") and len(opt) > 3 and "--store-dir".startswith(opt):
                target = value if eq else (rest[k + 1] if k + 1 < len(rest) else "/")
                if sub_writes:
                    writable(target, cwd, role)
                else:
                    readable(target, cwd, role)
    if name == "episode_kit":
        for k, w in enumerate(rest):
            opt, eq, value = w.partition("=")
            if opt.startswith("--") and len(opt) > 3 and ("--clean-local".startswith(opt) or "--dest".startswith(opt)):
                writable(value if eq else (rest[k + 1] if k + 1 < len(rest) else "/"), cwd, role, session_id=session_id, host=host)
    if name in ("send_image_card", "ask_run"):
        for k, w in enumerate(rest):
            opt, eq, value = w.partition("=")
            if opt in {"--image", "--media", "--file", "--batch"} or (
                opt.startswith("--") and len(opt) > 3
                and any(fl.startswith(opt) for fl in ("--image", "--media", "--file", "--batch"))
            ):
                target = value if eq else (rest[k + 1] if k + 1 < len(rest) else "/")
                if target != "-":
                    readable(target, cwd, role, session_id=session_id, host=host)
            elif name == "ask_run" and (
                opt in {"--out", "--out-dir"} or (
                    opt.startswith("--") and len(opt) > 3
                    and any(fl.startswith(opt) for fl in ("--out", "--out-dir"))
                )
            ):
                target = value if eq else (rest[k + 1] if k + 1 < len(rest) else "/")
                writable(target, cwd, role, session_id=session_id, host=host)
    # A message may talk about any path; a file that is handed over may not hold a secret.
    words_readable(rest, cwd, files_only=True, role=role, session_id=session_id, host=host)
    for k, w in enumerate(rest):
        if _looks_like_cli_path(w):
            readable(w, cwd, role, session_id=session_id, host=host)
        elif (rhs := _flag_path_value(w)) is not None:
            readable(rhs, cwd, role, session_id=session_id, host=host)
        elif w in {"--media", "--image", "--file", "--batch"} and k + 1 < len(rest):
            target = rest[k + 1]
            if target and target != "-" and not target.startswith("-"):
                readable(target, cwd, role, session_id=session_id, host=host)


def simple(words: list[str], cwd: str, role: str, *, session_id: str = "", host: str = "") -> str:
    """Raises No, or returns the folder the next command runs in."""
    words = list(words)
    if words and words[0].startswith("./scripts/"):
        words.insert(0, "bash")
    while words and re.match(r"[A-Za-z_][A-Za-z0-9_]*=", words[0]):
        if _is_nt():
            raise No(f"{words[0].split('=')[0]}=... is not supported in PowerShell 5.1")
        if not re.match(r"(ORG_MESH_DISPATCH|ORG_LIVE_SESSIONS_AGY|TZ|LC_ALL|LANG)=", words[0]):
            raise No(f"{words[0].split('=')[0]}=... in front of a command is for the box")
        words.pop(0)
    if not words:
        return cwd
    prog, rest = words[0], words[1:]
    if _is_nt():
        prog_base = re.split(r"[/\\]", prog)[-1].lower()
        for ext in (".exe", ".cmd", ".bat", ".ps1"):
            if prog_base.endswith(ext):
                prog_base = prog_base[:-len(ext)]
                break
        if prog_base in WIN_DENIED_PROGS:
            raise No(f"`{prog[:40]}` is refused on Windows")
    if prog in GREPS | {"diff", "cp"} and any(
            re.match(r"-[A-Za-z]*[rRa]|--(rec|der|dir|arch)", w) or re.match(r"-[A-Za-z]*d", w) for w in rest):
        starts = [re.split(r"[*?\[]", w)[0] or "." for w in (_no_pattern(rest) if prog in GREPS else rest) if w[:1] != "-"]
        there = [s for s in starts if os.path.lexists(os.path.join(cwd, os.path.expanduser(s)))]
        for start in there or ["."]:        # grep without a path takes the folder it runs in
            not_above_family(start, cwd, role)
    if role == "coo" and prog == "python3" and rest and not rest[0].startswith("-"):
        if _real(rest[0], cwd) == Path(os.path.realpath(SOMPONG / "docs" / "coo" / "lunar-check.py")) and len(rest) == 1:
            return cwd      # numbers only; the COS's room cannot change this file
        org_python(rest, cwd, role, session_id=session_id, host=host)
        return cwd
    if prog == "cd":
        if _is_nt():
            if len(rest) != 1:
                raise No("cd goes to one folder inside HQ")
            norm = _win_norm(rest[0], cwd)
            if not _win_in(norm, _win_reads()):
                raise No("cd goes to one folder inside HQ")
            return norm
        if len(rest) != 1 or not _in(_real(rest[0], cwd), (HQ, BRAIN, APP_BRAIN)):
            raise No("cd goes to one folder inside HQ")
        return str(_real(rest[0], cwd))
    if prog in ("echo", "printf"):
        words_readable(rest, cwd, files_only=True, role=role)
    elif prog in GREPS:
        words_readable(_no_pattern(rest), cwd, role=role)
        words_readable(rest, cwd, files_only=True, role=role)
    elif prog in READERS:
        words_readable(rest, cwd, role=role)
        if prog == "uniq" and len([w for w in rest if not w.startswith("-")]) > 1:
            raise No("uniq with an output file")
        if prog == "file":
            _without(rest, ("-C", "--compile"), prog)
    elif prog == "date":
        _without(rest, ("-s", "--set"), prog)
        if any(w[0] not in "+-" for w in rest if w) and not any(w.startswith(("-d", "--date", "-r")) for w in rest):
            raise No("date only shows the time")
    elif prog in ("sort", "tree"):
        _without(rest, ("-o", "--output", "--compress-program", "-T"), prog)
        words_readable(rest, cwd, role=role)
    elif prog == "sed":
        if len(rest) < 2 or rest[0] != "-n" or not re.fullmatch(r"[0-9,$;p ]+", rest[1]) or any(w.startswith("-") for w in rest[2:]):
            raise No("sed only prints lines here: sed -n 10,20p file")
        words_readable(rest[2:], cwd, role=role)
    elif prog == "find":
        for w in rest:
            if re.match(r"-(exec|ok|delete|fprint|fls)", w):
                raise No(f"find {w} is not only reading")
        words_readable(rest, cwd, role=role)
    elif prog in ("mkdir", "touch", "cp"):
        if role == PM_ROLE:
            raise No(f"project_manager cannot run {prog}; use tools/pm_pipe.py")
        if any(w.startswith("-") and w not in ("-p", "-r", "-a", "-n", "-v", "-f") for w in rest):
            raise No(f"{prog} with an option that is not on the list")
        paths = [w for w in rest if not w.startswith("-")]
        if len(paths) < (2 if prog == "cp" else 1) or any(re.search(r"[*?\[]", w) for w in paths[-1:]):
            raise No(f"{prog} needs its paths")
        for w in paths[:-1] if prog == "cp" else []:
            words_readable([w], cwd, role=role)
            readable(re.split(r"[*?\[]", w)[0] or ".", cwd, role)
        for w in paths[-1:] if prog == "cp" else paths:
            writable(w, cwd, role)
    elif prog == "tee":
        if role == PM_ROLE:
            raise No("project_manager cannot run tee; use tools/pm_pipe.py")
        for w in rest:
            if w != "-a":
                writable(w, cwd, role)
    elif prog == "git":
        git(rest, cwd, role)
    elif prog == "gh":
        gh(rest, cwd, role, session_id=session_id, host=host)
    elif prog == "gitleaks" and rest[:1] in (["git"], ["dir"], ["detect"]):
        _without(rest, ("--report-path", "-r", "--config", "-c"), prog)
        words_readable(rest, cwd)
    elif prog in ("codex", "agy", "claude", "node", "python3", "ffmpeg") and rest in (["--version"], ["-version"], ["-V"]):
        pass
    elif prog == "bash" and rest:
        if _is_nt():
            script_n = _win_norm(rest[0], cwd) if rest[0] != "-n" else ""
            here_n = _win_root() + "/"
            name = script_n.removeprefix(here_n) if script_n.startswith(here_n) else ""
        else:
            script = str(_real(rest[0], cwd))
            here = os.path.realpath(ROOT) + "/"
            name = script.removeprefix(here) if script.startswith(here) else ""
        if name == "scripts/hub/org-python.sh":
            org_python(rest[1:], cwd, role, session_id=session_id, host=host)
        elif name in SCRIPTS:
            words_readable(rest[1:], cwd, files_only=True, role=role, session_id=session_id, host=host)
        elif rest[0] == "-n" and len(rest) == 2:
            readable(rest[1], cwd, role, session_id=session_id, host=host)
        else:
            raise No(f"{rest[0]} is not one of the scripts that run directly")
    # Windows PowerShell 5.1: allow direct venv Python or python/python.exe strictly for tools.<allowed> / tools/<allowed>.py.
    elif _is_nt() and (
        prog_base in ("python", "python3")
        or _win_norm(prog, cwd) in (
            _win_root() + "/.venv/scripts/python.exe",
            "c:/users/passg/mooniex/org/.venv/scripts/python.exe",
        )
    ):
        if rest[:1] == ["-m"] and len(rest) >= 2 and rest[1].startswith("tools."):
            org_python(rest, cwd, role, session_id=session_id, host=host)
        elif rest and not rest[0].startswith("-"):
            cand_n = _win_norm(rest[0], cwd)
            slash_r = rest[0].replace("\\", "/")
            if _win_parent(cand_n) != _win_root() + "/tools" and slash_r.startswith(("tools/", "./tools/")):
                cand_n = _win_norm(rest[0], _win_root())
            if _win_parent(cand_n) != _win_root() + "/tools" or not cand_n.endswith(".py"):
                raise No(f"{rest[0]} is outside {_win_root()}/tools")
            org_python(rest, cwd, role, session_id=session_id, host=host)
        else:
            raise No("python on Windows runs only -m tools.<allowed> or tools/<allowed>.py (never -c)")
    # the live checkout's python by its own path; realpath would name the system's
    elif os.path.normpath(os.path.join(cwd, prog)) == str(ROOT / ".venv/bin/python") and rest[:2] == ["-m", "pytest"]:
        words_readable(rest[2:], cwd)
        for w in rest[2:]:
            if re.match(r"--(basetemp|junit|log-file|rootdir|debug|pastebin)", w):
                raise No(f"pytest {w} writes a file; use the box")
    else:
        raise No(f"`{prog[:40]}` is not on the list of commands that run directly")
    return cwd


def command(text: str, cwd: str, role: str = "", *, session_id: str = "", host: str = "") -> None:
    if _is_ea_winbox_ph(role, session_id, host) and (
        _ea_backtest_command_ok(text, cwd) or _ea_winbox_hash_command_ok(text, cwd)
    ):
        return
    boxed = _BOX.fullmatch(text.strip())
    if boxed and "BOX" not in boxed[1].split("\n"):
        if _is_nt():
            raise No("box.sh is not available on Windows")
        if role == PM_ROLE:
            raise No("project_manager cannot run shell builds in box.sh; use tools/pm_pipe.py")
        return
    if _is_nt():
        _win_check_ps51(text)
    cmds = split(text)
    if not cmds:
        raise No("an empty command")
    for k, (sign, words, files) in enumerate(cmds):
        for path in files:
            writable(path, cwd, role)
        if not words:
            continue
        to = simple(words, cwd, role, session_id=session_id, host=host)
        if words[0] == "cd":
            after = [c[0] for c in cmds[k + 1:]]
            if sign in ("|", "||") or after[:1] in (["|"], ["||"]):
                raise No("cd stands on its own, not in a pipe or behind ||")
            # A cd that fails leaves the rest of the line in the old folder.
            if not os.path.isdir(to) and any(x not in ("&&", "|") for x in after):
                raise No(f"{to} does not exist yet; use && behind cd")
        cwd = to


# ---------------------------------------------------------------- tool calls

READ_TOOLS = {"read_file": "Path", "view_file": "AbsolutePath"}
WRITE_TOOLS = {"write_file": "Path", "edit_file": "Path", "write_to_file": "TargetFile",
               "replace_file_content": "TargetFile", "multi_replace_file_content": "TargetFile"}
MCP = {"org": {"ask_ceo", "ask_run", "ask_run_wait", "send_to_cxo", "send_to_clevel", "recall", "wiki_read", "wiki_list",
               "wiki_search", "get_task", "list_projects", "check_collisions", "stats"},
       "lungnote": {"search_notes", "read_note", "list_todos", "list_recent"}}
MCP_PM = {"org": {"send_to_cxo", "recall", "wiki_read", "wiki_list", "wiki_search", "get_task", "list_projects", "stats"}}
MCP_COO = {"org": MCP["org"] | {"email_ceo", "agy_list", "agy_send"},
           "lungnote": MCP["lungnote"] | {"add_todo", "complete_todo", "create_note", "append_note"}}
SOMPONG_TOOLS = {"ask_ceo", "partner_accounts", "partner_volume", "partner_lookup", "partner_client", "partner_summary",
                 "mail_list", "mail_read", "mail_attachment", "mail_label", "draft_create", "draft_update", "draft_list"}
# Allowed when this argument names something of the CEO's.
SOMPONG_CEO = {"reply": "event_id", "skip": "event_id", "drive_share": "event_id", "media": "message_id",
               "history": "target", "send": "target"}


def _translate_for_cos_gate(name: str, args: dict) -> tuple[str, dict]:
    if name == "run_command":
        return "Bash", {"command": str(args.get("CommandLine") or "")}
    if name in READ_TOOLS:
        return "Read", {"file_path": str(args.get(READ_TOOLS[name]) or "")}
    if name in WRITE_TOOLS:
        return "Write", {"file_path": str(args.get(WRITE_TOOLS[name]) or "")}
    if name == "grep_search":
        return "Grep", {"path": str(args.get("SearchPath") or "")}
    if name == "call_mcp_tool":
        server = str(args.get("ServerName") or "")
        tool = str(args.get("ToolName") or "")
        inner = args.get("Arguments") or {}
        if isinstance(inner, str):
            inner = json.loads(inner)
        return f"mcp__{server}__{tool}", (inner if isinstance(inner, dict) else {})
    return name, dict(args)


def sompong(tool: str, args: dict, *, unified_ok: bool = False) -> None:
    if unified_ok:
        if tool not in SOMPONG_TOOLS and tool not in SOMPONG_CEO:
            raise No(f"the tool sompong/{tool} is not on the list for rooms")
        for path in args.get("media_paths") or []:
            readable(str(path), str(SOMPONG / "work" / "media"), "coo")
        if tool == "drive_share":
            readable(str(args["path"]), str(SOMPONG / "work"), "coo")
        return
    if tool in SOMPONG_TOOLS:
        return
    if tool not in SOMPONG_CEO:
        raise No(f"the tool sompong/{tool} is not on the list for rooms")
    if str(args.get(SOMPONG_CEO[tool])) not in ceo_ids():
        raise No(f"{tool} works here only for the CEO's own messages; a customer is answered on a Run card, and the "
                 "family by the COS on Claude")
    for path in args.get("media_paths") or []:
        readable(str(path), str(SOMPONG / "work" / "media"))
    if tool == "drive_share":
        readable(str(args["path"]), str(SOMPONG / "work"))


def _check_data_analyst_readonly(name: str, args: dict) -> str | None:
    """Enforce lib.data_analyst_guard for data_analyst tool calls (AUDIT-283133-IMPL)."""
    import sys

    if str(REPO) not in sys.path:
        sys.path.insert(0, str(REPO))
    from lib import data_analyst_guard

    if name == "call_mcp_tool":
        inner = args.get("Arguments") or {}
        inner_obj = json.loads(inner) if isinstance(inner, str) else inner
        tool_name = f"{args.get('ServerName')}/{args.get('ToolName')}"
        tool_input = inner_obj if isinstance(inner_obj, dict) else {}
    else:
        tool_name = name
        tool_input = args
    return data_analyst_guard.check_tool_call("data_analyst", tool_name, tool_input)


def refusal(name: str, args: dict, cwd: str, role: str = "", *, session_id: str = "", host: str = "") -> str | None:
    """Why this call is refused, or None when it runs."""
    try:
        cwd = str(args.get("Cwd") or cwd or ROOT)
        if (role or "").strip().lower() == "data_analyst":
            da_reason = _check_data_analyst_readonly(name, args)
            if da_reason:
                raise No(da_reason)
        unified_cos = (role == "coo" and _cos_unified_on())
        if unified_cos:
            c_tool, c_input = _translate_for_cos_gate(name, args)
            ok, reason, _is_fam = _cos_family_gate().check_cos_tool(c_tool, c_input, cwd)
            if not ok:
                raise No(reason)
        if name == "run_command":
            command(str(args["CommandLine"]), cwd, role, session_id=session_id, host=host)
        elif name in READ_TOOLS:
            readable(str(args[READ_TOOLS[name]]), cwd, role, session_id=session_id, host=host,
                     exact_ea_live_read=True)
        elif name in WRITE_TOOLS:
            target = str(args[WRITE_TOOLS[name]])
            writable(target, cwd, role, session_id=session_id, host=host)
            if _is_ea_winbox_ph(role, session_id, host):
                _check_ea_write_content(target, args, cwd)
        elif name == "grep_search":
            readable(str(args.get("SearchPath") or cwd), cwd, role, session_id=session_id, host=host)
            not_above_family(str(args.get("SearchPath") or cwd), cwd, role)
        elif name == "schedule":
            raise No(
                "the schedule tool holds a Paseo room 'running' across turns and piles up queued wakes; "
                "end your turn and rely on event wakes or host systemd timers"
            )
        elif name == "call_mcp_tool":
            inner = args.get("Arguments") or {}
            if role == "coo" and args.get("ServerName") == "sompong":
                sompong(str(args.get("ToolName")), json.loads(inner) if isinstance(inner, str) else inner, unified_ok=unified_cos)
            else:
                mcp_table = MCP_PM if role == PM_ROLE else (MCP_COO if role == "coo" else MCP)
                if args.get("ToolName") not in mcp_table.get(str(args.get("ServerName")), ()):
                    raise No(f"the tool {args.get('ServerName')}/{args.get('ToolName')} is not on the list for rooms")
        else:
            raise No(f"the tool {name} is not on the list for rooms")
    except No as why:
        return f"Refused by rule: {why}." + _hint(role)
    except Exception as why:  # noqa: BLE001 -- not understood is not allowed
        return f"Refused by rule: the call could not be read ({type(why).__name__})." + _hint(role)
    return None


def switched_on(environ=os.environ) -> bool:
    """The rule is in force in this room. The COS's user cannot read the flag; coo.sh tells it."""
    if environ.get("CXO_ROLE") == "coo":
        return environ.get("ORG_AGY_NO_PROMPT") == "1"
    if _is_nt():
        local_app = environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        home = Path(environ.get("ORG_PASEO_HOME") or Path(local_app) / "mooniex-paseo" / "home")
    else:
        home = Path(environ.get("ORG_PASEO_HOME") or "/opt/mooniex-paseo/home")
    return (home / "org-agy-no-prompt-on").exists()


def covers(name: str) -> bool:
    """The tools AGY asks about, its search in files, and schedule (refused in Paseo rooms)."""
    return name in ("run_command", "call_mcp_tool", "grep_search", "schedule") or name in READ_TOOLS or name in WRITE_TOOLS


if __name__ == "__main__":
    import sys
    print(refusal("run_command", {"CommandLine": sys.argv[1]}, os.getcwd(), os.environ.get("CXO_ROLE", "")) or "runs")
