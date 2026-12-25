#!/usr/bin/env python3
"""Zero-model ACP server for a Contabo shadow tab backed by one fixed Mac room.

Order O-20261226-0104-10c5 (CEO Q-20261225-1758-de45).
Speaks newline-delimited JSON-RPC 2.0 (ACP) over stdio. Never spawns an AI model,
so it spends zero tokens. All traffic goes to the Mac over lib.mesh (`shadow_send`
and `shadow_read`), gated on the Mac by config/shadow-rooms.yaml.

Usage:
    python3 scripts/paseo/shadow-acp.py --room 578274eb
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
from typing import Any, Callable

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from lib import mesh  # noqa: E402

ROOM_RE = re.compile(r"[0-9a-f]{8}")
NONCE_EXTRACT_RE = re.compile(r"\[shadow-tab \| nonce:([A-Za-z0-9_-]{8,64})\]")

POLL_FAST_S = 2.0
POLL_SLOW_S = 5.0
SLOW_AFTER_S = 120.0
MAX_WAIT_S = 1800.0
SEND_TIMEOUT_S = 40.0
READ_TIMEOUT_S = 30.0
MAX_TEXT_CHARS = 8000
MAX_PAYLOAD_HEX = 49152  # 24,576 bytes UTF-8 (covers 8,000 Thai chars)

OFFLINE_SEND_MSG = "Mac ออฟไลน์หรือกำลังหลับอยู่ ส่งข้อความไม่ได้ (ยังไม่ส่งซ้ำ)"
AMBIGUOUS_SEND_MSG = "ส่งข้อความไปที่ Mac แล้วแต่ยืนยันการรับไม่ได้ กรุณาเช็คในห้องบน Mac ก่อนส่งซ้ำ (กำลังติดตามคำตอบต่อ)"
TOO_LONG_MSG = "ข้อความยาวเกินไป (เกิน 8,000 ตัวอักษร) จึงยังไม่ได้ส่ง กรุณาแบ่งส่งเป็นส่วนๆ"
READ_RETRY_MSG = "ติดต่อ Mac ชั่วคราวไม่ได้ กำลังลองอ่านคำตอบต่อ (ไม่ส่งข้อความซ้ำ)"
STILL_WORKING_MSG = "ห้องบน Mac ยังทำงานอยู่ (รอครบ 30 นาทีแล้ว หยุดติดตามในแท็ปนี้ก่อน สามารถเปิดดูต่อได้)"
PERMISSION_WAIT_MSG = "ห้องบน Mac ค้างรอปุ่ม Allow อยู่ จะตอบต่อเมื่อปลดแล้ว"
MEDIA_REFUSED_MSG = "แท็ปเงายังไม่รองรับการส่งรูปภาพหรือไฟล์ จึงยังไม่ได้ส่งข้อความนี้"
CANCEL_MSG = "หยุดติดตามคำตอบในแท็ปนี้แล้ว (ไม่ได้หยุดห้องบน Mac)"
REFUSED_MODE_MSG = "shadow tab has no AI model or mode"

MAC_OLD_MSG = "Mac ยังไม่ได้อัปเดต แท็ปนี้จึงยังใช้ไม่ได้"
SEND_REFUSED_MSG = "Mac ไม่รับข้อความนี้ เช็กห้องบน Mac ก่อนส่งใหม่"
HISTORY_FAIL_MSG = "อ่านประวัติจากห้องบน Mac ไม่ได้ตอนนี้"


def _short_error(err: str, fallback: str) -> str:
    """One short line for the tab; the raw error goes to stderr only."""
    print(f"shadow-acp: {err}", file=sys.stderr, flush=True)
    return MAC_OLD_MSG if "unknown verb" in err else fallback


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


def _extract_prompt_text(prompt: Any) -> tuple[str | None, bool]:
    """Return (joined_text, has_unsupported_content).

    If any block is not plain text (image, audio, file, resource, etc.), return
    (None, True) so the caller refuses the whole prompt without sending text alone.
    """
    if isinstance(prompt, str):
        return prompt.strip(), False
    if not isinstance(prompt, list):
        return "", False
    parts: list[str] = []
    for block in prompt:
        if isinstance(block, str):
            parts.append(block)
        elif isinstance(block, dict):
            if block.get("type") != "text":
                return None, True
            text = block.get("text")
            if isinstance(text, str):
                parts.append(text)
        else:
            return None, True
    return "\n".join(p for p in parts if p).strip(), False


def _default_transport(verb: str, *args: str, timeout: float) -> dict[str, Any]:
    return mesh.dispatch("mac", verb, *args, timeout=timeout)


class ShadowACP:
    """Testable zero-model ACP server pinned to one Mac room."""

    def __init__(
        self,
        room_id: str,
        *,
        transport: Callable[..., dict[str, Any]] = _default_transport,
        emit: Callable[[dict[str, Any]], None] | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] | None = None,
        poll_fast_s: float = POLL_FAST_S,
        poll_slow_s: float = POLL_SLOW_S,
        slow_after_s: float = SLOW_AFTER_S,
        max_wait_s: float = MAX_WAIT_S,
        nonce_fn: Callable[[], str] | None = None,
    ) -> None:
        if not ROOM_RE.fullmatch(room_id):
            raise ValueError(f"invalid room id {room_id!r}: expected 8 lowercase hex chars")
        self.room_id = room_id
        self.transport = transport
        self._emit = emit or (lambda _msg: None)
        self.clock = clock
        self._sleep_fn = sleep
        self.poll_fast_s = poll_fast_s
        self.poll_slow_s = poll_slow_s
        self.slow_after_s = slow_after_s
        self.max_wait_s = max_wait_s
        self._nonce_fn = nonce_fn or (lambda: secrets.token_hex(8))
        self._sessions: dict[str, dict[str, Any]] = {}
        self._lock = threading.Lock()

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

    def _get_session(self, session_id: str) -> dict[str, Any]:
        with self._lock:
            sess = self._sessions.get(session_id)
            if sess is None:
                sess = {"cursor": "0", "cancel": threading.Event()}
                self._sessions[session_id] = sess
            return sess

    def _sync_history(self, session_id: str, *, emit_messages: bool) -> None:
        sess = self._get_session(session_id)
        try:
            res = self.transport("shadow_read", self.room_id, "0", timeout=READ_TIMEOUT_S)
        except mesh.MeshUnreachable:
            if emit_messages:
                self._emit_text(session_id, OFFLINE_SEND_MSG)
            return
        if not res.get("ok"):
            if emit_messages:
                err = str(res.get("error") or "unknown error")
                self._emit_text(session_id, _short_error(err, HISTORY_FAIL_MSG))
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

    def handle_prompt(self, session_id: str, params: dict[str, Any]) -> dict[str, Any]:
        sess = self._get_session(session_id)
        cancel: threading.Event = sess["cancel"]
        cancel.clear()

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
            send_res = self.transport("shadow_send", self.room_id, payload_hex, timeout=SEND_TIMEOUT_S)
        except mesh.MeshConnectFailed:
            # Never connected: definitely not delivered.
            self._emit_text(session_id, OFFLINE_SEND_MSG)
            return {"stopReason": "end_turn"}
        except mesh.MeshUnreachable:
            # Timed out or garbled reply after connecting: may have arrived.
            # Warn the user, NEVER resend, and keep polling for the nonce.
            self._emit_text(session_id, AMBIGUOUS_SEND_MSG)
        else:
            if not send_res.get("ok"):
                err = str(send_res.get("error") or "refused")
                self._emit_text(session_id, _short_error(err, SEND_REFUSED_MSG))
                return {"stopReason": "end_turn"}

        start = self.clock()
        seen_nonce = False
        idle_after_nonce = 0
        read_drop_notified = False
        perm_notified = False
        cursor = str(sess.get("cursor") or "0")

        while True:
            if cancel.is_set():
                self._emit_text(session_id, CANCEL_MSG)
                return {"stopReason": "cancelled"}

            elapsed = self.clock() - start
            if elapsed >= self.max_wait_s:
                self._emit_text(session_id, STILL_WORKING_MSG)
                return {"stopReason": "end_turn"}

            try:
                res = self.transport("shadow_read", self.room_id, cursor, timeout=READ_TIMEOUT_S)
            except mesh.MeshUnreachable:
                if not read_drop_notified:
                    self._emit_text(session_id, READ_RETRY_MSG)
                    read_drop_notified = True
                if self._wait(cancel, self._poll_interval(elapsed)):
                    self._emit_text(session_id, CANCEL_MSG)
                    return {"stopReason": "cancelled"}
                continue

            if not res.get("ok"):
                if not read_drop_notified:
                    self._emit_text(session_id, READ_RETRY_MSG)
                    read_drop_notified = True
                if self._wait(cancel, self._poll_interval(elapsed)):
                    self._emit_text(session_id, CANCEL_MSG)
                    return {"stopReason": "cancelled"}
                continue

            read_drop_notified = False
            data = res.get("result") or {}
            messages = data.get("messages") or []
            got_new_text = False
            for msg in messages:
                if not isinstance(msg, dict):
                    continue
                if _message_has_nonce(msg, nonce):
                    seen_nonce = True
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
                self._emit_text(session_id, PERMISSION_WAIT_MSG)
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
                self._emit_text(session_id, CANCEL_MSG)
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
                    "agentInfo": {"name": "shadow-acp", "version": "0.1"},
                },
            }
        if method in ("session/set_mode", "session/set_config_option"):
            return {
                "jsonrpc": "2.0",
                "id": mid,
                "error": {"code": -32602, "message": REFUSED_MODE_MSG},
            }
        if method == "session/new":
            sid = f"shadow-{self.room_id}-{secrets.token_hex(4)}"
            self._get_session(sid)
            # Reply with sessionId FIRST so the client can match the history updates that follow.
            reply = {"jsonrpc": "2.0", "id": mid, "result": {"sessionId": sid}}
            self._emit(reply)
            self._sync_history(sid, emit_messages=True)
            return None
        if method == "session/load":
            sid = str(params.get("sessionId") or f"shadow-{self.room_id}")
            self._get_session(sid)
            # Paseo already keeps the tab's own history on load; sync cursor silently without duplicating.
            self._sync_history(sid, emit_messages=False)
            return {"jsonrpc": "2.0", "id": mid, "result": {"sessionId": sid}}
        if method == "session/cancel":
            sid = str(params.get("sessionId") or "")
            self.handle_cancel(sid)
            return None
        if method == "session/prompt":
            sid = str(params.get("sessionId") or f"shadow-{self.room_id}")
            result = self.handle_prompt(sid, params)
            return {"jsonrpc": "2.0", "id": mid, "result": result}
        if mid is not None:
            return {
                "jsonrpc": "2.0",
                "id": mid,
                "error": {"code": -32601, "message": f"method not supported: {method}"},
            }
        return None


def serve(room_id: str) -> int:
    write_lock = threading.Lock()

    def emit(obj: dict[str, Any]) -> None:
        line = json.dumps(obj, ensure_ascii=False) + "\n"
        with write_lock:
            sys.stdout.write(line)
            sys.stdout.flush()

    server = ShadowACP(room_id, emit=emit)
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
    parser.add_argument("--room", required=True, help="Pinned 8-hex Mac room ID (e.g. 578274eb)")
    args = parser.parse_args(argv)
    if not ROOM_RE.fullmatch(args.room):
        print(f"shadow-acp: invalid --room {args.room!r}", file=sys.stderr)
        return 2
    return serve(args.room)


if __name__ == "__main__":
    sys.exit(main())
