#!/usr/bin/env python3
"""Read-only window onto the Mac's sessions and files for C-level sessions on Contabo.

CEO Q-20261215-1010-3496 ("อนุมัติตามแบบนี้ ทุก C-level": "เฉพาะงานสายงานที่คุณดูแล และ Session PH
ย่อยเท่านั้น"). Design, blast radius, audit and rate limit: docs/design/mac-read.md.

Two modes, one file (stdlib only, Python 3.9+, so the Mac's own python3 runs it):

  local   RUNS ON THE MAC. The Console peer executor execs it with fixed argv
              python3 tools/mac_read.py local <verb> --json <args-json>
          and the Console puts the caller's lane into the args (from the org token class, never
          from the caller). Prints one JSON object: {"ok": true, "verb", "result"} or
          {"ok": false, "error": <code>, "message"}. Verbs:
            sessions.list  {lane, since?, app?, limit?}   Claude, AGY and Codex sessions of the lane
            session.digest {lane, id, since?}             catch-up after a limit-reach
            session.read   {lane, id, offset, limit<=200, cursor?}   paged turns, no total cap
            file.read      {lane, path, offset, limit<=256KB}        under hq_root / brain_root only
            status         {}                             uptime, load, RAM, disk, agent process counts
  client  RUNS ON CONTABO. POST /api/run/mac-read with the session's org token (the same token
          loading as tools/ask_run.py). mac_read(verb, args) is what the `mac_read` MCP tool calls.

Everything returned goes through redact_deep(): secret shapes become [REDACTED]; customer phone
numbers, LINE user ids and account numbers are masked. Paths that look like secrets are refused.
Nothing here writes, deletes, runs a session's command or opens a socket (client mode aside).
"""
from __future__ import annotations

import argparse
import base64
import dataclasses
import fnmatch
import json
import os
import re
import shutil
import stat
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

CONFIG_PATH = ROOT / "config" / "mac-read.yaml"
HUB_PATH = "/api/run/mac-read"
HUB_TIMEOUT_S = 90.0
VERBS = ("sessions.list", "session.digest", "session.read", "file.read", "status")
APPS = ("claude", "agy", "codex")

LIST_DEFAULT, LIST_MAX = 100, 300
READ_DEFAULT, READ_MAX = 50, 200          # turns per session.read page
PAGE_CHARS = 90_000                       # text characters per session.read page (a tool result must fit a context)
TURN_CHARS = 6_000                        # one turn's text is cut here
FILE_DEFAULT, FILE_MAX = 32 * 1024, 256 * 1024
ALIGN_BYTES = 4096                        # file.read looks this far to end/start a page on a line
BATCH_LINES, BATCH_BYTES, LINE_MAX = 800, 8 * 2**20, 4 * 2**20
DIGEST_USER, DIGEST_ASSISTANT, DIGEST_ITEMS = 8, 3, 30

_UUID = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
_UUID_RE = re.compile(_UUID)
_ID_RE = re.compile(r"[0-9a-f-]{8,36}")


class MacReadError(Exception):
    """A refusal or a failure with a stable code. The message never carries file or session content."""

    def __init__(self, code: str, message: str = ""):
        super().__init__(message or code)
        self.code = code


# ------------------------------------------------------------------ policy (config/mac-read.yaml)
def _scalar(s: str) -> Any:
    s = s.strip()
    if len(s) >= 2 and s[0] == s[-1] and s[0] in "\"'":
        return s[1:-1]
    if s in ("", "null", "~"):
        return None
    if s in ("true", "false"):
        return s == "true"
    try:
        return int(s)
    except ValueError:
        return s


def _strip_comment(line: str) -> str:
    quote = None
    for i, ch in enumerate(line):
        if quote:
            quote = None if ch == quote else quote
        elif ch in "\"'":
            quote = ch
        elif ch == "#" and (i == 0 or line[i - 1].isspace()):
            return line[:i].rstrip()
    return line.rstrip()


def _flow_list(text: str) -> list:
    body, items, cur, quote = text.strip()[1:-1], [], "", None
    for ch in body + ",":
        if quote:
            cur += ch
            quote = None if ch == quote else quote
        elif ch in "\"'":
            cur += ch
            quote = ch
        elif ch == ",":
            if cur.strip():
                items.append(_scalar(cur))
            cur = ""
        else:
            cur += ch
    return items


def parse_simple_yaml(text: str) -> dict:
    """The YAML subset config/mac-read.yaml uses (nested maps, block lists, [flow] lists, scalars).
    tests/test_mac_read.py checks it against yaml.safe_load on the real file."""
    rows = []
    for raw in text.splitlines():
        line = _strip_comment(raw)
        if line.strip():
            rows.append((len(line) - len(line.lstrip(" ")), line.strip()))

    def block(i: int, indent: int):
        if rows[i][1].startswith("- "):
            items = []
            while i < len(rows) and rows[i][0] == indent and rows[i][1].startswith("- "):
                items.append(_scalar(rows[i][1][2:]))
                i += 1
            return items, i
        out: dict = {}
        while i < len(rows) and rows[i][0] == indent and not rows[i][1].startswith("- "):
            key, _, rest = rows[i][1].partition(":")
            key, rest, i = key.strip().strip("\"'"), rest.strip(), i + 1
            if rest:
                out[key] = _flow_list(rest) if rest.startswith("[") else _scalar(rest)
            elif i < len(rows) and rows[i][0] > indent:
                out[key], i = block(i, rows[i][0])
            else:
                out[key] = None
        return out, i

    return block(0, rows[0][0])[0] if rows else {}


@dataclasses.dataclass(frozen=True)
class Policy:
    hq_root: str
    brain_root: str
    scan_cap: int
    lanes: dict      # lane -> [keyword]
    can_see: dict    # caller lane -> [session lane | "unknown"]
    files: dict      # "all" | lane | "hide" -> [folder relative to hq_root]


def load_policy(path: Path | None = None) -> Policy:
    path = CONFIG_PATH if path is None else path
    try:
        raw = parse_simple_yaml(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, IndexError) as e:
        raise MacReadError("config", f"cannot read {path.name}: {type(e).__name__}") from None

    def need(key: str, kind: type):
        val = raw.get(key)
        if not isinstance(val, kind) or isinstance(val, bool) or not val:
            raise MacReadError("config", f"{path.name}: {key!r} is missing or not a {kind.__name__}")
        return val

    def lists(key: str) -> dict:
        val = need(key, dict)
        for k, v in val.items():
            if v is None:
                val[k] = v = []
            if not isinstance(v, list) or not all(isinstance(x, str) and x.strip() for x in v):
                raise MacReadError("config", f"{path.name}: {key}.{k} must be a list of words")
        return val

    pol = Policy(
        hq_root=need("hq_root", str), brain_root=need("brain_root", str), scan_cap=need("scan_cap", int),
        lanes=lists("lanes"), can_see=lists("can_see"), files=lists("files"),
    )
    for root in (pol.hq_root, pol.brain_root):
        if not os.path.isabs(os.path.expanduser(root)):
            raise MacReadError("config", f"{path.name}: roots must be absolute paths")
    if not 10 <= pol.scan_cap <= 2000:
        raise MacReadError("config", f"{path.name}: scan_cap must be 10..2000")
    known = set(pol.lanes) | {"unknown"}
    for lane, seen in pol.can_see.items():
        if not set(seen) <= known:
            raise MacReadError("config", f"{path.name}: can_see.{lane} names a lane that is not in lanes")
    return pol


# ------------------------------------------------------------------ redaction
# tools/takeover.py redact_secrets (sk-, GitHub, Slack, JWT, Bearer) runs first; these add the rest.
_KEYWORDS = (r"(?:token|secret|passw(?:or)?d|api[_-]?key|private[_-]?key|client[_-]?secret|access[_-]?key"
             r"|auth[_-]?key|credential)")
_ASSIGN = re.compile(r"(?i)\b([A-Za-z0-9_.-]*" + _KEYWORDS + r"[A-Za-z0-9_.-]*)([\"']?\s*[:=]\s*)([\"']?)"
                     r"([^\s\"',;`)}\]]{8,})")
_BLOB = re.compile(r"[A-Za-z0-9+/_=-]{200,}")
_ACCT_WORDS = (r"(?:account|acct|a/c|login|uid|mt[45]|trading\s+id|client\s+id|partner\s+id)"
               r"(?:\s*(?:no\.?|number|id|#))?")
_REDACTIONS: list = [
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY(?: BLOCK)?-----.*?(?:-----END [A-Z ]*PRIVATE KEY(?: BLOCK)?-----|\Z)",
                re.S), "[REDACTED]"),
    (re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"), "[REDACTED]"),
    (re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b"), "[REDACTED]"),
    (re.compile(r"\b[sr]k_(?:live|test)_[A-Za-z0-9]{16,}\b"), "[REDACTED]"),
    (re.compile(r"\b\d{8,10}:[A-Za-z0-9_-]{35}\b"), "[REDACTED]"),               # Telegram bot token
    (re.compile(r"\b(?:npm|glpat|hf)[_-][A-Za-z0-9_-]{20,}\b"), "[REDACTED]"),
    (re.compile(r"(?i)(\bauthorization:\s*(?:basic|token|bearer)\s+)[^\s\"']{8,}"), r"\1[REDACTED]"),
    (re.compile(r"(?i)(\b[a-z][a-z0-9+.-]*://[^\s:/@]+:)[^\s@/]+(@)"), r"\1[REDACTED]\2"),  # user:pass@host
    # people and accounts (the CEO's rule: customer phone numbers and account ids are masked)
    (re.compile(r"\bU[0-9a-f]{32}\b"), "[LINE-ID]"),
    (re.compile(r"(?<![\w+-])(?:\+?66[\s-]?|0)[689]\d[\s-]?\d{3}[\s-]?\d{4}(?!\d)"), "[PHONE]"),
    (re.compile(r"(?<![\w+-])\+\d{1,3}(?:[\s-]?\d{2,4}){2,4}(?!\d)"), "[PHONE]"),
    (re.compile(r"(?<!\d)\d-\d{4}-\d{5}-\d{2}-\d(?!\d)"), "[ID-MASKED]"),
    (re.compile(r"(?<![\d-])\d{3}-\d{1,3}-\d{5}-\d(?![\d-])"), "[ACCOUNT]"),
    (re.compile(r"(?i)\b(" + _ACCT_WORDS + r"\s*[:=#]?\s*)\d[\d -]{4,16}\d(?!\d)"), r"\1[ACCOUNT]"),
    (re.compile(r"((?:พอร์ต|เลขที่บัญชี|เลขบัญชี|บัญชี|ไอดี)\s*[:=#]?\s*)\d[\d -]{4,16}\d(?!\d)"), r"\1[ACCOUNT]"),
]
_takeover_redact = None


def _assign_sub(m: "re.Match") -> str:
    val = m.group(4)
    if val.startswith(("$", "%", "<", "{{", "[REDACTED")) or val.isdigit() or val.lower() in (
            "null", "none", "true", "false", "undefined"):
        return m.group(0)                         # an env var name, a count, a flag: not a secret
    return m.group(1) + m.group(2) + m.group(3) + "[REDACTED]"


def _blob_sub(m: "re.Match") -> str:
    s = m.group(0)
    if s.count("/") > 3 and not any(c.isdigit() for c in s[-40:]):
        return s                                  # a long path, not base64
    return "[REDACTED-BLOB]"


def redact(text: str) -> str:
    global _takeover_redact
    if not text:
        return text
    if _takeover_redact is None:
        from tools.takeover import redact_secrets
        _takeover_redact = redact_secrets
    out = _takeover_redact(text)
    for pat, rep in _REDACTIONS:
        out = pat.sub(rep, out)
    out = _ASSIGN.sub(_assign_sub, out)
    return _BLOB.sub(_blob_sub, out)


_NO_REDACT = frozenset({"id", "app", "lane", "ts", "first_ts", "last_ts", "role", "verb", "next_cursor"})


def redact_deep(obj: Any, key: str = "") -> Any:
    """Every string in a result goes through redact(), except the structural fields (ids, stamps)."""
    if isinstance(obj, str):
        return obj if key in _NO_REDACT else redact(obj)
    if isinstance(obj, list):
        return [redact_deep(x, key) for x in obj]
    if isinstance(obj, dict):
        return {k: redact_deep(v, k) for k, v in obj.items()}
    return obj


# ------------------------------------------------------------------ deny list (paths)
_DENY_DIRS = frozenset({".ssh", ".gnupg", ".aws", ".azure", ".kube", ".docker", ".git", ".mozilla",
                        ".password-store", "library", "user data"})
_DENY_DIR_GLOBS = ("*profile*", "browser-home*", "chrome-user-data*")
_DENY_FILE_GLOBS = (
    ".env", ".env.*", "*.env", "*.pem", "*.key", "*.p12", "*.pfx", "*.p8", "*.jks", "*.keystore", "*.kdbx",
    "*.keychain*", "id_rsa*", "id_dsa*", "id_ecdsa*", "id_ed25519*", "*token*.json", "*.token", ".netrc",
    "_netrc", ".npmrc", ".pypirc", ".pgpass", ".git-credentials", "credentials", "credentials.*",
    ".credentials*", "auth.json", "*secret*.json", "*secret*.yaml", "*secret*.yml", "*secret*.toml",
    "service-account*.json", "login data*", "cookies", "cookies.*", "cookies-*", "web data*", "local state",
    "known_hosts",
)


def deny_reason(path: str) -> str | None:
    """Why a path may never be returned, or None. Checked on the path as given and on its realpath."""
    parts = [p for p in re.split(r"[\\/]+", path) if p]
    for part in parts[:-1]:
        low = part.lower()
        if low in _DENY_DIRS or any(fnmatch.fnmatchcase(low, g) for g in _DENY_DIR_GLOBS):
            return "a folder that holds keys, credentials, browser data or git internals"
    last = parts[-1].lower() if parts else ""
    if last in _DENY_DIRS or any(fnmatch.fnmatchcase(last, g) for g in _DENY_FILE_GLOBS):
        return "a file name that looks like a key, token, credential or cookie store"
    return None


def _within(path: str, root: str) -> bool:
    try:
        return os.path.commonpath([path, root]) == root
    except ValueError:
        return False


def _has_prefix(parts: tuple, folder: str) -> bool:
    want = tuple(x.lower() for x in folder.strip("/").split("/") if x)
    return bool(want) and tuple(p.lower() for p in parts[:len(want)]) == want   # APFS ignores case


# ------------------------------------------------------------------ takeover parsers (shared, not copied)
_PROBE: dict | None = None
_WINDOW: dict = {}      # realpath -> lines the hooked readers return instead of reading the file
_PROBE_NAMES = ("_parse_claude_jsonl", "_parse_agy_conversation", "_parse_codex_rollout",
                "_extract_codex_msg_text", "_load_agy_db_index", "_load_codex_index", "_iso_from_any",
                "_head_lines", "_tail_lines", "_peek_unread_inbox", "_git_summary", "_find_matching_handoffs",
                "CARD_RE", "home")


def _key(path: Any) -> str:
    return os.path.realpath(str(path))


def _load_probe() -> dict:
    """tools/takeover.py keeps its session parsers inside _UNIVERSAL_PROBE_PY, the script it ships to
    each host: they cannot be imported by name. Running that same source here, with a request that
    selects no mode, gives their functions without a copy. Two things are changed in the namespace:
    the line readers (a window of lines can be fed in, so a session is not limited to its tail) and
    the three helpers that read other sessions' mailboxes or run git (stubbed: nothing of them is
    returned)."""
    from tools import takeover
    saved = sys.argv
    sys.argv = ["takeover-probe", base64.urlsafe_b64encode(b'{"mode": "library"}').decode("ascii")]
    ns: dict = {"__name__": "takeover_probe"}
    try:
        exec(compile(takeover._UNIVERSAL_PROBE_PY, "<takeover-probe>", "exec"), ns)  # noqa: S102
    except Exception as e:  # noqa: BLE001
        raise MacReadError("probe", f"tools/takeover.py probe did not load: {type(e).__name__}") from None
    finally:
        sys.argv = saved
    missing = [n for n in _PROBE_NAMES if n not in ns]
    if missing:
        raise MacReadError("probe", "tools/takeover.py changed: missing " + ", ".join(missing))
    real_head, real_tail = ns["_head_lines"], ns["_tail_lines"]

    def head(path, max_bytes=24576):
        return [] if _key(path) in _WINDOW else real_head(path, max_bytes)

    def tail(path, max_bytes=262144):
        win = _WINDOW.get(_key(path))
        return win if win is not None else real_tail(path, max_bytes)

    ns.update(_head_lines=head, _tail_lines=tail, _peek_unread_inbox=lambda *a, **k: [],
              _git_summary=lambda *a, **k: {}, _find_matching_handoffs=lambda *a, **k: [])
    return ns


def probe() -> dict:
    global _PROBE
    if _PROBE is None:
        _PROBE = _load_probe()
    return _PROBE


def reset_probe() -> None:
    """Forget the loaded namespace (it captured HOME); tests call this after changing HOME."""
    global _PROBE
    _PROBE = None


# ------------------------------------------------------------------ sessions: find, name, lane
def _stat(path: Path | None) -> os.stat_result | None:
    try:
        return os.stat(path) if path else None
    except OSError:
        return None


def _rec(app: str, sid: str, path: Path, st: os.stat_result, meta: dict) -> dict:
    return {"app": app, "id": sid, "path": str(path), "mtime": st.st_mtime, "bytes": st.st_size, "meta": meta}


def candidates(ns: dict, apps: tuple = APPS, since: float | None = None) -> list:
    """Every session transcript on this Mac, newest first. Only files that really sit under their app's
    folder count (a symlink pointing elsewhere is skipped)."""
    home = Path(ns["home"])
    out: list = []

    def keep(path: Path, root: Path) -> os.stat_result | None:
        return _stat(path) if _within(_key(path), _key(root)) else None

    if "claude" in apps:
        root = home / ".claude" / "projects"
        for f in root.glob("*/*.jsonl"):
            st = keep(f, root)
            if st:
                out.append(_rec("claude", f.stem, f, st, {}))
    if "agy" in apps:
        bases = [home / ".gemini" / "antigravity", home / ".gemini" / "antigravity-cli"]
        index = ns["_load_agy_db_index"]()
        names = list(index)
        for base in bases:
            if (base / "brain").is_dir():
                names += [d.name for d in (base / "brain").iterdir() if d.is_dir() and len(d.name) == 36]
        for cid in dict.fromkeys(names):
            meta = index.get(cid) or {}
            order = ([Path(meta["base_dir"])] if meta.get("base_dir") else []) + bases
            brain = next((b / "brain" / cid for b in order if (b / "brain" / cid).is_dir()), None)
            tr = brain / ".system_generated" / "logs" / "transcript.jsonl" if brain else None
            st = keep(tr, brain.parent) if tr else None
            if st:
                out.append(_rec("agy", cid, tr, st, meta or {"base_dir": str(brain.parent.parent)}))
    if "codex" in apps:
        root = home / ".codex" / "sessions"
        index = ns["_load_codex_index"]()
        by_id: dict = {}
        if root.is_dir():
            for rf in root.rglob("rollout-*.jsonl"):
                m = _UUID_RE.search(rf.name)
                if m:
                    by_id.setdefault(m.group(0), rf)
        for tid in dict.fromkeys(list(index) + list(by_id)):
            meta = index.get(tid) or {}
            rp = Path(meta["rollout_path"]) if meta.get("rollout_path") else None
            st = keep(rp, root) if rp else None
            if not st:
                rp = by_id.get(tid)
                st = keep(rp, root) if rp else None
            if st:
                out.append(_rec("codex", tid, rp, st, meta))
    if since:
        out = [r for r in out if r["mtime"] >= since]
    out.sort(key=lambda r: r["mtime"], reverse=True)
    return out


def _parse(ns: dict, rec: dict, detailed: bool, max_turns: int = 400) -> dict | None:
    ns["max_turns"] = max_turns
    try:
        if rec["app"] == "claude":
            return ns["_parse_claude_jsonl"](Path(rec["path"]), detailed=detailed)
        if rec["app"] == "agy":
            return ns["_parse_agy_conversation"](rec["id"], rec["meta"], detailed=detailed)
        return ns["_parse_codex_rollout"](rec["id"], rec["meta"], Path(rec["path"]), detailed=detailed)
    except Exception:  # noqa: BLE001 - one unreadable transcript must not end a listing
        return None


def _norm(text: str) -> str:
    return " " + re.sub(r"[^0-9a-z฀-๿]+", " ", str(text).lower()).strip() + " "


def _keyword_in(hay: str, word: str) -> bool:
    kw = _norm(word)
    return kw.strip() in hay if not kw.strip().isascii() else kw in hay


def session_lane(info: dict, policy: Policy) -> str:
    """cmo | coo | cto | cfo | cgo | unknown. The config words and tools/takeover.py's lane inference
    must agree on exactly one lane; none, or two, is unknown (the CTO's only). takeover's own fallback
    is "cto", so a "cto" answer from it is no evidence and adds nothing."""
    from tools.takeover import infer_takeover_lane
    hay = _norm(" ".join(str(info.get(k) or "") for k in ("title", "project", "role_label", "owner", "cwd")))
    hits = {lane for lane, words in policy.lanes.items() if any(_keyword_in(hay, w) for w in words)}
    inferred = infer_takeover_lane(info)
    if inferred != "cto":
        hits.add(inferred)
    return next(iter(hits)) if len(hits) == 1 else "unknown"


def _first_ts(ns: dict, rec: dict) -> str:
    for ln in ns["_head_lines"](Path(rec["path"]), 16384)[:40]:
        try:
            obj = json.loads(ln)
        except ValueError:
            continue
        for k in ("timestamp", "created_at"):
            if obj.get(k):
                iso = ns["_iso_from_any"](obj[k])[0]
                if iso:
                    return iso
    return ""


def _summary(ns: dict, rec: dict, info: dict, lane: str) -> dict:
    return {"app": rec["app"], "id": rec["id"], "title": info.get("title") or "", "lane": lane,
            "cwd": info.get("cwd") or "", "first_ts": _first_ts(ns, rec),
            "last_ts": info.get("last_ts") or "", "bytes": rec["bytes"]}


def locate(ns: dict, policy: Policy, caller: str, sid: str) -> tuple:
    """(rec, info, lane) of the one session whose id is, starts or ends with `sid`, if the caller's lane
    may see it. A session outside the lane answers exactly as a missing one."""
    if not isinstance(sid, str) or not _ID_RE.fullmatch(sid):
        raise MacReadError("bad_args", "id must be a session id (8-36 hex characters and dashes)")
    visible: list = []
    for rec in candidates(ns):
        if not (rec["id"] == sid or rec["id"].startswith(sid) or rec["id"].endswith(sid)):
            continue
        info = _parse(ns, rec, detailed=False)
        lane = session_lane(info, policy) if info else ""
        if info and lane in policy.can_see[caller]:
            visible.append((rec, info, lane))     # only the caller's own lane is counted: no oracle on the rest
    exact = [v for v in visible if v[0]["id"] == sid]
    if exact:
        return exact[0]
    if len(visible) > 1:
        raise MacReadError("ambiguous_id", f"{len(visible)} sessions match; give more of the id")
    if not visible:
        raise MacReadError("not_found", "no such session in your lane")
    return visible[0]


# ------------------------------------------------------------------ argument checks
def _caller(policy: Policy, args: dict) -> str:
    lane = str(args.get("lane") or "").strip().lower()
    if not lane:
        raise MacReadError("bad_args", "lane is required (the Console sets it from the caller's token)")
    if lane not in policy.can_see:
        raise MacReadError("lane_not_allowed", f"lane {lane!r} may not read the Mac")
    return lane


def _int(args: dict, key: str, default: int, lo: int, hi: int) -> int:
    val = args.get(key, default)
    if isinstance(val, bool) or not isinstance(val, int) or not lo <= val <= hi:
        raise MacReadError("bad_args", f"{key} must be an integer {lo}..{hi}")
    return val


def parse_since(val: Any) -> float | None:
    if val in (None, ""):
        return None
    s = str(val).strip()
    m = re.fullmatch(r"(\d{1,4})([hd])", s)
    if m:
        delta = timedelta(hours=int(m.group(1))) if m.group(2) == "h" else timedelta(days=int(m.group(1)))
        return (datetime.now(timezone.utc) - delta).timestamp()
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        raise MacReadError("bad_args", "since must be an ISO date/time or like 6h, 3d") from None
    return (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).timestamp()


# ------------------------------------------------------------------ verbs
def sessions_list(policy: Policy, args: dict) -> dict:
    caller = _caller(policy, args)
    app = args.get("app")
    if app not in (None, "", *APPS):
        raise MacReadError("bad_args", "app must be claude, agy or codex")
    limit = _int(args, "limit", LIST_DEFAULT, 1, LIST_MAX)
    since = parse_since(args.get("since"))
    ns = probe()
    out: list = []
    for a in ((app,) if app else APPS):
        seen = 0
        for rec in candidates(ns, (a,), since)[:policy.scan_cap]:
            info = _parse(ns, rec, detailed=False)
            if not info:
                continue
            lane = session_lane(info, policy)
            if lane not in policy.can_see[caller]:
                continue
            if since and (ns["_iso_from_any"](info.get("last_ts"))[1] or rec["mtime"]) < since:
                continue
            out.append(_summary(ns, rec, info, lane))
            seen += 1
            if seen >= limit:
                break
    out.sort(key=lambda s: s["last_ts"], reverse=True)
    return {"sessions": out[:limit], "count": min(len(out), limit)}


_SYSTEM_REMINDER = re.compile(r"<system-reminder>.*?</system-reminder>", re.S)


def _norm_turn(t: dict) -> dict | None:
    text = _SYSTEM_REMINDER.sub("", str(t.get("text") or "")).strip()
    if not text:
        return None
    if len(text) > TURN_CHARS:
        text = text[:TURN_CHARS] + f" …[+{len(text) - TURN_CHARS} chars]"
    return {"ts": t.get("ts") or "", "role": t.get("role") or "unknown", "text": text}


def _parse_window(ns: dict, rec: dict, lines: list) -> list:
    """The parsers' own turns for just these lines of the transcript."""
    key = _key(rec["path"])
    _WINDOW[key] = lines
    try:
        info = _parse(ns, rec, detailed=True, max_turns=10**9)
    finally:
        _WINDOW.pop(key, None)
    return [t for t in (_norm_turn(x) for x in (info or {}).get("recent_turns") or []) if t]


def _next_batch(fh) -> tuple:
    lines: list = []
    size = 0
    while len(lines) < BATCH_LINES and size < BATCH_BYTES:
        raw = fh.readline(LINE_MAX + 1)
        if not raw:
            return lines, True
        if len(raw) > LINE_MAX and not raw.endswith(b"\n"):      # a line this long is a tool dump: skip it
            while True:
                more = fh.readline(LINE_MAX)
                if not more or more.endswith(b"\n"):
                    break
            continue
        size += len(raw)
        text = raw.decode("utf-8", "replace").strip()
        if text:
            lines.append(text)
    return lines, False


def _parse_cursor(val: Any) -> tuple | None:
    if val in (None, ""):
        return None
    m = re.fullmatch(r"(\d{1,15}):(\d{1,9})", str(val))
    if not m:
        raise MacReadError("bad_args", "cursor must be the next_cursor of an earlier page")
    return int(m.group(1)), int(m.group(2))


def session_read(policy: Policy, args: dict) -> dict:
    caller = _caller(policy, args)
    offset = _int(args, "offset", 0, 0, 10**9)
    limit = _int(args, "limit", READ_DEFAULT, 1, READ_MAX)
    cursor = _parse_cursor(args.get("cursor"))
    ns = probe()
    rec, info, lane = locate(ns, policy, caller, args.get("id"))
    pos, idx = 0, 0
    if cursor and cursor[0] <= os.path.getsize(rec["path"]) and cursor[1] <= offset:
        pos, idx = cursor           # resume where an earlier page stopped, not from the top of the file
    page: list = []
    chars = 0
    more = False
    mark = (pos, idx)               # (byte, turn index) of the batch the next page will start in
    with open(rec["path"], "rb") as fh:
        fh.seek(pos)
        while not more:
            start = fh.tell()
            lines, eof = _next_batch(fh)
            batch_idx = idx
            for turn in _parse_window(ns, rec, lines):
                if idx >= offset:
                    if len(page) >= limit or (page and chars + len(turn["text"]) > PAGE_CHARS):
                        more = True
                        mark = (start, batch_idx)
                        break
                    page.append(turn)
                    chars += len(turn["text"])
                idx += 1
            if eof:
                break
    out = {"id": rec["id"], "app": rec["app"], "title": info.get("title") or "", "lane": lane,
           "offset": offset, "turns": page, "next_offset": offset + len(page), "done": not more}
    if more:
        out["next_cursor"] = f"{mark[0]}:{mark[1]}"
    return out


_COMMIT_RES = (re.compile(r"\[[\w./-]+ ([0-9a-f]{7,12})\]"),
               re.compile(r"(?i)\b(?:commit|sha|cherry-picked|reverted?|merged)\b[^0-9a-f\n]{0,12}([0-9a-f]{7,40})\b"),
               re.compile(r"github\.com/[\w.-]+/[\w.-]+/commit/([0-9a-f]{7,40})"))
_PR_RES = (re.compile(r"github\.com/([\w.-]+/[\w.-]+)/pull/(\d+)"),
           re.compile(r"(?i)\b(?:PR|pull request)\s*#?(\d{1,6})\b"),
           re.compile(r"Merge pull request #(\d+)"))
_CARD_EXTRA = re.compile(r"\bQG?-[0-9]{8}-[0-9]{4}-[0-9a-f]{4}\b|\bRUN-[0-9]{8}-[0-9]{4}-[0-9a-f]{4}\b")


def _uniq(items) -> list:
    return list(dict.fromkeys(items))[:DIGEST_ITEMS]


def session_digest(policy: Policy, args: dict) -> dict:
    """What a session was asked and did, from the last ~600 KB of its transcript (what tools/takeover.py
    reads) and its first request. Older turns: session.read."""
    caller = _caller(policy, args)
    since = parse_since(args.get("since"))
    ns = probe()
    rec, info, lane = locate(ns, policy, caller, args.get("id"))
    det = _parse(ns, rec, detailed=True) or {}
    turns = [t for t in (_norm_turn(x) for x in det.get("recent_turns") or []) if t]
    if since:
        turns = [t for t in turns if (ns["_iso_from_any"](t["ts"])[1] or since) >= since]
    with open(rec["path"], "rb") as fh:
        head, _ = _next_batch(fh)
    first = next((t for t in _parse_window(ns, rec, head[:200]) if t["role"] == "user"), None)
    text = "\n".join(t["text"] for t in turns)
    prs = [f"{m.group(1)}#{m.group(2)}" for m in _PR_RES[0].finditer(text)]
    prs += [f"#{n}" for pat in _PR_RES[1:] for n in pat.findall(text)]
    commits = [sha for pat in _COMMIT_RES for sha in pat.findall(text) if any(c.isdigit() for c in sha)]
    users = [t for t in turns if t["role"] == "user"][-DIGEST_USER:]
    assistants = [t for t in turns if t["role"] == "assistant"][-DIGEST_ASSISTANT:]
    return {
        "id": rec["id"], "app": rec["app"], "title": info.get("title") or "", "lane": lane,
        "cwd": info.get("cwd") or "", "last_ts": info.get("last_ts") or "",
        "quota_stopped": bool(det.get("quota_stopped")), "turns_in_window": len(turns),
        "first_request": first,
        "user_requests": [{"ts": t["ts"], "text": t["text"][:700]} for t in users],
        "assistant_last": [{"ts": t["ts"], "text": t["text"][:1500]} for t in assistants],
        "files_touched": [p for p in (det.get("edited_files") or []) if not deny_reason(p)],
        "cards": _uniq(_CARD_EXTRA.findall(text) + list(det.get("cards") or [])),
        "commits": _uniq(commits), "prs": _uniq(prs),
        "window": "last ~600 KB of the transcript; session.read pages the rest",
    }


def file_read(policy: Policy, args: dict) -> dict:
    caller = _caller(policy, args)
    path = args.get("path")
    if not isinstance(path, str) or not path or "\x00" in path or len(path) > 4096:
        raise MacReadError("bad_args", "path must be a non-empty absolute path")
    offset = _int(args, "offset", 0, 0, 2**40)
    limit = _int(args, "limit", FILE_DEFAULT, 1, FILE_MAX)
    given = os.path.expanduser(path)
    if not os.path.isabs(given):
        raise MacReadError("bad_args", "path must be absolute")
    for p in (os.path.normpath(given), os.path.realpath(given)):      # as written, and where it really goes
        why = deny_reason(p)
        if why:
            raise MacReadError("denied", f"refused: {why}")
    real = os.path.realpath(given)
    hq, brain = (os.path.realpath(os.path.expanduser(r)) for r in (policy.hq_root, policy.brain_root))
    if _within(real, brain):
        parts = Path(os.path.relpath(real, brain)).parts
        if not parts or not _UUID_RE.fullmatch(parts[0]):
            raise MacReadError("denied", "refused: not inside one conversation's folder")
        locate(probe(), policy, caller, parts[0])           # the conversation must be in the caller's lane
    elif _within(real, hq):
        parts = Path(os.path.relpath(real, hq)).parts
        allowed = list(policy.files.get("all", [])) + list(policy.files.get(caller, []))
        if not any(_has_prefix(parts, f) for f in allowed) or any(
                _has_prefix(parts, h) for h in policy.files.get("hide", [])):
            raise MacReadError("denied", "refused: outside the folders your lane may read")
    else:
        raise MacReadError("denied", "refused: resolves outside the allowed folders (symlinks are followed)")
    try:
        fd = os.open(real, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    except OSError as e:
        raise MacReadError("not_found", f"cannot open: {e.strerror}") from None
    with os.fdopen(fd, "rb") as fh:
        st = os.fstat(fh.fileno())
        if not stat.S_ISREG(st.st_mode):
            raise MacReadError("denied", "refused: not a regular file")
        start = offset
        if offset:                       # begin on a line start, so a secret is never cut at the top of a page
            back = max(0, offset - ALIGN_BYTES)
            fh.seek(back)
            nl = fh.read(offset - back).rfind(b"\n")
            start = back + nl + 1 if nl >= 0 else (0 if back == 0 else offset)
        fh.seek(start)
        data = fh.read(max(limit, offset - start + 1) if start < offset else limit)
        if data and not data.endswith(b"\n") and start + len(data) < st.st_size:
            tail = fh.read(ALIGN_BYTES)  # ... and end on a line end, for the same reason
            nl = tail.find(b"\n")
            data += tail[:nl + 1] if nl >= 0 else tail
    if b"\x00" in data[:4096]:
        raise MacReadError("denied", "refused: binary file")
    end = start + len(data)
    return {"path": real, "size": st.st_size, "offset": start, "next_offset": end, "eof": end >= st.st_size,
            "text": data.decode("utf-8", "replace")}


def _run(argv: list) -> str:
    try:
        return subprocess.run(argv, capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def _process_names() -> list:
    """Names of running processes, never their arguments (those can hold secrets)."""
    return [os.path.basename(ln.strip()) for ln in _run(["ps", "-A", "-o", "comm="]).splitlines() if ln.strip()]


def _memory() -> dict:
    try:
        info = {k: int(v.split()[0]) * 1024 for k, v in
                (ln.split(":", 1) for ln in Path("/proc/meminfo").read_text().splitlines())}
        return {"total_mb": info["MemTotal"] >> 20, "available_mb": info["MemAvailable"] >> 20}
    except (OSError, KeyError, ValueError):
        pass
    total = _run(["sysctl", "-n", "hw.memsize"]).strip()
    vm = _run(["vm_stat"])
    page = re.search(r"page size of (\d+) bytes", vm)
    free = sum(int(m.group(1)) for m in re.finditer(r"Pages (?:free|inactive|speculative):\s+(\d+)", vm))
    if total.isdigit() and page:
        return {"total_mb": int(total) >> 20, "available_mb": (free * int(page.group(1))) >> 20}
    return {}


def _uptime_s() -> int | None:
    try:
        return int(float(Path("/proc/uptime").read_text().split()[0]))
    except (OSError, ValueError, IndexError):
        pass
    m = re.search(r"sec = (\d+)", _run(["sysctl", "-n", "kern.boottime"]))
    return int(datetime.now(timezone.utc).timestamp()) - int(m.group(1)) if m else None


def status(policy: Policy, args: dict) -> dict:
    names = _process_names()
    kinds = {"claude": lambda n: n.lower().startswith("claude"),
             "agy": lambda n: n.lower() == "agy" or "antigravity" in n.lower(),
             "codex": lambda n: n.lower().startswith("codex")}
    counts = {k: sum(1 for n in names if fn(n)) for k, fn in kinds.items()}
    named: dict = {}
    for n in names:
        if any(fn(n) for fn in kinds.values()):
            named[n] = named.get(n, 0) + 1
    root = os.path.realpath(os.path.expanduser(policy.hq_root))
    disk = shutil.disk_usage(root if os.path.isdir(root) else "/")
    try:
        load = [round(x, 2) for x in os.getloadavg()]
    except OSError:
        load = []
    return {"uptime_s": _uptime_s(), "load": load, "cpus": os.cpu_count(), "memory": _memory(),
            "disk": {"total_gb": disk.total >> 30, "free_gb": disk.free >> 30,
                     "used_pct": round(100 * disk.used / disk.total, 1)},
            "processes": {**counts, "names": named}}


HANDLERS = {"sessions.list": sessions_list, "session.digest": session_digest, "session.read": session_read,
            "file.read": file_read, "status": status}


def run_local(verb: str, args: dict, policy: Policy | None = None) -> dict:
    """The `local` mode, as a function. Never raises; the answer is always redacted."""
    try:
        if verb not in HANDLERS:
            raise MacReadError("bad_args", f"unknown verb {verb!r}")
        if not isinstance(args, dict):
            raise MacReadError("bad_args", "args must be a JSON object")
        result = HANDLERS[verb](policy or load_policy(), args)
        return {"ok": True, "verb": verb, "result": redact_deep(result)}
    except MacReadError as e:
        return {"ok": False, "error": e.code, "message": redact(str(e))}
    except Exception as e:  # noqa: BLE001 - the type only: an exception's text can quote file content
        return {"ok": False, "error": "internal", "message": type(e).__name__}


# ------------------------------------------------------------------ client (Contabo)
def mac_read(verb: str, args: dict | None = None, *, timeout: float = HUB_TIMEOUT_S) -> dict:
    """POST /api/run/mac-read with the session's org token. The lane is never sent: the Console derives it
    from the X-Run-Session header (this session's <role>-<id>). Never raises; a refusal or hub error comes back as {"ok": false, "error"}."""
    args = dict(args or {})
    args.pop("lane", None)
    if verb not in VERBS:
        return {"ok": False, "error": f"unknown verb {verb!r}; one of {', '.join(VERBS)}"}
    from tools import ask_run
    try:
        session = ask_run.resolve_requester(None, None, None)["session"]   # the Console maps it to the lane
        out = ask_run._call("POST", HUB_PATH, body={"verb": verb, "args": args}, timeout=timeout,
                            headers={"X-Run-Session": session})
    except (ask_run.Refused, ask_run.HubError) as e:
        err = {"ok": False, "error": str(e)}
        if getattr(e, "status", None):
            err.update(status=e.status, transient=bool(getattr(e, "transient", False)))
        return redact_deep(err)
    if not isinstance(out, dict) or "ok" not in out:
        return {"ok": False, "error": "the hub answered something that is not a mac-read result"}
    return redact_deep(out)


def main(argv: list | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="mode", required=True)
    for mode in ("local", "client"):
        p = sub.add_parser(mode, help="runs on the Mac" if mode == "local" else "runs on Contabo")
        p.add_argument("verb", choices=VERBS)
        p.add_argument("--json", dest="args_json", default="{}", help="the verb's arguments as a JSON object")
    ns = ap.parse_args(argv)
    try:
        args = json.loads(ns.args_json)
    except ValueError:
        args = None
    if not isinstance(args, dict):
        out = {"ok": False, "error": "bad_args", "message": "--json must be a JSON object"}
    else:
        out = run_local(ns.verb, args) if ns.mode == "local" else mac_read(ns.verb, args)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    print(json.dumps(out, ensure_ascii=False))
    return 0 if out.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
