#!/usr/bin/env python3
"""Zero-model ACP server for a Contabo shadow tab backed by a remote Paseo room.

Order O-20261226-0104-10c5 (CEO Q-20261225-1758-de45).
Model groups (CEO 26 Dec ~03:00 TH): supports both the legacy fixed `--room` form
and the shared `--host <mac|winbox> --family <claude|codex|agy>` connector form.

Speaks newline-delimited JSON-RPC 2.0 (ACP) over stdio. Never spawns an AI model,
so it spends zero tokens. All traffic goes over lib.mesh (`shadow_send`,
`shadow_read`, and `shadow_set_model`), gated on the remote host by
config/shadow-rooms.yaml.

Usage:
    python3 scripts/paseo/shadow-acp.py --room <8-hex>
    python3 scripts/paseo/shadow-acp.py --host mac --family agy
"""
from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from lib import mesh  # noqa: E402

ROOM_RE = re.compile(r"[0-9a-f]{8}")
FAMILIES = ("claude", "codex", "agy")
HOSTS = ("mac", "winbox")
NONCE_EXTRACT_RE = re.compile(r"\[shadow-tab \| nonce:([A-Za-z0-9_-]{8,64})\]")
HISTORY_OPEN_RE = re.compile(r"<\s*chat-history-summary\b[^>]*>", re.IGNORECASE)
HISTORY_CLOSE_RE = re.compile(r"<\s*/\s*chat-history-summary\s*>", re.IGNORECASE)
MODELS_AFTER = "__models__"
EFFORT_ORDER = ("default", "low", "medium", "high", "xhigh", "max")

SHADOW_TABS_DIR = Path(ROOT) / "state" / "shadow-tab" / "tabs"
SHADOW_ROOMS_DIR = Path(ROOT) / "state" / "shadow-tab" / "rooms"
SHADOW_CONFIG_PATH = Path(ROOT) / "config" / "shadow-rooms.yaml"
DYNAMIC_SHADOW_ROOMS_PATH = Path(ROOT) / "state" / "shadow-tab" / "dynamic-rooms.json"
_SHADOW_ID_LINE_RE = re.compile(r"^\s*-\s*id:\s*['\"]?([0-9a-f]{8})['\"]?(?:\s+#.*|\s*)$")


def allowed_shadow_rooms(
    config_path: Path | None = None,
    dynamic_path: Path | None = None,
) -> frozenset[str]:
    """Read exact 8-hex room IDs from config/shadow-rooms.yaml UNION dynamic-rooms.json."""
    cpath = SHADOW_CONFIG_PATH if config_path is None else config_path
    dpath = DYNAMIC_SHADOW_ROOMS_PATH if dynamic_path is None else dynamic_path
    out: set[str] = set()
    try:
        lines = cpath.read_text(encoding="utf-8").splitlines()
    except OSError:
        lines = []
    for line in lines:
        m = _SHADOW_ID_LINE_RE.match(line)
        if m:
            out.add(m.group(1))
    try:
        dyn = json.loads(dpath.read_text(encoding="utf-8"))
        rows = dyn.get("rooms") if isinstance(dyn, dict) else None
        if isinstance(rows, list):
            for r in rows:
                rid = r.get("id") if isinstance(r, dict) else None
                if isinstance(rid, str) and ROOM_RE.fullmatch(rid):
                    out.add(rid)
    except (OSError, ValueError):
        pass
    return frozenset(out)


def _config_rooms_on(host: str) -> list[str]:
    """Room IDs in config/shadow-rooms.yaml whose own `host:` line names this host."""
    try:
        lines = SHADOW_CONFIG_PATH.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    out: list[str] = []
    rid = None
    for line in lines:
        m = _SHADOW_ID_LINE_RE.match(line)
        if m:
            rid = m.group(1)
        elif rid and re.fullmatch(rf"\s+host:\s*{re.escape(host)}\s*", line):
            out.append(rid)
            rid = None
    return out


POLL_FAST_S = 2.0
POLL_SLOW_S = 5.0
SLOW_AFTER_S = 120.0
MAX_WAIT_S = 1800.0
SEND_TIMEOUT_S = 40.0
READ_TIMEOUT_S = 30.0
SET_MODEL_TIMEOUT_S = 30.0
MAX_TEXT_CHARS = 8000
MAX_PAYLOAD_HEX = 49152  # 24,576 bytes UTF-8 (covers 8,000 Thai chars)

OFFLINE_SEND_MSG = "Mac ออฟไลน์หรือกำลังหลับอยู่ ส่งข้อความไม่ได้ (ยังไม่ส่งซ้ำ)"
OFFLINE_CATALOG_MSG = "Mac ออฟไลน์หรือกำลังหลับอยู่ ดึงรายชื่อโมเดลไม่ได้"
UNBOUND_TAB_MSG = "แท็ปนี้ยังไม่ได้ผูกกับห้องบน Mac ที่อนุญาต จึงไม่ส่งข้อความ"
AMBIGUOUS_SEND_MSG = "ส่งข้อความไปที่ Mac แล้วแต่ยืนยันการรับไม่ได้ กรุณาเช็คในห้องบน Mac ก่อนส่งซ้ำ (กำลังติดตามคำตอบต่อ)"
TOO_LONG_MSG = "ข้อความยาวเกินไป (เกิน 8,000 ตัวอักษร) จึงยังไม่ได้ส่ง กรุณาแบ่งส่งเป็นส่วนๆ"
READ_RETRY_MSG = "ติดต่อ Mac ชั่วคราวไม่ได้ กำลังลองอ่านคำตอบต่อ (ไม่ส่งข้อความซ้ำ)"
STILL_WORKING_MSG = "ห้องบน Mac ยังทำงานอยู่ (รอครบ 30 นาทีแล้ว หยุดติดตามในแท็ปนี้ก่อน สามารถเปิดดูต่อได้)"
PERMISSION_WAIT_MSG = "ห้องบน Mac ค้างรอปุ่ม Allow อยู่ จะตอบต่อเมื่อปลดแล้ว"
MEDIA_REFUSED_MSG = "แท็ปเงายังไม่รองรับการส่งรูปภาพหรือไฟล์ จึงยังไม่ได้ส่งข้อความนี้"
CANCEL_MSG = "หยุดติดตามคำตอบในแท็ปนี้แล้ว (ไม่ได้หยุดห้องบน Mac)"
REFUSED_MODE_MSG = "shadow tab has no AI model or mode"
REFUSED_CONFIG_MSG = "unsupported config option for shadow tab"

MAC_OLD_MSG = "Mac ยังไม่ได้อัปเดต แท็ปนี้จึงยังใช้ไม่ได้"
SEND_REFUSED_MSG = "Mac ไม่รับข้อความนี้ เช็กห้องบน Mac ก่อนส่งใหม่"
HISTORY_FAIL_MSG = "อ่านประวัติจากห้องบน Mac ไม่ได้ตอนนี้"


def _host_label(host: str) -> str:
    return "Winbox" if host == "winbox" else "Mac"


def _for_host(msg: str, host: str) -> str:
    return msg.replace("Mac", _host_label(host)) if host == "winbox" else msg


def _short_error(err: str, fallback: str, host: str = "mac") -> str:
    """One short line for the tab; the raw error goes to stderr only."""
    print(f"shadow-acp: {err}", file=sys.stderr, flush=True)
    return _for_host(MAC_OLD_MSG if "unknown verb" in err else fallback, host)


def encode_payload(text: str, nonce: str) -> str:
    """Encode shadow_send payload as lowercase hex UTF-8 JSON."""
    raw = json.dumps({"text": text, "nonce": nonce}, ensure_ascii=False).encode("utf-8")
    return raw.hex()


def _message_has_nonce(msg: dict[str, Any], nonce: str) -> bool:
    if msg.get("nonce") == nonce:
        return True
    text = str(msg.get("text") or "")
    m = NONCE_EXTRACT_RE.search(text)
    return bool(m and m.group(1) == nonce)


def strip_chat_history(text: str) -> str:
    """Remove Paseo <chat-history-summary> replay blocks.

    Fail closed: if an opening <chat-history-summary> tag has no closing tag,
    drop everything from the opening tag to the end of the text.
    """
    out = text
    while True:
        open_m = HISTORY_OPEN_RE.search(out)
        if not open_m:
            return out
        close_m = HISTORY_CLOSE_RE.search(out, open_m.end())
        if not close_m:
            # Unclosed replay tag: fail closed and drop the remainder.
            return out[:open_m.start()]
        out = out[:open_m.start()] + out[close_m.end():]


def _extract_prompt_text(prompt: Any) -> tuple[str | None, bool]:
    """Return (joined_text, has_unsupported_content).

    If any block is not plain text (image, audio, file, resource, etc.), return
    (None, True) so the caller refuses the whole prompt without sending text alone.
    Any <chat-history-summary> replay block is stripped (fail closed if unclosed).
    """
    if isinstance(prompt, str):
        return strip_chat_history(prompt).strip(), False
    if not isinstance(prompt, list):
        return "", False
    parts: list[str] = []
    for block in prompt:
        if isinstance(block, str):
            cleaned = strip_chat_history(block).strip()
            if cleaned:
                parts.append(cleaned)
        elif isinstance(block, dict):
            if block.get("type") != "text":
                return None, True
            text = block.get("text")
            if isinstance(text, str):
                cleaned = strip_chat_history(text).strip()
                if cleaned:
                    parts.append(cleaned)
        else:
            return None, True
    return "\n".join(parts).strip(), False


def _default_transport_for(host: str) -> Callable[..., dict[str, Any]]:
    def _send(verb: str, *args: str, timeout: float) -> dict[str, Any]:
        return mesh.dispatch(host, verb, *args, timeout=timeout)
    return _send


def _build_config_options(
    models: list[dict[str, Any]],
    current_model: str | None,
    current_effort: str | None,
) -> list[dict[str, Any]]:
    """Build ACP configOptions selects (category 'model' and 'thought_level')."""
    model_opts = [
        {"value": str(m["id"]), "name": str(m.get("name") or m["id"])}
        for m in models
        if isinstance(m, dict) and isinstance(m.get("id"), str) and m["id"]
    ]
    selected_model = current_model if any(o["value"] == current_model for o in model_opts) else (
        model_opts[0]["value"] if model_opts else ""
    )
    selected_entry = next((m for m in models if isinstance(m, dict) and m.get("id") == selected_model), None)
    raw_efforts = selected_entry.get("thinking_options") if isinstance(selected_entry, dict) else []
    efforts = [str(e) for e in raw_efforts if isinstance(e, str) and e in EFFORT_ORDER]
    if "default" not in efforts:
        efforts = ["default", *efforts]
    selected_effort = current_effort if current_effort in efforts else "default"
    thought_opts = [{"value": e, "name": e} for e in efforts]
    options: list[dict[str, Any]] = []
    if model_opts:
        options.append({
            "id": "model",
            "category": "model",
            "name": "Model",
            "type": "select",
            "currentValue": selected_model,
            "options": model_opts,
        })
        options.append({
            "id": "thought_level",
            "category": "thought_level",
            "name": "Thinking",
            "type": "select",
            "currentValue": selected_effort,
            "options": thought_opts,
        })
    return options


def resolve_tab_room(
    host: str,
    cwd: str | None = None,
    *,
    tabs_dir: Path = SHADOW_TABS_DIR,
    rooms_dir: Path = SHADOW_ROOMS_DIR,
    config_path: Path = SHADOW_CONFIG_PATH,
    agent_id: str | None = None,
) -> str | None:
    """Resolve the allowed 8-hex room ID bound to this tab, never from prompts.

    1. Binding file state/shadow-tab/tabs/<PASEO_AGENT_ID>.json with {"host", "room_id"}.
    2. Fallback: `cwd` matching state/shadow-tab/rooms/<8-hex>.
    Every resolved ID must also appear in config/shadow-rooms.yaml.
    """
    allowed = allowed_shadow_rooms(config_path)
    if not allowed:
        return None
    aid = agent_id if agent_id is not None else os.environ.get("PASEO_AGENT_ID", "")
    if aid and re.fullmatch(r"[A-Za-z0-9_-]{1,80}", aid):
        binding_path = tabs_dir / f"{aid}.json"
        try:
            data = json.loads(binding_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = None
        if isinstance(data, dict):
            bound_host = data.get("host")
            bound_room = data.get("room_id")
            if (
                bound_host == host
                and isinstance(bound_room, str)
                and ROOM_RE.fullmatch(bound_room)
                and bound_room in allowed
            ):
                return bound_room
    if cwd:
        try:
            cwd_path = Path(cwd).resolve()
            rooms_root = rooms_dir.resolve()
            if cwd_path.parent == rooms_root and ROOM_RE.fullmatch(cwd_path.name) and cwd_path.name in allowed:
                bpath = cwd_path / "binding.json"
                if bpath.is_file():
                    try:
                        bdata = json.loads(bpath.read_text(encoding="utf-8"))
                    except (OSError, ValueError):
                        bdata = None
                    if isinstance(bdata, dict) and bdata.get("host") == host and bdata.get("room_id") == cwd_path.name:
                        if aid and re.fullmatch(r"[A-Za-z0-9_-]{1,80}", aid):
                            tabs_dir.mkdir(parents=True, exist_ok=True)
                            tpath = tabs_dir / f"{aid}.json"
                            if not tpath.is_file():
                                tmp = tpath.with_suffix(".tmp")
                                fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
                                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                                    json.dump(bdata, fh, ensure_ascii=False, indent=2)
                                    fh.write("\n")
                                os.replace(tmp, tpath)
                        return cwd_path.name
                return cwd_path.name
        except OSError:
            pass
    return None


class ShadowACP:
    """Testable zero-model ACP server for legacy fixed-room or shared model-group tabs."""

    def __init__(
        self,
        room_id: str | None = None,
        *,
        host: str = "mac",
        family: str | None = None,
        transport: Callable[..., dict[str, Any]] | None = None,
        emit: Callable[[dict[str, Any]], None] | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] | None = None,
        poll_fast_s: float = POLL_FAST_S,
        poll_slow_s: float = POLL_SLOW_S,
        slow_after_s: float = SLOW_AFTER_S,
        max_wait_s: float = MAX_WAIT_S,
        nonce_fn: Callable[[], str] | None = None,
        tabs_dir: Path = SHADOW_TABS_DIR,
        rooms_dir: Path = SHADOW_ROOMS_DIR,
        agent_id: str | None = None,
        on_nonce_seen: Callable[[str, str], None] | None = None,
    ) -> None:
        if host not in HOSTS:
            raise ValueError(f"invalid host {host!r}: expected one of {HOSTS}")
        if family is not None and family not in FAMILIES:
            raise ValueError(f"invalid family {family!r}: expected one of {FAMILIES}")
        if room_id is not None and not ROOM_RE.fullmatch(room_id):
            raise ValueError(f"invalid room id {room_id!r}: expected 8 lowercase hex chars")
        if room_id is None and family is None:
            raise ValueError("either room_id or family must be provided")
        self.room_id = room_id
        self.host = host
        self.family = family
        self.transport = transport or _default_transport_for(host)
        self._emit = emit or (lambda _msg: None)
        self.clock = clock
        self._sleep_fn = sleep
        self.poll_fast_s = poll_fast_s
        self.poll_slow_s = poll_slow_s
        self.slow_after_s = slow_after_s
        self.max_wait_s = max_wait_s
        self._nonce_fn = nonce_fn or (lambda: secrets.token_hex(8))
        self._tabs_dir = tabs_dir
        self._rooms_dir = rooms_dir
        self._agent_id = agent_id
        self._on_nonce_seen = on_nonce_seen
        self._sessions: dict[str, dict[str, Any]] = {}
        self._lock = threading.Lock()

    def _get_session(self, session_id: str) -> dict[str, Any]:
        with self._lock:
            sess = self._sessions.get(session_id)
            if sess is None:
                sess = {
                    "room_id": self.room_id,
                    "cursor": "0",
                    "cancel": threading.Event(),
                    "models": [],
                    "current_model": None,
                    "current_effort": "default",
                }
                self._sessions[session_id] = sess
            return sess

    def _bind_room(self, sess: dict[str, Any], params: dict[str, Any]) -> str | None:
        if self.room_id is not None:
            sess["room_id"] = self.room_id
            return self.room_id
        cwd = params.get("cwd") if isinstance(params.get("cwd"), str) else None
        resolved = resolve_tab_room(
            self.host,
            cwd,
            tabs_dir=self._tabs_dir,
            rooms_dir=self._rooms_dir,
            agent_id=self._agent_id,
        )
        sess["room_id"] = resolved
        return resolved

    def _emit_text(self, session_id: str, text: str, *, role: str = "assistant") -> None:
        kind = "agent_message_chunk" if role == "assistant" else "user_message_chunk"
        self._emit({
            "jsonrpc": "2.0",
            "method": "session/update",
            "params": {
                "sessionId": session_id,
                "update": {
                    "sessionUpdate": kind,
                    "content": {"type": "text", "text": text},
                },
            },
        })

    def _poll_interval(self, elapsed_s: float) -> float:
        return self.poll_slow_s if elapsed_s >= self.slow_after_s else self.poll_fast_s

    def _wait(self, cancel: threading.Event, seconds: float) -> bool:
        """Sleep up to `seconds`, returning True if cancelled."""
        if self._sleep_fn is not None:
            self._sleep_fn(seconds)
            return cancel.is_set()
        return cancel.wait(timeout=seconds)

    def _msg(self, text: str) -> str:
        return _for_host(text, self.host)

    def _catalog_rooms(self) -> list[str]:
        """Allowed rooms on this host that have a tab, newest first. Only their model list is read."""
        allowed, found = allowed_shadow_rooms(), []
        try:
            files = sorted(self._tabs_dir.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
        except OSError:
            return []
        for p in files:
            try:
                rec = json.loads(p.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            rid = rec.get("room_id") if isinstance(rec, dict) and rec.get("host") == self.host else None
            if isinstance(rid, str) and rid in allowed and rid not in found:
                found.append(rid)
        # The Mac's fixed rooms have no tab file, so without them its model list was always empty.
        found += [rid for rid in _config_rooms_on(self.host) if rid in allowed and rid not in found]
        return found[:2]

    def _fetch_catalog(self, sess: dict[str, Any], room_id: str) -> tuple[list[dict[str, Any]] | None, dict[str, Any] | None]:
        """Read live model catalog for self.family without modifying the remote room.

        Returns (config_options, jsonrpc_error). On remote offline/failure, returns
        (None, {"code": -32001, "message": ...}) instead of an empty list.
        """
        assert self.family is not None
        try:
            res = self.transport("shadow_read", room_id, MODELS_AFTER, timeout=READ_TIMEOUT_S)
        except mesh.MeshUnreachable:
            return None, {"code": -32001, "message": self._msg(OFFLINE_CATALOG_MSG)}
        if not res.get("ok"):
            err = str(res.get("error") or "unknown error")
            return None, {"code": -32001, "message": _short_error(err, OFFLINE_CATALOG_MSG, self.host)}
        data = res.get("result") or {}
        all_models = data.get("models") if isinstance(data.get("models"), dict) else {}
        family_models = all_models.get(self.family)
        if not isinstance(family_models, list):
            family_models = []
        current = data.get("current") if isinstance(data.get("current"), dict) else {}
        sess["models"] = family_models
        if current.get("family") == self.family and isinstance(current.get("model"), str):
            sess["current_model"] = current["model"]
            sess["current_effort"] = str(current.get("effort") or "default")
        elif family_models:
            sess["current_model"] = str(family_models[0].get("id") or "")
            sess["current_effort"] = "default"
        else:
            sess["current_model"] = None
            sess["current_effort"] = "default"
        options = _build_config_options(family_models, sess["current_model"], sess["current_effort"])
        return options, None

    def _sync_history(self, session_id: str, room_id: str, *, emit_messages: bool) -> None:
        sess = self._get_session(session_id)
        try:
            res = self.transport("shadow_read", room_id, "0", timeout=READ_TIMEOUT_S)
        except mesh.MeshUnreachable:
            if emit_messages:
                self._emit_text(session_id, self._msg(OFFLINE_SEND_MSG))
            return
        if not res.get("ok"):
            if emit_messages:
                err = str(res.get("error") or "unknown error")
                self._emit_text(session_id, _short_error(err, HISTORY_FAIL_MSG, self.host))
            return
        data = res.get("result") or {}
        if emit_messages:
            for msg in data.get("messages") or []:
                if not isinstance(msg, dict):
                    continue
                body = str(msg.get("text") or "").strip()
                if body:
                    role = "user" if msg.get("role") == "user" else "assistant"
                    self._emit_text(session_id, body, role=role)
        cursor = data.get("cursor")
        if isinstance(cursor, str) and cursor:
            sess["cursor"] = cursor
        elif isinstance(cursor, int) and cursor >= 0:
            sess["cursor"] = str(cursor)

    def handle_cancel(self, session_id: str) -> None:
        """Cancel ONLY the tab's local polling wait. Never contacts the Mac."""
        with self._lock:
            sess = self._sessions.get(session_id)
        if sess is not None:
            sess["cancel"].set()

    def handle_set_config_option(self, session_id: str, params: dict[str, Any]) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        """Handle explicit user selection of model or thought_level in shared mode."""
        if self.family is None:
            return None, {"code": -32602, "message": REFUSED_MODE_MSG}
        sess = self._get_session(session_id)
        room_id = sess.get("room_id") or self._bind_room(sess, params)
        if not room_id:
            return None, {"code": -32602, "message": self._msg(UNBOUND_TAB_MSG)}

        config_id = params.get("configId")
        value = params.get("value")
        if config_id not in ("model", "thought_level") or not isinstance(value, str) or not value:
            return None, {"code": -32602, "message": REFUSED_CONFIG_MSG}

        models = sess.get("models") or []
        if config_id == "model":
            entry = next((m for m in models if isinstance(m, dict) and m.get("id") == value), None)
            if entry is None:
                return None, {"code": -32602, "message": f"model not available for {self.family}"}
            target_model = value
            raw_efforts = entry.get("thinking_options") or []
            allowed_efforts = ["default", *[e for e in raw_efforts if isinstance(e, str) and e in EFFORT_ORDER]]
            target_effort = sess.get("current_effort") if sess.get("current_effort") in allowed_efforts else "default"
        else:
            target_model = sess.get("current_model")
            if not isinstance(target_model, str) or not target_model:
                return None, {"code": -32602, "message": "no model selected"}
            entry = next((m for m in models if isinstance(m, dict) and m.get("id") == target_model), None)
            raw_efforts = entry.get("thinking_options") if isinstance(entry, dict) else []
            allowed_efforts = ["default", *[e for e in raw_efforts if isinstance(e, str) and e in EFFORT_ORDER]]
            if value not in allowed_efforts:
                return None, {"code": -32602, "message": f"effort {value!r} not offered for {target_model}"}
            target_effort = value

        try:
            res = self.transport(
                "shadow_set_model", room_id, self.family, target_model, target_effort,
                timeout=SET_MODEL_TIMEOUT_S,
            )
        except mesh.MeshUnreachable:
            return None, {"code": -32001, "message": self._msg(OFFLINE_SEND_MSG)}
        if not res.get("ok"):
            err = str(res.get("error") or "refused")
            return None, {"code": -32602, "message": _short_error(err, SEND_REFUSED_MSG, self.host)}

        sess["current_model"] = target_model
        sess["current_effort"] = target_effort
        return {"configOptions": _build_config_options(models, target_model, target_effort)}, None

    def handle_prompt(self, session_id: str, params: dict[str, Any]) -> dict[str, Any]:
        sess = self._get_session(session_id)
        cancel: threading.Event = sess["cancel"]
        cancel.clear()

        room_id = sess.get("room_id") or self._bind_room(sess, params)
        if not room_id:
            self._emit_text(session_id, self._msg(UNBOUND_TAB_MSG))
            return {"stopReason": "end_turn"}

        text, has_media = _extract_prompt_text(params.get("prompt"))
        if has_media:
            self._emit_text(session_id, MEDIA_REFUSED_MSG)
            return {"stopReason": "end_turn"}
        if not text:
            return {"stopReason": "end_turn"}

        if len(text) > MAX_TEXT_CHARS:
            self._emit_text(session_id, TOO_LONG_MSG)
            return {"stopReason": "end_turn"}

        nonce = self._nonce_fn()
        payload_hex = encode_payload(text, nonce)
        if len(payload_hex) > MAX_PAYLOAD_HEX:
            self._emit_text(session_id, TOO_LONG_MSG)
            return {"stopReason": "end_turn"}

        # Send EXACTLY ONCE. Never retry shadow_send.
        try:
            send_res = self.transport("shadow_send", room_id, payload_hex, timeout=SEND_TIMEOUT_S)
        except mesh.MeshConnectFailed:
            # Never connected: definitely not delivered.
            self._emit_text(session_id, self._msg(OFFLINE_SEND_MSG))
            return {"stopReason": "end_turn"}
        except mesh.MeshUnreachable:
            # Timed out or garbled reply after connecting: may have arrived.
            # Warn the user, NEVER resend, and keep polling for the nonce.
            self._emit_text(session_id, self._msg(AMBIGUOUS_SEND_MSG))
        else:
            if not send_res.get("ok"):
                err = str(send_res.get("error") or "refused")
                self._emit_text(session_id, _short_error(err, SEND_REFUSED_MSG, self.host))
                return {"stopReason": "end_turn"}

        start = self.clock()
        seen_nonce = False
        idle_after_nonce = 0
        read_drop_notified = False
        perm_notified = False
        cursor = str(sess.get("cursor") or "0")

        while True:
            if cancel.is_set():
                self._emit_text(session_id, self._msg(CANCEL_MSG))
                return {"stopReason": "cancelled"}

            elapsed = self.clock() - start
            if elapsed >= self.max_wait_s:
                self._emit_text(session_id, self._msg(STILL_WORKING_MSG))
                return {"stopReason": "end_turn"}

            try:
                res = self.transport("shadow_read", room_id, cursor, timeout=READ_TIMEOUT_S)
            except mesh.MeshUnreachable:
                if not read_drop_notified:
                    self._emit_text(session_id, self._msg(READ_RETRY_MSG))
                    read_drop_notified = True
                if self._wait(cancel, self._poll_interval(elapsed)):
                    self._emit_text(session_id, self._msg(CANCEL_MSG))
                    return {"stopReason": "cancelled"}
                continue

            if not res.get("ok"):
                if not read_drop_notified:
                    self._emit_text(session_id, self._msg(READ_RETRY_MSG))
                    read_drop_notified = True
                if self._wait(cancel, self._poll_interval(elapsed)):
                    self._emit_text(session_id, self._msg(CANCEL_MSG))
                    return {"stopReason": "cancelled"}
                continue

            read_drop_notified = False
            data = res.get("result") or {}
            messages = data.get("messages") or []
            got_new_text = False
            for msg in messages:
                if not isinstance(msg, dict):
                    continue
                if not seen_nonce and _message_has_nonce(msg, nonce):
                    seen_nonce = True
                    if self._on_nonce_seen is not None:
                        try:
                            self._on_nonce_seen(room_id, nonce)
                        except Exception:
                            pass
                if msg.get("role") == "assistant" and seen_nonce:
                    body = str(msg.get("text") or "").strip()
                    if body:
                        self._emit_text(session_id, body, role="assistant")
                        got_new_text = True

            new_cursor = data.get("cursor")
            if isinstance(new_cursor, str) and new_cursor:
                cursor = new_cursor
            elif isinstance(new_cursor, int) and new_cursor >= 0:
                cursor = str(new_cursor)
            sess["cursor"] = cursor

            waiting_perm = bool(data.get("waiting_permission"))
            if waiting_perm and not perm_notified:
                self._emit_text(session_id, self._msg(PERMISSION_WAIT_MSG))
                perm_notified = True
            elif not waiting_perm:
                perm_notified = False

            running = bool(data.get("running"))
            # Stop ONLY after our own message (nonce) has been seen AND two consecutive reads say not running with no new text.
            if seen_nonce and not running and not got_new_text:
                idle_after_nonce += 1
            else:
                idle_after_nonce = 0
            if seen_nonce and idle_after_nonce >= 2:
                return {"stopReason": "end_turn"}

            if self._wait(cancel, self._poll_interval(self.clock() - start)):
                self._emit_text(session_id, self._msg(CANCEL_MSG))
                return {"stopReason": "cancelled"}

    def handle_message(self, msg: dict[str, Any]) -> dict[str, Any] | None:
        method = msg.get("method")
        mid = msg.get("id")
        params = msg.get("params") if isinstance(msg.get("params"), dict) else {}

        if method == "initialize":
            return {
                "jsonrpc": "2.0",
                "id": mid,
                "result": {
                    "protocolVersion": 1,
                    "agentCapabilities": {"loadSession": True},
                    "agentInfo": {"name": "shadow-acp", "version": "0.2"},
                },
            }
        if method == "session/set_mode":
            return {
                "jsonrpc": "2.0",
                "id": mid,
                "error": {"code": -32602, "message": REFUSED_MODE_MSG},
            }
        if method == "session/set_config_option":
            sid = str(params.get("sessionId") or "")
            result, err = self.handle_set_config_option(sid, params)
            if err is not None:
                return {"jsonrpc": "2.0", "id": mid, "error": err}
            return {"jsonrpc": "2.0", "id": mid, "result": result}
        if method == "session/new":
            prefix = self.room_id or f"{self.host}-{self.family}"
            sid = f"shadow-{prefix}-{secrets.token_hex(4)}"
            sess = self._get_session(sid)
            room_id = self._bind_room(sess, params)
            result: dict[str, Any] = {"sessionId": sid}
            if self.family is not None:
                if room_id:
                    options, err = self._fetch_catalog(sess, room_id)
                    if err is not None:
                        return {"jsonrpc": "2.0", "id": mid, "error": err}
                    result["configOptions"] = options
                else:
                    # Unbound session/new: Paseo asks which models this group has (fetchCatalog, a cwd that is
                    # no room). An empty answer marks the group as broken and nobody can pick it, so the list
                    # comes from a room on that host. The session stays unbound: session/prompt,
                    # session/set_config_option and session/load still refuse it.
                    options = None
                    for rid in self._catalog_rooms():
                        options, _ = self._fetch_catalog(sess, rid)
                        if options:
                            break
                    result["configOptions"] = options or []
            # Reply with sessionId FIRST so the client can match the history updates that follow.
            self._emit({"jsonrpc": "2.0", "id": mid, "result": result})
            if room_id:
                self._sync_history(sid, room_id, emit_messages=True)
            return None
        if method == "session/load":
            sid = str(params.get("sessionId") or f"shadow-{self.room_id or self.family}")
            sess = self._get_session(sid)
            room_id = self._bind_room(sess, params)
            result = {"sessionId": sid}
            if self.family is not None:
                if not room_id:
                    return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32602, "message": self._msg(UNBOUND_TAB_MSG)}}
                options, err = self._fetch_catalog(sess, room_id)
                if err is not None:
                    return {"jsonrpc": "2.0", "id": mid, "error": err}
                result["configOptions"] = options
            # Paseo already keeps the tab's own history on load; sync cursor silently without duplicating.
            if room_id:
                self._sync_history(sid, room_id, emit_messages=False)
            return {"jsonrpc": "2.0", "id": mid, "result": result}
        if method == "session/cancel":
            sid = str(params.get("sessionId") or "")
            self.handle_cancel(sid)
            return None
        if method == "session/prompt":
            sid = str(params.get("sessionId") or f"shadow-{self.room_id or self.family}")
            result = self.handle_prompt(sid, params)
            return {"jsonrpc": "2.0", "id": mid, "result": result}
        if mid is not None:
            return {
                "jsonrpc": "2.0",
                "id": mid,
                "error": {"code": -32601, "message": f"method not supported: {method}"},
            }
        return None


def serve(*, room_id: str | None = None, host: str = "mac", family: str | None = None) -> int:
    write_lock = threading.Lock()

    def emit(obj: dict[str, Any]) -> None:
        line = json.dumps(obj, ensure_ascii=False) + "\n"
        with write_lock:
            sys.stdout.write(line)
            sys.stdout.flush()

    server = ShadowACP(room_id, host=host, family=family, emit=emit)
    for raw in sys.stdin:
        raw = raw.strip()
        if not raw:
            continue
        try:
            msg = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(msg, dict):
            continue
        method = msg.get("method")
        if method == "session/prompt":
            def _run(m: dict[str, Any] = msg) -> None:
                reply = server.handle_message(m)
                if reply is not None:
                    emit(reply)
            threading.Thread(target=_run, daemon=True).start()
        else:
            reply = server.handle_message(msg)
            if reply is not None:
                emit(reply)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Zero-model ACP server for a Contabo shadow tab")
    parser.add_argument("--room", help="Legacy pinned 8-hex Mac room ID")
    parser.add_argument("--host", default="mac", choices=HOSTS, help="Remote host for shared model-group connector")
    parser.add_argument("--family", choices=FAMILIES, help="Provider family for shared model-group connector")
    args = parser.parse_args(argv)
    if args.room:
        if args.family:
            print("shadow-acp: use either --room or --host/--family, not both", file=sys.stderr)
            return 2
        if not ROOM_RE.fullmatch(args.room):
            print(f"shadow-acp: invalid --room {args.room!r}", file=sys.stderr)
            return 2
        return serve(room_id=args.room, host=args.host)
    if not args.family:
        print("shadow-acp: either --room or --family is required", file=sys.stderr)
        return 2
    return serve(host=args.host, family=args.family)


if __name__ == "__main__":
    sys.exit(main())
