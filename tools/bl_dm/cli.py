"""CLI for Black Liquidity TikTok DM automation (SendPulse).

Subcommands:
- ``offense --from-comment-ledger <sqlite3>``: read matched comments from the
  bl_comment_reply ledger (read-only), plan/send idempotent first DMs (dry-run default).
- ``defense-test "<text>"``: test Thai/English intent matching & defense/closing scripts.
- ``report``: emit JSON funnel report (conversations, first messages, open/no-reply list).
- ``serve``: run localhost (127.0.0.1) SendPulse webhook listener.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sqlite3
from typing import Any

from tools.bl_dm.intent import DEFAULT_CONFIG_PATH, detect_broker, load_config, match_intent
from tools.bl_dm.ledger import (
    DEFAULT_STATE_DIR,
    DMLedger,
    load_private_vars,
    render_script,
    utc_now_iso,
)
from tools.bl_dm.sendpulse import SendPulseClient
from tools.bl_dm.webhook import (
    create_webhook_server,
    normalize_handle,
    select_defense_reply,
)


_PREFERRED_COMMENT_TABLES = (
    "comments",
    "comment_replies",
    "replies",
    "matched_comments",
    "events",
)


def _pick_first(row: dict[str, Any], keys: tuple[str, ...]) -> Any:
    for key in keys:
        if key in row and row[key] is not None and str(row[key]).strip() != "":
            return row[key]
    return None


def read_comment_ledger(ledger_path: str | Path) -> list[dict[str, Any]]:
    """Read matched comments from a bl_comment_reply SQLite ledger (strictly read-only)."""
    path = Path(ledger_path).expanduser().resolve()
    if not path.is_file():
        raise FileNotFoundError(f"Comment ledger not found: {path}")

    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        table_rows = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        ).fetchall()
        tables = [str(r["name"]) for r in table_rows]
        if not tables:
            return []

        target_table = None
        for preferred in _PREFERRED_COMMENT_TABLES:
            if preferred in tables:
                target_table = preferred
                break
        if target_table is None:
            target_table = tables[0]

        rows = conn.execute(f'SELECT * FROM "{target_table}"').fetchall()
        normalized: list[dict[str, Any]] = []
        for raw in rows:
            d = dict(raw)
            comment_id = _pick_first(d, ("comment_id", "external_comment_id", "id"))
            user_handle = _pick_first(
                d,
                ("user_handle", "username", "author_handle", "author", "commenter", "user_id"),
            )
            text = _pick_first(d, ("comment_text", "text", "body", "message", "content")) or ""
            intent = _pick_first(d, ("intent", "matched_intent", "category"))
            contact_id = _pick_first(d, ("sendpulse_contact_id", "contact_id"))
            ts = _pick_first(d, ("replied_at", "created_at", "ts", "timestamp"))
            if not user_handle:
                continue
            normalized.append(
                {
                    "comment_id": str(comment_id) if comment_id is not None else None,
                    "user_handle": normalize_handle(str(user_handle)),
                    "text": str(text),
                    "intent": str(intent).strip() if intent is not None else None,
                    "sendpulse_contact_id": str(contact_id) if contact_id is not None else None,
                    "ts": str(ts) if ts is not None else None,
                }
            )
        return normalized
    finally:
        conn.close()


def run_offense(
    comment_ledger_path: str | Path,
    *,
    ledger: DMLedger,
    config: dict[str, Any],
    client: SendPulseClient | None = None,
    private_vars: dict[str, str] | None = None,
    dry_run: bool = True,
) -> dict[str, Any]:
    """Process a bl_comment_reply SQLite ledger and plan/send idempotent offense first DMs."""
    comments = read_comment_ledger(comment_ledger_path)
    intents_cfg = config.get("intents") or {}
    sp_client = client or SendPulseClient(state_dir=ledger.state_dir)

    planned: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []

    for item in comments:
        user_handle = item["user_handle"]
        comment_id = item["comment_id"]
        comment_text = item["text"]

        # Resolve intent: trust configured intent from comment ledger, else match text.
        matched_score = 1.0
        matched_method = "comment_ledger"
        intent_name = item["intent"] if item["intent"] in intents_cfg else None
        broker_hint = detect_broker(comment_text, config)
        if intent_name is None:
            match = match_intent(comment_text, config)
            if not match.matched:
                skipped.append(
                    {
                        "user_handle": user_handle,
                        "source_comment_id": comment_id,
                        "reason": "no_intent_match",
                        "score": round(match.score, 4),
                    }
                )
                continue
            intent_name = match.intent
            matched_score = match.score
            matched_method = match.method
            broker_hint = broker_hint or match.broker_hint

        if ledger.has_offense_first_message(user_handle, intent_name):
            skipped.append(
                {
                    "user_handle": user_handle,
                    "source_comment_id": comment_id,
                    "intent": intent_name,
                    "reason": "duplicate_offense_first_message",
                }
            )
            continue

        intent_spec = intents_cfg.get(intent_name) or {}
        first_msg_tpl = str(intent_spec.get("offense_first_message") or "")
        first_msg = render_script(first_msg_tpl, private_vars)

        existing = ledger.get_conversation(
            user_handle=user_handle,
            sendpulse_contact_id=item["sendpulse_contact_id"],
        )
        conv = ledger.upsert_conversation(
            user_handle,
            sendpulse_contact_id=item["sendpulse_contact_id"]
            or (existing["sendpulse_contact_id"] if existing else None),
            source_comment_id=comment_id,
            intent=intent_name,
            broker=broker_hint,
            stage="commented",
        )

        contact_id = conv.get("sendpulse_contact_id")
        window_active = bool(contact_id) and ledger.is_window_active(conv)
        now_ts = utc_now_iso()

        if dry_run:
            if window_active:
                status = "dry_run"
                note = "existing_contact_active_48h_window"
            elif contact_id:
                status = "dry_run_window_closed"
                note = "tiktok_48h_window_closed_requires_user_dm"
            else:
                status = "dry_run_no_contact"
                note = "no_sendpulse_contact_id_use_comment_to_dm_handoff"

            msg_id = ledger.record_message(
                conversation_id=conv["id"],
                user_handle=user_handle,
                source_comment_id=comment_id,
                direction="out",
                mode="offense",
                first_message=True,
                intent=intent_name,
                text=first_msg,
                ts=now_ts,
                channel="tiktok",
                sendpulse_contact_id=contact_id,
                status=status,
            )
            planned.append(
                {
                    "ledger_message_id": msg_id,
                    "user_handle": user_handle,
                    "source_comment_id": comment_id,
                    "intent": intent_name,
                    "score": round(matched_score, 4),
                    "method": matched_method,
                    "broker": broker_hint,
                    "sendpulse_contact_id": contact_id,
                    "window_active": window_active,
                    "stage": conv["stage"],
                    "status": status,
                    "note": note,
                    "first_message_text": first_msg,
                    "sent_at": now_ts,
                    "channel": "tiktok",
                }
            )
            continue

        # Live mode: obey TikTok's 48h window rule — only call API when contact + active window exist.
        if not contact_id or not window_active:
            status = "blocked_no_48h_window"
            err = "no_sendpulse_contact_id" if not contact_id else "tiktok_48h_window_closed"
            msg_id = ledger.record_message(
                conversation_id=conv["id"],
                user_handle=user_handle,
                source_comment_id=comment_id,
                direction="out",
                mode="offense",
                first_message=True,
                intent=intent_name,
                text=first_msg,
                ts=now_ts,
                channel="tiktok",
                sendpulse_contact_id=contact_id,
                status=status,
                error=err,
            )
            planned.append(
                {
                    "ledger_message_id": msg_id,
                    "user_handle": user_handle,
                    "source_comment_id": comment_id,
                    "intent": intent_name,
                    "broker": broker_hint,
                    "sendpulse_contact_id": contact_id,
                    "window_active": False,
                    "stage": conv["stage"],
                    "status": status,
                    "error": err,
                    "first_message_text": first_msg,
                    "sent_at": now_ts,
                    "channel": "tiktok",
                }
            )
            continue

        send_res = sp_client.send_text_message(str(contact_id), first_msg, dry_run=False)
        msg_id = ledger.record_message(
            conversation_id=conv["id"],
            user_handle=user_handle,
            source_comment_id=comment_id,
            direction="out",
            mode="offense",
            first_message=True,
            intent=intent_name,
            text=first_msg,
            ts=now_ts,
            channel="tiktok",
            sendpulse_contact_id=contact_id,
            sendpulse_message_id=send_res.message_id,
            status=send_res.status,
            error=send_res.error,
        )
        if send_res.ok:
            ledger.increment_outbound_in_window(user_handle, now_iso=now_ts)
            conv = ledger.advance_stage(user_handle, "dm_first_sent", now_iso=now_ts)

        planned.append(
            {
                "ledger_message_id": msg_id,
                "user_handle": user_handle,
                "source_comment_id": comment_id,
                "intent": intent_name,
                "broker": broker_hint,
                "sendpulse_contact_id": contact_id,
                "window_active": True,
                "stage": conv["stage"],
                "status": send_res.status,
                "sendpulse_message_id": send_res.message_id,
                "first_message_text": first_msg,
                "sent_at": now_ts,
                "channel": "tiktok",
            }
        )

    return {
        "ok": True,
        "dry_run": dry_run,
        "comment_ledger": str(comment_ledger_path),
        "total_comments_read": len(comments),
        "planned_count": len(planned),
        "skipped_count": len(skipped),
        "planned": planned,
        "skipped": skipped,
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="bl-dm",
        description="Black Liquidity TikTok DM automation (SendPulse).",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_offense = sub.add_parser(
        "offense",
        help="Read bl_comment_reply SQLite ledger and plan/send first DMs (dry-run default).",
    )
    p_offense.add_argument(
        "--from-comment-ledger",
        required=True,
        help="Path to bl_comment_reply SQLite ledger (opened read-only).",
    )
    p_offense.add_argument("--config", default=str(DEFAULT_CONFIG_PATH), help="Path to config/bl-dm.yaml.")
    p_offense.add_argument("--state-dir", default=str(DEFAULT_STATE_DIR), help="State dir outside repo.")
    p_offense.add_argument(
        "--live",
        action="store_true",
        help="Enable live sending (requires BL_DM_LIVE=1 AND <state-dir>/LIVE_APPROVED with Q- id).",
    )

    p_def = sub.add_parser(
        "defense-test",
        help="Test Thai/English intent matching and preview the defense/closing reply.",
    )
    p_def.add_argument("text", help="Incoming DM text to test.")
    p_def.add_argument("--config", default=str(DEFAULT_CONFIG_PATH), help="Path to config/bl-dm.yaml.")
    p_def.add_argument("--state-dir", default=str(DEFAULT_STATE_DIR), help="State dir for private.yaml.")
    p_def.add_argument("--broker", default=None, help="Optional broker override (exness|xm).")

    p_rep = sub.add_parser(
        "report",
        help="Output JSON funnel report (conversations, first messages, open/no-reply list).",
    )
    p_rep.add_argument("--state-dir", default=str(DEFAULT_STATE_DIR), help="State dir outside repo.")

    p_srv = sub.add_parser(
        "serve",
        help="Run local SendPulse webhook server bound to 127.0.0.1.",
    )
    p_srv.add_argument("--host", default="127.0.0.1", help="Bind address (default 127.0.0.1).")
    p_srv.add_argument("--port", type=int, default=8765, help="Bind port (default 8765).")
    p_srv.add_argument("--config", default=str(DEFAULT_CONFIG_PATH), help="Path to config/bl-dm.yaml.")
    p_srv.add_argument("--state-dir", default=str(DEFAULT_STATE_DIR), help="State dir outside repo.")
    p_srv.add_argument(
        "--live",
        action="store_true",
        help="Enable live replies (requires BL_DM_LIVE=1 AND <state-dir>/LIVE_APPROVED with Q- id).",
    )

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "defense-test":
        config = load_config(args.config)
        private_vars = load_private_vars(args.state_dir)
        decision = select_defense_reply(
            args.text,
            config=config,
            existing_broker=args.broker,
            private_vars=private_vars,
        )
        print(json.dumps(decision, ensure_ascii=False, indent=2))
        return 0

    if args.command == "report":
        with DMLedger(args.state_dir) as ledger:
            report = ledger.build_report()
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0

    if args.command == "offense":
        config = load_config(args.config)
        private_vars = load_private_vars(args.state_dir)
        dry_run = not bool(args.live)
        with DMLedger(args.state_dir) as ledger:
            result = run_offense(
                args.from_comment_ledger,
                ledger=ledger,
                config=config,
                private_vars=private_vars,
                dry_run=dry_run,
            )
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0

    if args.command == "serve":
        config = load_config(args.config)
        private_vars = load_private_vars(args.state_dir)
        dry_run = not bool(args.live)
        with DMLedger(args.state_dir) as ledger:
            server = create_webhook_server(
                host=args.host,
                port=args.port,
                ledger=ledger,
                config=config,
                private_vars=private_vars,
                dry_run=dry_run,
            )
            print(
                json.dumps(
                    {
                        "listening": f"http://{args.host}:{args.port}",
                        "dry_run": dry_run,
                        "state_dir": str(ledger.state_dir),
                    },
                    ensure_ascii=False,
                ),
                flush=True,
            )
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                pass
            finally:
                server.server_close()
        return 0

    parser.error(f"Unknown command: {args.command}")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
