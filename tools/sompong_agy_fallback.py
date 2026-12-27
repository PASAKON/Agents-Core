#!/usr/bin/env python3
"""SomPong Automatic Fallback Bridge -> Mac AGY COO Session (CEO 2026-11-29).

Architecture:
  - Primary brain remains the always-on Claude COS session (`tmux sompong` on Contabo).
  - Whenever Primary Claude COS is in fallback (hit Claude weekly quota limit, session down,
    or an inbound Telegram/LINE event in `/var/lib/sompong-inbox/inbox.db` waits unanswered
    past `FALLBACK_AFTER_S`), this bridge forwards the unanswered `<channel source="sompong">`
    event(s) over the Org Mesh (`send_to_agy.send`) to the live **COS (SomPong) Mac AGY
    Desktop App session** (`coo-agy-0a537a88`, UUID `0a537a88-e534-4d9e-972e-f422137717ab`).
  - Zero Secrets Exposed: Mac AGY COS answers straight back to Telegram (`@SSomPongBot`) or
    LINE (`สมพงษ์`) by calling `tools/sompong_agy_fallback.py reply|skip|send|history|media`,
    which proxies over SSH to Contabo `/var/lib/sompong-inbox/inbox.sock` (`LocalApi`).
    `sompong-inbox.service` keeps `SOMPONG_INTERNAL_KEY` in root memory only and marks the
    event `answered` in `inbox.db`, preventing duplicate replies when Claude quota resets.
"""
from __future__ import annotations

import argparse
import base64
import contextlib
from datetime import datetime, timedelta, timezone
import http.client
import json
import mimetypes
import os
from pathlib import Path
import re
import signal
import socket
import sqlite3
import subprocess
import sys
import time
from typing import Any, Callable
import urllib.parse

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

DEFAULT_INBOX_DB = Path("/var/lib/sompong-inbox/inbox.db")
DEFAULT_INBOX_SOCK = "/var/lib/sompong-inbox/inbox.sock"
DEFAULT_STATE_FILE = Path("/var/lib/sompong-inbox/agy_fallback_state.json")
# One line per fallback action, for the primary COO to read on return (COO 1 Dec).
DEFAULT_FALLBACK_LOG = Path(
    os.environ.get("SOMPONG_FALLBACK_LOG", "/opt/MoonieXHQ/Projects/MoonieX/SomPong/work/fallback-log.md")
)
TH_TZ = timezone(timedelta(hours=7))

DEFAULT_MAC_COS_UUID = "0a537a88-e534-4d9e-972e-f422137717ab"
DEFAULT_MAC_COS_BOX = "coo-agy-0a537a88"
DEFAULT_MAC_COO_UUID = DEFAULT_MAC_COS_UUID
DEFAULT_MAC_COO_BOX = DEFAULT_MAC_COS_BOX
SENDER_BOX = "cto-fresh"

QUOTA_IMM_GRACE_S = 5.0
FALLBACK_AFTER_S = 75.0
MAX_EVENT_AGE_S = 72 * 3600.0
RENUDGE_AFTER_S = 1800.0
MAX_RELAYS_PER_EVENT = 2
POLL_INTERVAL_S = 5.0

QUOTA_PATTERNS = (
    "hit your weekly limit",
    "hit your limit",
    "exceeded your",
    "usage limit",
    "please run /login",
    "select login method",
)

_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.I)


def is_contabo() -> bool:
    if (os.environ.get("ORG_HOST") or "").strip().lower() == "contabo":
        return True
    return DEFAULT_INBOX_DB.parent.is_dir() and Path("/opt/MoonieXHQ/Agents/Core").is_dir()


class _UnixHTTPConnection(http.client.HTTPConnection):
    def __init__(self, sock_path: str, timeout: float = 30.0) -> None:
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


def sock_request(
    method: str,
    path: str,
    body: dict[str, Any] | None = None,
    *,
    sock_path: str = DEFAULT_INBOX_SOCK,
    timeout: float = 30.0,
) -> tuple[int, str, bytes]:
    conn = _UnixHTTPConnection(sock_path, timeout=timeout)
    try:
        raw_body = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
        headers = {"Content-Type": "application/json"} if raw_body is not None else {}
        conn.request(method, path, body=raw_body, headers=headers)
        resp = conn.getresponse()
        return resp.status, (resp.getheader("Content-Type") or ""), resp.read()
    finally:
        conn.close()


def sock_json(
    method: str,
    path: str,
    body: dict[str, Any] | None = None,
    *,
    sock_path: str = DEFAULT_INBOX_SOCK,
    timeout: float = 30.0,
) -> dict[str, Any]:
    status, _ctype, raw = sock_request(method, path, body, sock_path=sock_path, timeout=timeout)
    parsed = json.loads(raw.decode("utf-8"))
    if isinstance(parsed, dict):
        parsed.setdefault("_http_status", status)
        return parsed
    return {"ok": status == 200, "data": parsed, "_http_status": status}


def _remote_contabo_rpc(payload: dict[str, Any], timeout: float = 60.0) -> dict[str, Any]:
    b64 = base64.b64encode(json.dumps(payload, ensure_ascii=False).encode("utf-8")).decode("ascii")
    cmd = [
        "ssh",
        "-o",
        "BatchMode=yes",
        "-o",
        "ConnectTimeout=8",
        "mooniex-vps",
        "/opt/MoonieXHQ/Agents/Core/.venv/bin/python",
        "/opt/MoonieXHQ/Agents/Core/tools/sompong_agy_fallback.py",
        "_rpc",
        "--b64",
        b64,
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or f"rc={proc.returncode}").strip()[:400]
        return {"ok": False, "error": f"contabo_rpc_failed:{err}"}
    lines = [ln for ln in (proc.stdout or "").splitlines() if ln.strip()]
    if not lines:
        return {"ok": False, "error": "empty_rpc_response"}
    return json.loads(lines[-1])


def check_primary_claude_cos(
    *,
    run_cmd: Callable[[list[str]], subprocess.CompletedProcess[str]] | None = None,
) -> dict[str, Any]:
    """Inspect `tmux =sompong:` on Contabo to see whether Primary Claude COS is healthy or in fallback."""
    runner = run_cmd or (
        lambda cmd: subprocess.run(cmd, capture_output=True, text=True, timeout=5)
    )
    has_sess = runner(["tmux", "has-session", "-t", "=sompong"])
    if has_sess.returncode != 0:
        return {"in_fallback": True, "reason": "tmux_session_missing", "tail": ""}

    pane = runner(["tmux", "capture-pane", "-p", "-t", "=sompong:", "-S", "-35"])
    text = (pane.stdout or "").strip()
    recent_lines = [ln.strip() for ln in text.splitlines() if ln.strip()][-18:]
    recent_low = "\n".join(recent_lines).lower()
    for pat in QUOTA_PATTERNS:
        if pat in recent_low:
            return {"in_fallback": True, "reason": f"claude_coo_blocked:{pat}", "tail": "\n".join(recent_lines[-6:])}
    return {"in_fallback": False, "reason": "primary_healthy", "tail": "\n".join(recent_lines[-4:])}


def _one_line(text: Any, limit: int = 160) -> str:
    flat = " ".join(str(text or "").split())
    return flat if len(flat) <= limit else flat[: limit - 3] + "..."


def append_fallback_log(
    event: str,
    did: str,
    still_open: str = "",
    *,
    log_path: Path | None = None,
    now: float | None = None,
) -> bool:
    """Append `- <TH time> · <event> · <did> · open: <still_open>`; never raises."""
    path = log_path or DEFAULT_FALLBACK_LOG
    ts = datetime.fromtimestamp(time.time() if now is None else now, TH_TZ)
    line = f"- {ts:%Y-%m-%d %H:%M} TH · {_one_line(event, 80)} · {_one_line(did)} · open: {_one_line(still_open) or '-'}\n"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        new = not path.exists()
        with open(path, "a", encoding="utf-8") as fh:
            if new:
                fh.write("# SomPong fallback log (Mac AGY / Codex COS answered while Claude COS was down)\n\n")
            fh.write(line)
        if new:
            os.chmod(path, 0o644)
        return True
    except OSError:
        return False


def load_state(state_path: Path = DEFAULT_STATE_FILE) -> dict[str, Any]:
    if state_path.is_file():
        try:
            data = json.loads(state_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                data.setdefault("target_box", DEFAULT_MAC_COO_BOX)
                data.setdefault("target_uuid", DEFAULT_MAC_COO_UUID)
                data.setdefault("relayed", {})
                return data
        except Exception:  # noqa: BLE001
            pass
    return {
        "target_box": DEFAULT_MAC_COO_BOX,
        "target_uuid": DEFAULT_MAC_COO_UUID,
        "relayed": {},
    }


def save_state(state: dict[str, Any], state_path: Path = DEFAULT_STATE_FILE) -> None:
    state_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = state_path.with_suffix(".tmp")
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(state, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
    except Exception:
        with contextlib.suppress(OSError):
            tmp.unlink()
        raise
    os.replace(str(tmp), str(state_path))


def fetch_unanswered_events(
    db_path: Path = DEFAULT_INBOX_DB,
    *,
    now: float | None = None,
    max_age_s: float = MAX_EVENT_AGE_S,
) -> list[dict[str, Any]]:
    if not db_path.is_file():
        return []
    now_ts = time.time() if now is None else now
    cutoff = now_ts - max_age_s
    uri = f"file:{urllib.parse.quote(str(db_path))}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=5.0)
    conn.row_factory = sqlite3.Row
    try:
        # Normal path: sompong-inbox coalesces queued bursts at 60s/180s (both via next_batch and its 2s _buffer_flusher
        # when tmux sompong has no live owner) into state='delivered'.
        # Safety net (COO review 2026-11-29): if sompong-inbox's flusher itself ever stalls >190s (>180s burst window),
        # also rescue stale state='queued' rows >=190s old so zero messages can ever hang forever.
        orphan_queued_cutoff = now_ts - 190.0
        rows = conn.execute(
            "SELECT seq, event_id, platform, chat_type, target, sender_id, sender_name, "
            "role, message_id, quoted_message_id, text, media, ts, received_at, state "
            "FROM events "
            "WHERE ((state = 'delivered') OR (state = 'queued' AND received_at <= ?)) "
            "AND received_at >= ? "
            "ORDER BY seq ASC",
            (orphan_queued_cutoff, cutoff),
        ).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            d = dict(r)
            try:
                d["media"] = json.loads(d.get("media") or "[]")
            except ValueError:
                d["media"] = []
            out.append(d)
        return out
    finally:
        conn.close()


def select_events_for_fallback(
    events: list[dict[str, Any]],
    *,
    primary_in_fallback: bool,
    relayed: dict[str, Any],
    now: float | None = None,
    quota_grace_s: float = QUOTA_IMM_GRACE_S,
    fallback_after_s: float = FALLBACK_AFTER_S,
    renudge_after_s: float = RENUDGE_AFTER_S,
    max_relays: int = MAX_RELAYS_PER_EVENT,
) -> list[dict[str, Any]]:
    now_ts = time.time() if now is None else now
    wait_threshold = quota_grace_s if primary_in_fallback else fallback_after_s
    chosen: list[dict[str, Any]] = []
    for ev in events:
        eid = str(ev["event_id"])
        age = max(0.0, now_ts - float(ev.get("received_at") or now_ts))
        if age < wait_threshold:
            continue
        prev = relayed.get(eid)
        if isinstance(prev, dict):
            cnt = int(prev.get("count") or 0)
            last_at = float(prev.get("last_at") or 0.0)
            if cnt >= max_relays:
                continue
            if now_ts - last_at < renudge_after_s:
                continue
        chosen.append(ev)
    return chosen


def format_fallback_wake_message(events: list[dict[str, Any]], primary_status: dict[str, Any], now: float | None = None) -> str:
    now_ts = time.time() if now is None else now
    lines = [
        f"[SOMPONG FALLBACK -> MAC AGY COS · reason={primary_status.get('reason', 'timeout')} · {len(events)} unanswered event(s)]",
        "Primary Claude COS (`tmux sompong` on Contabo) cannot answer right now, so these live SomPong events are routed to you as backup COS.",
        "IMPORTANT: Typing in chat is NOT seen on Telegram/LINE. Answer or close EVERY event below using `tools/sompong_agy_fallback.py`:",
        "",
    ]
    for ev in events:
        eid = ev["event_id"]
        waited_s = int(max(0.0, now_ts - float(ev.get("received_at") or now_ts)))
        media_list = ev.get("media") or []
        media_attr = ""
        if media_list:
            parts = [f"{m.get('kind','file')}:{m.get('message_id','')}" for m in media_list if isinstance(m, dict)]
            if parts:
                media_attr = f' media="{",".join(parts)}"'
        lines.append(
            f'<channel source="sompong" event_id="{eid}" platform="{ev["platform"]}" '
            f'chat_type="{ev["chat_type"]}" target="{ev["target"]}" sender_id="{ev["sender_id"]}" '
            f'sender_name="{ev["sender_name"]}" role="{ev["role"]}" message_id="{ev["message_id"]}" '
            f'ts="{ev["ts"]}" queued_s="{waited_s}"{media_attr}>'
        )
        lines.append(str(ev.get("text") or ""))
        lines.append("</channel>")
        lines.append("")

    first_eid = events[0]["event_id"]
    lines.extend(
        [
            "=== Commands to Reply / Act Directly to Telegram & LINE (from Mac) ===",
            f'1) Reply to event:  /Users/gob/MoonieXHQ/Agents/Core/.venv/bin/python /Users/gob/MoonieXHQ/Agents/Core/tools/sompong_agy_fallback.py reply --event-id "{first_eid}" --text "<คำตอบภาษาไทย>"',
            f'2) Skip event:      /Users/gob/MoonieXHQ/Agents/Core/.venv/bin/python /Users/gob/MoonieXHQ/Agents/Core/tools/sompong_agy_fallback.py skip --event-id "{first_eid}" --reason "<เหตุผล>"',
            '3) Chat history:    /Users/gob/MoonieXHQ/Agents/Core/.venv/bin/python /Users/gob/MoonieXHQ/Agents/Core/tools/sompong_agy_fallback.py history --target "<target>"',
            '4) Fetch media:     /Users/gob/MoonieXHQ/Agents/Core/.venv/bin/python /Users/gob/MoonieXHQ/Agents/Core/tools/sompong_agy_fallback.py media --message-id "<message_id>" --out "/tmp/sompong-media.bin"',
            '5) Every reply/skip/send/ask-ceo is logged for the Claude COS. Add --open "<what is still open>" when something is.',
        ]
    )
    return "\n".join(lines)


def deliver_to_mac_cos(
    message: str,
    *,
    target_box: str = DEFAULT_MAC_COS_BOX,
    send_fn: Callable[..., dict[str, Any]] | None = None,
) -> dict[str, Any]:
    if send_fn is not None:
        return send_fn(target_box, message, from_box=SENDER_BOX, host="mac")
    from tools import send_to_agy

    to_role, sep, to_sid = target_box.partition("-")
    if not sep or not to_sid:
        to_role, to_sid = "project_head", target_box
    if is_contabo():
        # Deliver directly via Org Mesh (`deliver_letter`) so worker brain churn (>25 sessions on Mac)
        # never hides the persistent Mac COS window from `scan_host(limit=25)`.
        return send_to_agy._deliver_mesh_letter(
            target_host="mac",
            to_role=to_role,
            to_sid=to_sid,
            from_role="cto",
            from_sid="fresh",
            from_host="contabo",
            message=message,
            require_agy_box=True,
        )
    return send_to_agy.send(target_box, message, from_box=SENDER_BOX, host="mac")


def run_once(
    *,
    db_path: Path = DEFAULT_INBOX_DB,
    state_path: Path = DEFAULT_STATE_FILE,
    now: float | None = None,
    primary_fn: Callable[[], dict[str, Any]] = check_primary_claude_cos,
    send_fn: Callable[..., dict[str, Any]] | None = None,
) -> dict[str, Any]:
    now_ts = time.time() if now is None else now
    state = load_state(state_path)
    primary = primary_fn()
    unanswered = fetch_unanswered_events(db_path, now=now_ts)
    open_ids = {str(e["event_id"]) for e in unanswered}

    relayed: dict[str, Any] = state.get("relayed") or {}
    cleaned_relayed = {
        k: v
        for k, v in relayed.items()
        if k in open_ids or (now_ts - float((v or {}).get("last_at") or 0.0) < 7 * 86400)
    }
    state["relayed"] = cleaned_relayed

    due = select_events_for_fallback(
        unanswered,
        primary_in_fallback=bool(primary.get("in_fallback")),
        relayed=cleaned_relayed,
        now=now_ts,
    )
    if not due:
        save_state(state, state_path)
        return {
            "ok": True,
            "relayed_count": 0,
            "unanswered_count": len(unanswered),
            "primary": primary,
            "target_box": state["target_box"],
        }

    target_box = str(state.get("target_box") or DEFAULT_MAC_COS_BOX)
    msg = format_fallback_wake_message(due, primary, now=now_ts)
    send_res = deliver_to_mac_cos(msg, target_box=target_box, send_fn=send_fn)
    if send_res.get("ok"):
        for ev in due:
            eid = str(ev["event_id"])
            append_fallback_log(
                f"{eid} {ev.get('platform')}/{ev.get('sender_name')}",
                f"relayed to Mac AGY {target_box} ({primary.get('reason')}): {ev.get('text')}",
                "awaiting fallback answer",
                now=now_ts,
            )
            prev = cleaned_relayed.get(eid) or {}
            cleaned_relayed[eid] = {
                "count": int(prev.get("count") or 0) + 1,
                "first_at": float(prev.get("first_at") or now_ts),
                "last_at": now_ts,
                "target_box": target_box,
            }
        save_state(state, state_path)
    return {
        "ok": bool(send_res.get("ok")),
        "relayed_count": len(due) if send_res.get("ok") else 0,
        "relayed_event_ids": [e["event_id"] for e in due] if send_res.get("ok") else [],
        "unanswered_count": len(unanswered),
        "primary": primary,
        "target_box": target_box,
        "send_result": send_res,
    }


def _pack_media_files(paths: list[str] | None) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    for raw in paths or []:
        p = Path(raw)
        if not p.is_file():
            raise FileNotFoundError(f"media file not found: {p}")
        mime = mimetypes.guess_type(p.name)[0] or "application/octet-stream"
        out.append(
            {
                "filename": p.name,
                "mime": mime,
                "data_b64": base64.b64encode(p.read_bytes()).decode("ascii"),
            }
        )
    return out


_LOGGED_OPS = {
    "reply": lambda p: f"replied: {p.get('text')}",
    "skip": lambda p: f"skipped: {p.get('reason')}",
    "send": lambda p: f"sent new message to {p.get('platform')}/{p.get('target')}: {p.get('text')}",
    "ask_ceo": lambda p: f"asked CEO: {p.get('question')}",
}


def _execute_local_rpc(payload: dict[str, Any]) -> dict[str, Any]:
    res = _execute_local_rpc_inner(payload)
    op = payload.get("op")
    if op in _LOGGED_OPS:
        what = _LOGGED_OPS[op](payload)
        if payload.get("media"):
            what += f" (+{len(payload['media'])} media)"
        ok = isinstance(res, dict) and res.get("ok")
        status = "ok" if ok else f"FAILED {_one_line((res or {}).get('error') or (res or {}).get('_http_status'), 60)}"
        append_fallback_log(str(payload.get("event_id") or op), f"{status} · {what}", str(payload.get("open") or ""))
    return res


def _execute_local_rpc_inner(payload: dict[str, Any]) -> dict[str, Any]:
    op = payload.get("op")
    if op == "status":
        health = sock_json("GET", "/v1/health")
        primary = check_primary_claude_cos()
        state = load_state()
        unanswered = fetch_unanswered_events()
        return {
            "ok": True,
            "primary": primary,
            "inbox_health": health,
            "target_box": state.get("target_box"),
            "target_uuid": state.get("target_uuid"),
            "unanswered": [
                {
                    "event_id": e["event_id"],
                    "platform": e["platform"],
                    "role": e["role"],
                    "sender_name": e["sender_name"],
                    "state": e["state"],
                    "text_preview": str(e.get("text") or "")[:100],
                }
                for e in unanswered
            ],
            "relayed": state.get("relayed", {}),
        }
    if op == "reply":
        body: dict[str, Any] = {"event_id": payload["event_id"], "text": payload.get("text") or ""}
        if payload.get("media"):
            body["media"] = payload["media"]
        return sock_json("POST", "/v1/reply", body, timeout=90.0)
    if op == "skip":
        return sock_json(
            "POST",
            "/v1/ack",
            {"event_id": payload["event_id"], "state": "skipped", "note": payload.get("reason") or "skipped_by_mac_agy_coo"},
        )
    if op == "send":
        body = {
            "platform": payload["platform"],
            "target": payload["target"],
            "text": payload.get("text") or "",
        }
        if payload.get("media"):
            body["media"] = payload["media"]
        return sock_json("POST", "/v1/send", body, timeout=90.0)
    if op == "ask_ceo":
        body = {"question": payload["question"]}
        if payload.get("event_id"):
            body["event_id"] = payload["event_id"]
        return sock_json("POST", "/v1/ask_ceo", body, timeout=30.0)
    if op == "history":
        qs = urllib.parse.urlencode({k: v for k, v in (("target", payload["target"]), ("since", payload.get("since"))) if v})
        return sock_json("GET", f"/v1/history?{qs}", timeout=20.0)
    if op == "media":
        mid = urllib.parse.quote(str(payload["message_id"]), safe="")
        st, ctype, raw = sock_request("GET", f"/v1/content/{mid}", timeout=60.0)
        if st != 200:
            return {"ok": False, "status": st, "error": raw.decode("utf-8", errors="replace")[:200]}
        return {"ok": True, "content_type": ctype, "data_b64": base64.b64encode(raw).decode("ascii")}
    if op == "bind":
        state = load_state()
        uuid_val = str(payload.get("uuid") or "").strip().lower()
        box_val = str(payload.get("box") or "").strip()
        if uuid_val and _UUID_RE.fullmatch(uuid_val) and not box_val:
            box_val = f"coo-agy-{uuid_val[:8]}"
        if box_val:
            state["target_box"] = box_val
        if uuid_val:
            state["target_uuid"] = uuid_val
        save_state(state)
        return {"ok": True, "target_box": state["target_box"], "target_uuid": state.get("target_uuid")}
    return {"ok": False, "error": f"unknown_op:{op}"}


def dispatch_rpc(payload: dict[str, Any]) -> dict[str, Any]:
    if is_contabo():
        return _execute_local_rpc(payload)
    return _remote_contabo_rpc(payload)


def cmd_daemon(args: argparse.Namespace) -> int:
    stop = False

    def _sig(_signum, _frame):
        nonlocal stop
        stop = True

    signal.signal(signal.SIGTERM, _sig)
    signal.signal(signal.SIGINT, _sig)
    print(f"[sompong-agy-fallback] daemon started poll={args.interval}s", flush=True)
    while not stop:
        try:
            res = run_once()
            if res.get("relayed_count", 0) > 0 or not res.get("ok"):
                print(json.dumps({"ts": datetime.now(timezone.utc).isoformat(), **res}, ensure_ascii=False), flush=True)
        except Exception as exc:  # noqa: BLE001
            print(f"[sompong-agy-fallback] loop error: {exc}", file=sys.stderr, flush=True)
        for _ in range(max(1, int(args.interval * 2))):
            if stop:
                break
            time.sleep(0.5)
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="SomPong Fallback Bridge -> Mac AGY COS Session")
    sub = p.add_subparsers(dest="subcmd", required=True)

    sub.add_parser("status", help="Show Primary Claude COS status, inbox health, and Mac AGY fallback target")
    sub.add_parser("once", help="Run one fallback check & relay pass on Contabo")

    p_dm = sub.add_parser("daemon", help="Run continuous fallback watcher on Contabo")
    p_dm.add_argument("--interval", type=float, default=POLL_INTERVAL_S)

    p_rep = sub.add_parser("reply", help="Answer a SomPong event straight back to Telegram/LINE")
    p_rep.add_argument("--event-id", required=True)
    p_rep.add_argument("--text", default="")
    p_rep.add_argument("--media", action="append", default=[])
    p_rep.add_argument("--open", default="", help="What is still open after this (goes to the fallback log)")

    p_sk = sub.add_parser("skip", help="Mark a SomPong event skipped without replying")
    p_sk.add_argument("--event-id", required=True)
    p_sk.add_argument("--reason", default="skipped_by_mac_agy_coo")
    p_sk.add_argument("--open", default="")

    p_sd = sub.add_parser("send", help="Send a new message to an allowlisted SomPong Telegram/LINE target")
    p_sd.add_argument("--platform", required=True, help="Platform slug (telegram, line, instagram, facebook, tiktok, ...)")
    p_sd.add_argument("--target", required=True)
    p_sd.add_argument("--text", default="")
    p_sd.add_argument("--media", action="append", default=[])
    p_sd.add_argument("--open", default="")

    p_ac = sub.add_parser("ask-ceo", help="Ask CEO on Telegram via SomPong inbox")
    p_ac.add_argument("--question", required=True)
    p_ac.add_argument("--event-id", default=None)
    p_ac.add_argument("--open", default="")

    p_hi = sub.add_parser("history", help="Read SomPong chat history for target")
    p_hi.add_argument("--target", required=True)
    p_hi.add_argument("--since", default=None)

    p_me = sub.add_parser("media", help="Download SomPong inbound media attachment to local file")
    p_me.add_argument("--message-id", required=True)
    p_me.add_argument("--out", required=True)

    p_bi = sub.add_parser("bind", help="Bind Mac AGY COS target box/UUID")
    p_bi.add_argument("--box", default=None)
    p_bi.add_argument("--uuid", default=None)

    p_rpc = sub.add_parser("_rpc")
    p_rpc.add_argument("--b64", required=True)

    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.subcmd == "daemon":
        return cmd_daemon(args)
    if args.subcmd == "once":
        res = run_once()
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res.get("ok") else 1
    if args.subcmd == "_rpc":
        payload = json.loads(base64.b64decode(args.b64.encode("ascii")).decode("utf-8"))
        res = _execute_local_rpc(payload)
        print(json.dumps(res, ensure_ascii=False))
        return 0

    if args.subcmd == "status":
        res = dispatch_rpc({"op": "status"})
    elif args.subcmd == "reply":
        res = dispatch_rpc({"op": "reply", "event_id": args.event_id, "text": args.text, "media": _pack_media_files(args.media), "open": args.open})
    elif args.subcmd == "skip":
        res = dispatch_rpc({"op": "skip", "event_id": args.event_id, "reason": args.reason, "open": args.open})
    elif args.subcmd == "send":
        res = dispatch_rpc(
            {"op": "send", "platform": args.platform, "target": args.target, "text": args.text, "media": _pack_media_files(args.media), "open": args.open}
        )
    elif args.subcmd == "ask-ceo":
        res = dispatch_rpc({"op": "ask_ceo", "question": args.question, "event_id": args.event_id, "open": args.open})
    elif args.subcmd == "history":
        res = dispatch_rpc({"op": "history", "target": args.target, "since": args.since})
    elif args.subcmd == "media":
        res = dispatch_rpc({"op": "media", "message_id": args.message_id})
        if res.get("ok") and res.get("data_b64"):
            out_p = Path(args.out)
            out_p.parent.mkdir(parents=True, exist_ok=True)
            raw = base64.b64decode(res["data_b64"].encode("ascii"))
            fd = os.open(str(out_p), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "wb") as fh:
                fh.write(raw)
            res = {"ok": True, "saved_to": str(out_p), "bytes": len(raw), "content_type": res.get("content_type")}
    elif args.subcmd == "bind":
        res = dispatch_rpc({"op": "bind", "box": args.box, "uuid": args.uuid})
    else:
        raise ValueError(f"unhandled subcmd {args.subcmd}")

    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res.get("ok") else 1


# Legacy aliases kept until Phase C completes (O-20261227-0235-6bba).
check_primary_claude_coo = check_primary_claude_cos
deliver_to_mac_coo = deliver_to_mac_cos


if __name__ == "__main__":
    raise SystemExit(main())
