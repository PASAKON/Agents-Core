"""SendPulse TikTok webhook handler and optional localhost HTTP server.

Handles SendPulse global webhook JSON payloads (single event object or list of events):
- ``incoming_message``: logs inbound DM, resets 48h window, matches intent & broker,
  advances funnel stage, and in defense mode sends/dry-runs the scripted reply.
- ``outgoing_message``: logs outbound DM (deduped by sendpulse_message_id).
- ``failed_delivery``: logs delivery failure for follow-up.
- ``new_subscriber`` / ``unsubscribe`` / ``bot_block``: recorded cleanly.
"""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from typing import Any

from tools.bl_dm.intent import detect_broker, match_intent
from tools.bl_dm.ledger import DMLedger, format_utc_iso, render_script, utc_now_iso
from tools.bl_dm.sendpulse import SendPulseClient


def normalize_handle(raw: str | None) -> str:
    if not raw:
        return ""
    return str(raw).strip().lstrip("@")


def select_defense_reply(
    text: str,
    *,
    config: dict[str, Any],
    existing_intent: str | None = None,
    existing_broker: str | None = None,
    private_vars: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Match incoming text and pick the defense or broker-closing script."""
    match = match_intent(text, config)
    broker = match.broker_hint or detect_broker(text, config) or existing_broker
    effective_intent = match.intent if match.matched else (existing_intent or "none")

    intents_cfg = config.get("intents") or {}
    intent_reply: str | None = None
    if effective_intent in intents_cfg:
        raw_reply = (intents_cfg[effective_intent] or {}).get("defense_reply") or ""
        intent_reply = render_script(str(raw_reply), private_vars)

    closing_cfg = (config.get("closing_scripts") or {}).get(broker or "") if broker else None
    closing_text: str | None = None
    closing_goal: str | None = None
    if isinstance(closing_cfg, dict):
        steps = closing_cfg.get("steps") or []
        if steps:
            closing_text = render_script("\n\n".join(str(s) for s in steps), private_vars)
            closing_goal = str(closing_cfg.get("goal") or "")

    fallback_reply = render_script(str(config.get("fallback_defense_reply") or ""), private_vars)

    is_closing = False
    if closing_text:
        reply_text = closing_text
        is_closing = True
    elif intent_reply:
        reply_text = intent_reply
    else:
        reply_text = fallback_reply

    return {
        "match": match.to_dict(),
        "effective_intent": effective_intent,
        "broker": broker,
        "is_closing": is_closing,
        "closing_goal": closing_goal,
        "reply_text": reply_text,
        "intent_reply_text": intent_reply,
        "closing_text": closing_text,
    }


def _extract_event_fields(event: dict[str, Any]) -> dict[str, Any]:
    title = str(event.get("title") or event.get("event") or "").strip().lower()
    service = str(event.get("service") or "tiktok").strip().lower()
    bot = event.get("bot") if isinstance(event.get("bot"), dict) else {}
    contact = event.get("contact") if isinstance(event.get("contact"), dict) else {}
    raw_info = event.get("info")
    info = raw_info if isinstance(raw_info, dict) else {}
    msg_obj = info.get("message") if isinstance(info.get("message"), dict) else {}

    contact_id = contact.get("id") or contact.get("contact_id")
    raw_handle = (
        contact.get("username")
        or contact.get("external_id")
        or contact.get("name")
        or contact_id
        or "unknown_user"
    )
    user_handle = normalize_handle(str(raw_handle)) or "unknown_user"

    text = msg_obj.get("text")
    if text is None:
        text = info.get("text")
    if text is None and isinstance(raw_info, str):
        text = raw_info
    if text is None:
        text = ""

    msg_id = msg_obj.get("id") or info.get("message_id") or event.get("message_id")
    err_detail = info.get("error") or info.get("error_description") or event.get("error")
    event_ts = (
        event.get("date")
        or event.get("timestamp")
        or info.get("date")
        or info.get("timestamp")
        or msg_obj.get("timestamp")
    )

    return {
        "title": title,
        "service": service,
        "bot_id": str(bot["id"]) if bot.get("id") is not None else None,
        "contact_id": str(contact_id) if contact_id is not None else None,
        "user_handle": user_handle,
        "text": str(text),
        "message_id": str(msg_id) if msg_id is not None else None,
        "error": str(err_detail) if err_detail is not None else None,
        "ts": format_utc_iso(event_ts) if event_ts is not None else None,
    }


def handle_webhook_payload(
    payload: dict[str, Any] | list[dict[str, Any]],
    *,
    ledger: DMLedger,
    config: dict[str, Any],
    client: SendPulseClient | None = None,
    private_vars: dict[str, str] | None = None,
    dry_run: bool = True,
    auto_reply: bool = True,
) -> dict[str, Any]:
    """Process one SendPulse webhook payload (object or list of event objects)."""
    events = payload if isinstance(payload, list) else [payload]
    sp_client = client or SendPulseClient(state_dir=ledger.state_dir)
    results: list[dict[str, Any]] = []

    for raw_event in events:
        if not isinstance(raw_event, dict):
            results.append({"ok": False, "error": "event must be a JSON object"})
            continue

        ev = _extract_event_fields(raw_event)
        title = ev["title"]
        ts = ev["ts"] or utc_now_iso()

        if title == "incoming_message":
            existing = ledger.get_conversation(
                user_handle=ev["user_handle"],
                sendpulse_contact_id=ev["contact_id"],
            )
            conv = ledger.upsert_conversation(
                existing["user_handle"] if existing else ev["user_handle"],
                sendpulse_contact_id=ev["contact_id"],
                bot_id=ev["bot_id"],
                stage="replied",
                now_iso=ts,
            )
            ledger.mark_user_message_window(conv["user_handle"], msg_ts=ts)

            decision = select_defense_reply(
                ev["text"],
                config=config,
                existing_intent=conv.get("intent"),
                existing_broker=conv.get("broker"),
                private_vars=private_vars,
            )

            eff_intent = decision["effective_intent"]
            eff_intent_val = eff_intent if eff_intent != "none" else conv.get("intent")
            eff_broker = decision["broker"] or conv.get("broker")

            in_msg_id = ledger.record_message(
                conversation_id=conv["id"],
                user_handle=conv["user_handle"],
                direction="in",
                mode="defense",
                first_message=False,
                intent=eff_intent_val,
                text=ev["text"],
                ts=ts,
                channel=ev["service"],
                sendpulse_contact_id=ev["contact_id"],
                sendpulse_message_id=ev["message_id"],
                status="received",
            )

            next_stage = "replied"
            if eff_intent_val and eff_intent_val != "none":
                next_stage = "intent_matched"
            conv = ledger.upsert_conversation(
                conv["user_handle"],
                sendpulse_contact_id=ev["contact_id"],
                bot_id=ev["bot_id"],
                intent=eff_intent_val,
                broker=eff_broker,
                stage=next_stage,
                now_iso=ts,
            )

            reply_info: dict[str, Any] | None = None
            if auto_reply and decision["reply_text"]:
                target_contact = ev["contact_id"] or conv.get("sendpulse_contact_id") or conv["user_handle"]
                send_res = sp_client.send_text_message(
                    str(target_contact),
                    decision["reply_text"],
                    dry_run=dry_run,
                )
                out_ts = utc_now_iso()
                out_msg_id = ledger.record_message(
                    conversation_id=conv["id"],
                    user_handle=conv["user_handle"],
                    direction="out",
                    mode="defense",
                    first_message=False,
                    intent=eff_intent_val,
                    text=decision["reply_text"],
                    ts=out_ts,
                    channel=ev["service"],
                    sendpulse_contact_id=ev["contact_id"] or conv.get("sendpulse_contact_id"),
                    sendpulse_message_id=send_res.message_id,
                    status=send_res.status,
                    error=send_res.error,
                )
                if send_res.ok:
                    ledger.increment_outbound_in_window(conv["user_handle"], now_iso=out_ts)
                    if decision["is_closing"]:
                        conv = ledger.advance_stage(conv["user_handle"], "closing_sent", now_iso=out_ts)
                reply_info = {
                    "ledger_message_id": out_msg_id,
                    "text": decision["reply_text"],
                    "is_closing": decision["is_closing"],
                    "send_result": send_res.to_dict(),
                }

            results.append(
                {
                    "ok": True,
                    "event": title,
                    "user_handle": conv["user_handle"],
                    "stage": conv["stage"],
                    "intent": eff_intent,
                    "broker": eff_broker,
                    "inbound_message_id": in_msg_id,
                    "reply": reply_info,
                }
            )

        elif title == "outgoing_message":
            existing = ledger.get_conversation(
                user_handle=ev["user_handle"],
                sendpulse_contact_id=ev["contact_id"],
            )
            conv = ledger.upsert_conversation(
                existing["user_handle"] if existing else ev["user_handle"],
                sendpulse_contact_id=ev["contact_id"],
                bot_id=ev["bot_id"],
                stage=existing["stage"] if existing else "commented",
                now_iso=ts,
            )
            if ev["message_id"] and ledger.has_sendpulse_message_id(ev["message_id"]):
                results.append(
                    {
                        "ok": True,
                        "event": title,
                        "user_handle": conv["user_handle"],
                        "skipped": "duplicate_sendpulse_message_id",
                    }
                )
                continue

            out_msg_id = ledger.record_message(
                conversation_id=conv["id"],
                user_handle=conv["user_handle"],
                direction="out",
                mode="defense",
                first_message=False,
                intent=conv.get("intent"),
                text=ev["text"],
                ts=ts,
                channel=ev["service"],
                sendpulse_contact_id=ev["contact_id"],
                sendpulse_message_id=ev["message_id"],
                status="sent",
            )
            ledger.increment_outbound_in_window(conv["user_handle"], now_iso=ts)
            results.append(
                {
                    "ok": True,
                    "event": title,
                    "user_handle": conv["user_handle"],
                    "stage": conv["stage"],
                    "outbound_message_id": out_msg_id,
                }
            )

        elif title == "failed_delivery":
            existing = ledger.get_conversation(
                user_handle=ev["user_handle"],
                sendpulse_contact_id=ev["contact_id"],
            )
            conv = ledger.upsert_conversation(
                existing["user_handle"] if existing else ev["user_handle"],
                sendpulse_contact_id=ev["contact_id"],
                bot_id=ev["bot_id"],
                stage=existing["stage"] if existing else "commented",
                now_iso=ts,
            )
            fail_id = ledger.record_message(
                conversation_id=conv["id"],
                user_handle=conv["user_handle"],
                direction="out",
                mode="defense",
                first_message=False,
                intent=conv.get("intent"),
                text=ev["text"],
                ts=ts,
                channel=ev["service"],
                sendpulse_contact_id=ev["contact_id"],
                sendpulse_message_id=ev["message_id"],
                status="failed",
                error=ev["error"] or "delivery_failed",
            )
            results.append(
                {
                    "ok": True,
                    "event": title,
                    "user_handle": conv["user_handle"],
                    "ledger_message_id": fail_id,
                    "error": ev["error"] or "delivery_failed",
                }
            )

        else:
            # Acknowledge lifecycle events (new_subscriber, unsubscribe, bot_block, etc.)
            if ev["user_handle"] != "unknown_user":
                ledger.upsert_conversation(
                    ev["user_handle"],
                    sendpulse_contact_id=ev["contact_id"],
                    bot_id=ev["bot_id"],
                    stage="commented",
                    now_iso=ts,
                )
            results.append(
                {
                    "ok": True,
                    "event": title or "unknown",
                    "user_handle": ev["user_handle"],
                    "ignored": True,
                }
            )

    return {
        "ok": True,
        "dry_run": dry_run,
        "processed": len(results),
        "results": results,
    }


def create_webhook_server(
    host: str = "127.0.0.1",
    port: int = 8765,
    *,
    ledger: DMLedger,
    config: dict[str, Any],
    client: SendPulseClient | None = None,
    private_vars: dict[str, str] | None = None,
    dry_run: bool = True,
) -> ThreadingHTTPServer:
    """Create a localhost ThreadingHTTPServer for SendPulse webhooks."""

    class _Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            # Keep stdout clean for JSON/ops usage.
            return

        def _send_json(self, code: int, body: dict[str, Any]) -> None:
            raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:  # noqa: N802
            if self.path.rstrip("/") in ("", "/health"):
                self._send_json(200, {"ok": True, "dry_run": dry_run})
                return
            self._send_json(404, {"ok": False, "error": "not_found"})

        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length", "0") or "0")
            if length <= 0 or length > 2_000_000:
                self._send_json(400, {"ok": False, "error": "invalid_content_length"})
                return
            raw = self.rfile.read(length)
            try:
                payload = json.loads(raw.decode("utf-8"))
            except ValueError:
                self._send_json(400, {"ok": False, "error": "invalid_json"})
                return
            result = handle_webhook_payload(
                payload,
                ledger=ledger,
                config=config,
                client=client,
                private_vars=private_vars,
                dry_run=dry_run,
            )
            self._send_json(200, result)

    return ThreadingHTTPServer((host, int(port)), _Handler)
