#!/usr/bin/env python3
"""Unified SomPong Family Gate across Claude, AGY, and Codex (#118).

Enforces the exact same per-turn safety contract as `SomPong/hooks/family_gate.py`
backed by `sompong-inbox` (`/v1/turn` over `/var/lib/sompong-inbox/inbox.sock`):
  - Active ONLY for the COS (`sompong` unix user, `SOMPONG_COO_SESSION=1`).
    Every other org session (`cto`, `cmo`, `cgo`, `cfo`, `project_head`, `project_manager`)
    remains 100% locked out of SomPong chats/memory/media by `tools/agy_permit.py` & `box.sh`.
  - Fail-closed: missing turn record, unreadable/mid-prompt `<channel>` tag, unknown event_id,
    or unreachable `sompong-inbox` all classify as a family turn and deny non-family actions.
  - Also serves as an argument-aware stdio MCP proxy (`cos_family_gate.py mcp-proxy <server> -- <cmd>...`)
    so Codex (whose `mcpServer/elicitation/request` omits tool arguments) and AGY both enforce
    argument-level checks (`event_id`, `platform`, `target`, `media_paths`) before any MCP server runs.

stdlib only; holds zero secrets.
"""
from __future__ import annotations

import http.client
import importlib
import json
import os
from pathlib import Path
import re
import signal
import socket
import subprocess
import sys
import threading
from typing import Any, Callable
import urllib.parse
import uuid

HERE = Path(__file__).resolve().parent
CORE_ROOT = Path(str(HERE.parent.parent).replace("\\", "/").split("/worktrees/")[0])
HQ_ROOT = CORE_ROOT.parents[1]
DEFAULT_SOMPONG_DIR = Path(os.environ.get("SOMPONG_DIR") or (HQ_ROOT / "Projects" / "MoonieX" / "SomPong"))
DEFAULT_INBOX_SOCK = "/var/lib/sompong-inbox/inbox.sock"

CHANNEL_TAG_RE = re.compile(r'<channel\s+source="sompong"([^>]*)>', re.IGNORECASE)
EVENT_ID_ATTR_RE = re.compile(r'\bevent_id="([A-Za-z0-9_.:@=+\-]{1,128})"')
_INTERNAL_WAKE_LINE_RE = re.compile(r"^\[New message from [A-Za-z0-9_ #().:-]{1,80}\]$")
_PASEO_META_TAG_RE = re.compile(r"^<paseo-message\b[^<>]*/>$", re.IGNORECASE)
_MAILBOX_HEADER_RE = re.compile(
    r"^## Mailbox — \d+ letter\(s\) (?:delivered \(drained; each arrives once\)|, marked read\b)"
)
_MAILBOX_ITEM_FOOT_RE = re.compile(r"^\s+\([A-Za-z0-9_.:?-]+ · [0-9T:Z+\-]{0,32}\)$")
_RUN_INBOX_WAKE_HEAD_RE = re.compile(
    r"^\[RUN-INBOX / MAILBOX WAKE for AGY session `([a-z][a-z_]*-[A-Za-z0-9_-]{1,64})`\]$"
)
_RUN_INBOX_WAKE_SUB_RE = re.compile(
    r"^\d+ new letter\(s\) arrived and were drained from `state/inbox/([a-z][a-z_]*-[A-Za-z0-9_-]{1,64})/`:$"
)

ALWAYS_OK = frozenset({
    "WebSearch", "WebFetch", "ToolSearch", "TodoWrite",
    "search_web", "read_url_content",
})
PATH_TOOLS = frozenset({"Read", "Grep", "Glob"})
SOMPONG_OK = frozenset({"mcp__sompong__ask_ceo", "mcp__sompong__media"})
LUNGNOTE_OK = frozenset({
    "mcp__lungnote__search_notes",
    "mcp__lungnote__read_note",
    "mcp__lungnote__list_recent",
    "mcp__lungnote__list_todos",
    "mcp__lungnote__add_todo",
})
MAIL_TOOL_RE = re.compile(r"^mcp__(gmail__|[A-Za-z0-9_-]+?__(mail|draft)_)")
SENSITIVE_NAME_RE = re.compile(
    r"(^|/)(\.env(?!\.(example|sample|template)$)[^/]*|[^/]*\.env|\.netrc|id_[a-z0-9]+"
    r"|\.git-credentials|credentials[^/]*|[^/]*oauth-token[^/]*|auth\.json|rclone\.conf)$",
    re.IGNORECASE,
)


def is_cos_session(environ: dict[str, str] | None = None) -> bool:
    env = os.environ if environ is None else environ
    return env.get("SOMPONG_COO_SESSION") == "1" and env.get("ORG_COS_UNIFIED_GATE") == "1"


def turn_cache_file(environ: dict[str, str] | None = None) -> Path:
    env = os.environ if environ is None else environ
    override = (env.get("ORG_COO_TURN_FILE") or "").strip()
    if override:
        return Path(override)
    home = Path(env.get("HOME") or os.path.expanduser("~"))
    return home / ".cache" / "org-coo-turn.json"


def _sompong_root(environ: dict[str, str] | None = None) -> Path:
    env = os.environ if environ is None else environ
    raw = (env.get("SOMPONG_DIR") or "").strip()
    return Path(raw) if raw else DEFAULT_SOMPONG_DIR


def _sensitive_prefixes(environ: dict[str, str] | None = None) -> tuple[str, ...]:
    env = os.environ if environ is None else environ
    sp = _sompong_root(env)
    home = env.get("HOME") or os.path.expanduser("~")
    return (
        "/etc/sompong",
        "/etc/mooniex",
        "/etc/infisical",
        "/etc/shadow",
        "/root",
        "/proc",
        "/sys",
        str(HQ_ROOT / "Projects" / "MoonieX" / "ClaudeFlow"),
        os.path.join(home, ".claude"),
        os.path.join(home, ".codex"),
        os.path.join(home, ".gemini"),
        str(sp / "state"),
        str(sp / "work" / "memory" / "private"),
        str(sp / "work" / "media" / "mail"),
    )


class _UnixHTTPConnection(http.client.HTTPConnection):
    def __init__(self, sock_path: str, timeout: float = 8.0) -> None:
        super().__init__("localhost", timeout=timeout)
        self._sock_path = sock_path

    def connect(self) -> None:
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(self.timeout)
        try:
            s.connect(self._sock_path)
        except OSError:
            s.close()
            raise
        self.sock = s


def inbox_json(
    method: str,
    path: str,
    body: dict[str, Any] | None = None,
    *,
    sock_path: str | None = None,
    environ: dict[str, str] | None = None,
    timeout: float = 8.0,
) -> dict[str, Any]:
    env = os.environ if environ is None else environ
    sock = sock_path or env.get("SOMPONG_INBOX_SOCKET") or DEFAULT_INBOX_SOCK
    conn = _UnixHTTPConnection(sock, timeout=timeout)
    try:
        raw = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
        headers = {"Content-Type": "application/json"} if raw is not None else {}
        conn.request(method, path, body=raw, headers=headers)
        resp = conn.getresponse()
        data = json.loads(resp.read().decode("utf-8") or "{}")
        return data if isinstance(data, dict) else {"ok": False}
    finally:
        conn.close()


def extract_event_ids(prompt: str) -> tuple[list[str], bool, bool]:
    """Exact parity with `SomPong/hooks/family_gate.py`."""
    ids: list[str] = []
    for m in CHANNEL_TAG_RE.finditer(prompt):
        found = EVENT_ID_ATTR_RE.search(m.group(1))
        if found:
            ids.append(found.group(1))
    has_channel = "<channel" in prompt.lower()
    unreadable = len(CHANNEL_TAG_RE.findall(prompt)) != len(ids) or (has_channel and not ids)
    if has_channel and not CHANNEL_TAG_RE.match(prompt.lstrip()):
        unreadable = True
    return ids, has_channel, unreadable


def is_pure_internal_org_wake(fresh_texts: list[str]) -> bool:
    """Strictly detect pure internal Paseo/mailbox org wakes (never free-form chat or `<channel>`).

    Fail-closed: returns False if `fresh_texts` is empty, contains any non-string item,
    contains `<channel` anywhere (case-insensitive), has non-empty/unreadable `extract_event_ids`,
    or contains arbitrary lines outside internal wake markers/wrappers.
    """
    if not isinstance(fresh_texts, list) or not fresh_texts:
        return False
    non_empty: list[str] = []
    for item in fresh_texts:
        if not isinstance(item, str):
            return False
        if "<channel" in item.lower():
            return False
        if item.strip():
            non_empty.append(item)
    if not non_empty:
        return False
    joined = "\n".join(non_empty)
    ids, has_channel, unreadable = extract_event_ids(joined)
    if has_channel or unreadable or ids:
        return False

    saw_wake = False
    for chunk in non_empty:
        lines = [ln.rstrip("\r") for ln in chunk.splitlines()]
        trimmed = [ln for ln in lines if ln.strip()]
        if not trimmed:
            continue
        if _MAILBOX_HEADER_RE.match(trimmed[0].strip()):
            # Strip optional PreInvocation mailbox header block; if wake lines
            # follow the last mailbox footer in the same chunk, validate strictly.
            last_foot = -1
            for idx, ln in enumerate(trimmed):
                if _MAILBOX_ITEM_FOOT_RE.match(ln):
                    last_foot = idx
            if last_foot != -1 and last_foot + 1 < len(trimmed):
                tail = trimmed[last_foot + 1:]
                for ln in tail:
                    s = ln.strip()
                    if _INTERNAL_WAKE_LINE_RE.fullmatch(s):
                        saw_wake = True
                    elif _PASEO_META_TAG_RE.fullmatch(s):
                        continue
                    else:
                        return False
            continue
        m_head = _RUN_INBOX_WAKE_HEAD_RE.fullmatch(trimmed[0].strip()) if len(trimmed) >= 2 else None
        m_sub = _RUN_INBOX_WAKE_SUB_RE.fullmatch(trimmed[1].strip()) if m_head else None
        if m_head and m_sub and m_head.group(1) == m_sub.group(1):
            saw_wake = True
            continue
        for ln in trimmed:
            s = ln.strip()
            if _INTERNAL_WAKE_LINE_RE.fullmatch(s):
                saw_wake = True
            elif _PASEO_META_TAG_RE.fullmatch(s):
                continue
            else:
                return False
    return saw_wake


def write_turn_cache(
    session_id: str,
    prompt_id: str,
    *,
    internal_wake: bool = False,
    cache_path: Path | None = None,
    environ: dict[str, str] | None = None,
) -> None:
    target = cache_path or turn_cache_file(environ)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.{os.getpid()}.tmp")
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    payload: dict[str, Any] = {"session_id": session_id, "prompt_id": prompt_id}
    if internal_wake:
        payload["internal_wake"] = True
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(payload, fh)
    os.replace(tmp, target)


def read_turn_cache_meta(
    *, cache_path: Path | None = None, environ: dict[str, str] | None = None
) -> tuple[str, str, bool] | None:
    target = cache_path or turn_cache_file(environ)
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
        sid = str(data.get("session_id") or "").strip()
        pid = str(data.get("prompt_id") or "").strip()
        is_wake = data.get("internal_wake") is True
        return (sid, pid, is_wake) if (sid and pid) else None
    except (OSError, ValueError, AttributeError):
        return None


def read_turn_cache(*, cache_path: Path | None = None, environ: dict[str, str] | None = None) -> tuple[str, str] | None:
    meta = read_turn_cache_meta(cache_path=cache_path, environ=environ)
    return (meta[0], meta[1]) if meta is not None else None


def _iter_strings(value: Any):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for k, v in value.items():
            if isinstance(k, str):
                yield k
            yield from _iter_strings(v)
    elif isinstance(value, list):
        for v in value:
            yield from _iter_strings(v)


def _has_channel_tag(value: Any) -> bool:
    return any("<channel" in s.lower() for s in _iter_strings(value))


def prompt_block_texts(items: Any) -> list[str]:
    """Return only `text` strings from ACP/Codex prompt blocks.

    Fail closed: if any non-`text` field (or key, or non-text block) contains
    `<channel` (case-insensitive), prepend a non-leading sentinel so
    `extract_event_ids()` marks the turn `unreadable` (`family=True`).
    """
    if isinstance(items, str):
        return [items]
    if not isinstance(items, list):
        return ["hidden <channel"] if _has_channel_tag(items) else []
    texts: list[str] = []
    hidden_channel = False
    for item in items:
        if isinstance(item, str):
            texts.append(item)
            continue
        if isinstance(item, dict):
            item_type = item.get("type")
            has_text = isinstance(item.get("text"), str) and item_type in (None, "text", "input_text")
            for k, v in item.items():
                if isinstance(k, str) and "<channel" in k.lower():
                    hidden_channel = True
                if k == "text" and has_text:
                    continue
                if _has_channel_tag(v):
                    hidden_channel = True
            if has_text:
                texts.append(item["text"])
            continue
        if _has_channel_tag(item):
            hidden_channel = True
    if hidden_channel:
        return ["hidden <channel", *texts]
    return texts


def record_cos_turn(
    session_id: str,
    fresh_texts: list[str],
    *,
    request_fn: Callable[..., dict[str, Any]] | None = None,
    cache_path: Path | None = None,
    environ: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Classify & record an incoming Paseo -> AGY/Codex turn in `sompong-inbox` (`/v1/turn`)."""
    joined = "\n".join(t for t in fresh_texts if isinstance(t, str) and t.strip())
    ids, has_channel, unreadable = extract_event_ids(joined)
    if unreadable:
        ids = [*ids, "?unreadable"]
    internal_wake = is_pure_internal_org_wake(fresh_texts)
    prompt_id = uuid.uuid4().hex
    write_turn_cache(session_id, prompt_id, internal_wake=internal_wake, cache_path=cache_path, environ=environ)

    caller = request_fn or (lambda m, p, b=None: inbox_json(m, p, b, environ=environ))
    try:
        caller("POST", "/v1/turn", {
            "session_id": session_id,
            "prompt_id": prompt_id,
            "event_ids": ids,
            "has_channel": has_channel,
        })
        qs = urllib.parse.urlencode({"session_id": session_id, "prompt_id": prompt_id})
        info = caller("GET", f"/v1/turn?{qs}", None)
        if isinstance(info, dict) and info.get("ok"):
            return info
    except Exception as exc:  # noqa: BLE001 -- fail closed on any inbox error
        print(f"cos-family-gate: inbox /v1/turn failed: {type(exc).__name__}", file=sys.stderr)
    return {"ok": False, "family": True, "known": False, "events": [], "carry": []}


def path_class(path: str, cwd: str, *, environ: dict[str, str] | None = None) -> str | None:
    """'inside' when `path` is inside a sensitive location, 'contains' when ancestor of one, else None."""
    sp = _sompong_root(environ)
    p = os.path.expanduser(path or "")
    if not os.path.isabs(p):
        p = os.path.join(cwd or str(sp), p)
    p = os.path.realpath(p)
    if SENSITIVE_NAME_RE.search(path or "") or SENSITIVE_NAME_RE.search(p):
        return "inside"
    contains = False
    for prefix in _sensitive_prefixes(environ):
        base = os.path.realpath(prefix)
        if p == base or p.startswith(base + os.sep):
            return "inside"
        if p == os.sep or base.startswith(p.rstrip(os.sep) + os.sep):
            contains = True
    return "contains" if contains else None


def _paths_of(tool_name: str, tool_input: dict[str, Any], cwd: str, environ: dict[str, str] | None = None) -> list[str]:
    sp = _sompong_root(environ)
    if tool_name == "Read":
        return [str(tool_input.get("file_path") or "")]
    return [str(tool_input.get("path") or cwd or str(sp))]


def _media_paths_safe(tool_input: dict[str, Any], environ: dict[str, str] | None = None) -> bool:
    sp = _sompong_root(environ)
    default_media_cwd = str(sp / "work" / "media")
    for raw in tool_input.get("media_paths") or ():
        if not isinstance(raw, str) or not raw.strip():
            return False
        if path_class(raw, default_media_cwd, environ=environ) is not None:
            return False
    return True


def decide_family_deny(
    tool_name: str,
    tool_input: dict[str, Any],
    turn: dict[str, Any],
    cwd: str,
    *,
    environ: dict[str, str] | None = None,
) -> tuple[bool, str]:
    """Return `(allowed, deny_reason)` for one tool call in a FAMILY turn (fail-closed `mode='deny'`)."""
    events = list(turn.get("events") or ()) + list(turn.get("carry") or ())
    targets = {(e.get("platform"), e.get("target")) for e in events if isinstance(e, dict) and e.get("target")}
    event_ids = {e.get("event_id") for e in events if isinstance(e, dict) and e.get("event_id")}

    if tool_name == "mcp__sompong__ask_ceo":
        return True, ""
    if tool_name.startswith("mcp__sompong__partner_"):
        return False, "ข้อมูล partner XM/Exness ใช้ได้เฉพาะในเทิร์นของ CEO ห้ามใช้ในเทิร์นของครอบครัว"
    if MAIL_TOOL_RE.match(tool_name):
        return False, "เมลของ CEO ใช้ได้เฉพาะในเทิร์นของ CEO ห้ามใช้ในเทิร์นของครอบครัว"
    if tool_name in PATH_TOOLS:
        classes = [path_class(p, cwd, environ=environ) for p in _paths_of(tool_name, tool_input, cwd, environ=environ)]
        if "inside" in classes:
            return False, "ห้ามอ่านไฟล์นี้ในเทิร์นของครอบครัว (key, ฐานข้อมูลแชท, memory ส่วนตัว). ถ้าจำเป็น ให้ถาม CEO ด้วย ask_ceo"
        if "contains" not in classes:
            return True, ""
        return False, "family turn: ค้นหาไฟล์ครอบคลุมโฟลเดอร์ความลับไม่ได้ ระบุโฟลเดอร์ย่อยที่ปลอดภัย หรือถาม CEO ด้วย ask_ceo"
    if tool_name in ALWAYS_OK or tool_name in SOMPONG_OK or tool_name in LUNGNOTE_OK:
        return True, ""
    if tool_name in ("mcp__sompong__reply", "mcp__sompong__skip") and tool_input.get("event_id") in event_ids:
        if not _media_paths_safe(tool_input, environ=environ):
            return False, "ห้ามแนบไฟล์จากโฟลเดอร์ความลับในเทิร์นของครอบครัว"
        return True, ""
    if tool_name == "mcp__sompong__history" and any(t == tool_input.get("target") for _, t in targets):
        return True, ""
    if tool_name == "mcp__sompong__send" and (tool_input.get("platform"), tool_input.get("target")) in targets:
        if not _media_paths_safe(tool_input, environ=environ):
            return False, "ห้ามแนบไฟล์จากโฟลเดอร์ความลับในเทิร์นของครอบครัว"
        return True, ""

    why = "family turn: " + (
        "ยังไม่รู้ว่าเทิร์นนี้มาจากใคร" if not turn.get("known") else "การกระทำนี้ต้องให้ CEO อนุมัติก่อน"
    )
    return False, f"{why}. ห้ามทำเอง — ถาม CEO ด้วย ask_ceo แล้วรอคำตอบ"


def _lookup_turn_pair(
    sid: str,
    pid: str,
    *,
    request_fn: Callable[..., dict[str, Any]] | None = None,
    environ: dict[str, str] | None = None,
) -> dict[str, Any]:
    caller = request_fn or (lambda m, p, b=None: inbox_json(m, p, b, environ=environ))
    try:
        qs = urllib.parse.urlencode({"session_id": sid, "prompt_id": pid})
        info = caller("GET", f"/v1/turn?{qs}", None)
        if isinstance(info, dict) and info.get("ok"):
            return info
    except Exception:  # noqa: BLE001
        pass
    return {"ok": False, "family": True, "known": False, "events": [], "carry": []}


def lookup_current_turn(
    *,
    request_fn: Callable[..., dict[str, Any]] | None = None,
    cache_path: Path | None = None,
    environ: dict[str, str] | None = None,
) -> dict[str, Any]:
    pair = read_turn_cache(cache_path=cache_path, environ=environ)
    if pair is None:
        return {"ok": False, "family": True, "known": False, "events": [], "carry": []}
    return _lookup_turn_pair(pair[0], pair[1], request_fn=request_fn, environ=environ)


def check_cos_tool(
    claude_tool: str,
    tool_input: dict[str, Any],
    cwd: str,
    *,
    environ: dict[str, str] | None = None,
    request_fn: Callable[..., dict[str, Any]] | None = None,
    cache_path: Path | None = None,
) -> tuple[bool, str, bool]:
    """Return `(allowed, deny_reason, is_family_turn)` for `SOMPONG_COO_SESSION=1`."""
    env = os.environ if environ is None else environ
    if not is_cos_session(env):
        return True, "", False
    if claude_tool == "mcp__sompong__ask_ceo":
        return True, "", False
    meta = read_turn_cache_meta(cache_path=cache_path, environ=env)
    if meta is None:
        return (
            False,
            "family gate: ตรวจไม่ได้ว่าเทิร์นนี้มาจากใคร (inbox ไม่ตอบ). ใช้ ask_ceo ถ้าเรื่องสำคัญ",
            True,
        )
    sid, pid, is_internal_wake = meta
    info = _lookup_turn_pair(sid, pid, request_fn=request_fn, environ=env)
    if not info.get("ok"):
        return (
            False,
            "family gate: ตรวจไม่ได้ว่าเทิร์นนี้มาจากใคร (inbox ไม่ตอบ). ใช้ ask_ceo ถ้าเรื่องสำคัญ",
            True,
        )
    if not info.get("family"):
        return True, "", False
    # Exempt pure internal Paseo/mailbox wakes ONLY when inbox responded ok+known
    # with zero current-turn events (family=True came solely from 15m carry latch).
    if is_internal_wake and info.get("known") is True and not info.get("events"):
        return True, "", False
    ok, reason = decide_family_deny(claude_tool, tool_input, info, cwd, environ=env)
    return ok, reason, True


# --------------------------------------------------------------------------- Stdio MCP Proxy

def _read_mcp_message(stream) -> tuple[dict[str, Any] | None, str]:
    """Read one JSON-RPC message from `stream` ('lsp' Content-Length framing or 'line' NDJSON)."""
    first = stream.readline()
    if not first:
        return None, "eof"
    stripped = first.strip()
    if stripped.lower().startswith(b"content-length:"):
        length = int(stripped.split(b":", 1)[1].strip())
        while True:
            hdr = stream.readline()
            if not hdr or hdr in (b"\r\n", b"\n"):
                break
        body = stream.read(length)
        if not body:
            return None, "eof"
        return json.loads(body.decode("utf-8")), "lsp"
    while not stripped:
        first = stream.readline()
        if not first:
            return None, "eof"
        stripped = first.strip()
    return json.loads(stripped.decode("utf-8")), "line"


def _write_mcp_message(stream, obj: dict[str, Any], framing: str, lock: threading.Lock) -> None:
    raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
    with lock:
        if framing == "lsp":
            stream.write(f"Content-Length: {len(raw)}\r\n\r\n".encode("ascii") + raw)
        else:
            stream.write(raw + b"\n")
        stream.flush()


_AGY_PERMIT_MTIME_NS: dict[str, int] = {}


def _permit(mod):
    try:
        path = mod.__file__
        cur = os.stat(path).st_mtime_ns
        prev = _AGY_PERMIT_MTIME_NS.get(path)
        if prev is not None and cur != prev:
            importlib.reload(mod)
        _AGY_PERMIT_MTIME_NS[path] = cur
    except (OSError, TypeError, AttributeError):
        pass
    return mod


def run_mcp_proxy(server_name: str, cmd: list[str]) -> int:
    """Argument-enforcing stdio MCP proxy for AGY and Codex COS sessions."""
    sys.path.insert(0, str(HERE.parent.parent / "tools"))
    import agy_permit  # noqa: E402
    _permit(agy_permit)

    child = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    out_lock = threading.Lock()
    child_lock = threading.Lock()

    def _forward_sig(signum, _frame):
        try:
            child.send_signal(signum)
        except OSError:
            pass

    for sname in ("SIGTERM", "SIGINT", "SIGHUP"):
        sig = getattr(signal, sname, None)
        if sig is not None:
            signal.signal(sig, _forward_sig)

    def _pump_stdout() -> None:
        assert child.stdout is not None
        try:
            while True:
                msg, framing = _read_mcp_message(child.stdout)
                if msg is None:
                    break
                _write_mcp_message(sys.stdout.buffer, msg, framing, out_lock)
        except Exception:  # noqa: BLE001
            pass

    t = threading.Thread(target=_pump_stdout, daemon=True)
    t.start()

    assert child.stdin is not None
    try:
        while True:
            msg, framing = _read_mcp_message(sys.stdin.buffer)
            if msg is None:
                break
            if isinstance(msg, dict) and msg.get("method") == "tools/call" and "id" in msg:
                params = msg.get("params") if isinstance(msg.get("params"), dict) else {}
                tool = str(params.get("name") or "")
                arguments = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
                ok, reason, _is_fam = check_cos_tool(f"mcp__{server_name}__{tool}", arguments, os.getcwd())
                if ok:
                    permit = _permit(agy_permit)
                    if permit.switched_on():
                        why = permit.refusal(
                            "call_mcp_tool",
                            {"ServerName": server_name, "ToolName": tool, "Arguments": arguments},
                            os.getcwd(),
                            os.environ.get("CXO_ROLE", "coo"),
                        )
                        if why:
                            ok, reason = False, why
                if not ok:
                    err_reply = {
                        "jsonrpc": "2.0",
                        "id": msg["id"],
                        "result": {
                            "content": [{"type": "text", "text": reason}],
                            "isError": True,
                        },
                    }
                    _write_mcp_message(sys.stdout.buffer, err_reply, framing, out_lock)
                    continue
            _write_mcp_message(child.stdin, msg, framing, child_lock)
    except (OSError, ValueError):
        pass
    finally:
        try:
            child.stdin.close()
        except OSError:
            pass
    return child.wait()


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) >= 3 and args[0] == "mcp-proxy":
        server_name = args[1]
        if "--" not in args[2:]:
            print("usage: cos_family_gate.py mcp-proxy <server> -- <cmd> [args...]", file=sys.stderr)
            return 2
        cut = args.index("--", 2)
        cmd = args[cut + 1:]
        if not cmd:
            return 2
        return run_mcp_proxy(server_name, cmd)
    print("usage: cos_family_gate.py mcp-proxy <server> -- <cmd> [args...]", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
