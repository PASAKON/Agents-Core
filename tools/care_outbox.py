#!/usr/bin/env python3
"""Internal Outbox CLI & Gate API for MoonieX Care (@mooniex / น้องมูน).

Implements CEO ruling Q-20261128-0926-a657:
  - 100% Winbox OA Script outbound (`winbox_only=True` -> zero LINE OA API quota).
  - Isolates `role=care` (`น้องมูน`): she interacts strictly through `CareGate`
    (`history`, `media`, `reply`, `escalate`, `skip`) against `care_runtime.db`
    and never touches `winbox:9285` directly.
  - `drain`: backend worker drains queued/deferred `care_outbox` rows over
    `127.0.0.1:19285 -> winbox:9285` (`WinboxPlaywrightDriver` + `home_lock`),
    verifying `MoonieX Officials` (`@587kfqpt`) + exact recipient display name
    before sending, and halting via kill-switch (`care_sender_enabled='false'`)
    with an alert to COS if `winbox:9285` logs out or hits a captcha.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sqlite3
import sys
import traceback
from typing import Any, Callable

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from lib.care.browser_sender import (  # noqa: E402
    KILL_ALERT_FLAG,
    KILL_REASON_FLAG,
    KILL_TRIGGERS,
    LOGOUT_ALERT_FLAG,
    WRONG_PAGE_ALERT_FLAG,
    RELAY_URL,
    SENDER_ENABLED_FLAG,
    BrowserSender,
    BrowserSenderConfig,
    WinboxPlaywrightDriver,
    inspect_oa_dom,
    load_care_config,
    manual_reenable_sender,
    verify_channel,
)
from lib.care.channels import get_channel_profile  # noqa: E402
from lib.care.outbox import DEFAULT_BASIC_ID, Outbox, make_idempotency_key  # noqa: E402
from lib.care.pipeline import CareGate, CarePipeline, TH  # noqa: E402
from lib.care.quota import QuotaConfig  # noqa: E402
from lib.care.sender import CareSender  # noqa: E402

DEFAULT_DB_PATH = Path("/opt/MoonieXHQ/Work/MoonieXCare/state/care_runtime.db")
# "" = the live COS session (state/locks/coo-active). The old "project_head-fe7a78a0" made send_to_agy route
# escalations to a Mac AGY App conversation, so the COO never saw them (CTO check 3 Dec 2026, outbox 19).
DEFAULT_COS_BOX = ""
DEFAULT_COO_BOX = DEFAULT_COS_BOX


def _forbidden_api_http(method: str, url: str, headers: dict, body: Any):
    raise RuntimeError(f"LINE_API_FORBIDDEN_BY_Q_20261128_0926_A657:{method}:{url}")


def open_runtime(
    db_path: Path = DEFAULT_DB_PATH,
    *,
    account_slug: str = "mooniex",
) -> tuple[sqlite3.Connection, Outbox, CarePipeline]:
    profile = get_channel_profile(account_slug)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(db_path.parent, 0o700)
    conn = sqlite3.connect(str(db_path))
    if db_path.is_file():
        os.chmod(db_path, 0o600)
    now_fn = lambda: datetime.now(timezone.utc)
    outbox = Outbox(conn, clock=now_fn)
    sender = CareSender(outbox, _forbidden_api_http, "", QuotaConfig(), dry_run=True, clock=now_fn)
    pipeline = CarePipeline(
        outbox,
        sender,
        quiet_hours=4,
        clock=now_fn,
        channel_basic_id=profile.channel_basic_id,
    )
    pipeline.init_schema()
    return conn, outbox, pipeline


def notify_cos_escalation(
    *,
    customer_id: str,
    display_name: str,
    round_id: str,
    reason: str,
    coo_box: str = DEFAULT_COS_BOX,
    account_slug: str = "mooniex",
    screenshot_path: str | None = None,
    case_file: str | None = None,
) -> bool:
    """Deliver escalation letter from Care runner directly to COS."""
    try:
        profile = get_channel_profile(account_slug)
        if profile.account_slug == "black_liquidity":
            header = f"[BLACK LIQUIDITY Care Escalation ({profile.channel_basic_id}) · {display_name} ({customer_id}) · round {round_id}]"
            subj = f"bl care escalation: {display_name}"
        else:
            header = f"[น้องมูน Care Escalation · {display_name} ({customer_id}) · round {round_id}]"
            subj = f"care escalation: {display_name}"
        shot_line = f"\nChat Screenshot: {screenshot_path}" if screenshot_path else ""
        # The case file holds the whole chat and the pictures; the COS's unix user can open it.
        case_line = f"\nChat history + pictures (you can read these): {case_file}" if case_file else ""
        msg = f"{header}\n{reason.strip()}{shot_line}{case_line}"
        return _letter_to_cos(subj, msg, "blocker", coo_box)
    except Exception:  # noqa: BLE001
        return False


notify_coo_escalation = notify_cos_escalation


def _letter_to_cos(subject: str, body: str, kind: str, coo_box: str = DEFAULT_COS_BOX) -> bool:
    """A mailbox letter to the live COS session plus a pane wake, sent as `system/care-mooniex`
    (a systemd unit has no org identity, like content_intake_wake). An explicit `coo_box` keeps the
    `send_to_agy` route (supporting `host:box` such as `mac:project_head-164a50c1`); `coo` names the
    local mailbox and never reaches an AGY room."""
    if coo_box and coo_box != "coo":
        from tools import send_to_agy

        if ":" in coo_box:
            host_part, box_part = coo_box.split(":", 1)
            try:
                return bool(
                    send_to_agy.send(
                        box_part.strip(),
                        body,
                        from_box="care-mooniex",
                        host=host_part.strip(),
                    ).get("ok", True)
                )
            except Exception:  # noqa: BLE001
                pass
        else:
            try:
                res = send_to_agy.send(coo_box, body, from_box="care-mooniex")
                return bool(res.get("ok", True)) if isinstance(res, dict) else bool(res)
            except (Exception, SystemExit):  # noqa: BLE001
                try:
                    res = send_to_agy.send(coo_box, body, from_box="care-mooniex", host="mac")
                    return bool(res.get("ok", True)) if isinstance(res, dict) else bool(res)
                except (Exception, SystemExit):  # noqa: BLE001
                    pass
    from lib import mailbox
    from tools import agent_transport, mail_wake

    sid = agent_transport._active_session_id("coo")
    if not sid:
        return False
    mailbox.send("coo", sid, body, "system", "care-mooniex", kind=kind, subject=subject)
    mail_wake.wake(f"coo-{sid}", "CARE")
    return True


_letter_to_coo = _letter_to_cos


def notify_cos_alert(message: str, *, coo_box: str = DEFAULT_COS_BOX) -> None:
    try:
        _letter_to_cos("care sender alert", f"[CARE WINBOX SENDER ALERT] {message}", "blocker", coo_box)
    except Exception:  # noqa: BLE001
        pass


notify_coo_alert = notify_cos_alert


def cmd_gate(args: argparse.Namespace) -> int:
    acct = getattr(args, "account", "mooniex")
    conn, _outbox, pipeline = open_runtime(Path(args.db), account_slug=acct)
    try:
        gate = CareGate(pipeline, args.round_id, args.customer_id)
        if args.subcmd == "history":
            res = gate.call("history")
        elif args.subcmd == "media":
            res = gate.call("media", event_id=args.event_id)
        elif args.subcmd == "skip":
            res = gate.call("skip")
        elif args.subcmd == "reply":
            res = gate.call("reply", bubbles=args.text)
        elif args.subcmd == "escalate":
            kw: dict[str, Any] = {"reason": args.reason}
            if args.text:
                kw["bubbles"] = args.text
            res = gate.call("escalate", **kw)
            row = conn.execute(
                "SELECT display_name FROM care_queue WHERE round_id=? AND customer_id=? LIMIT 1",
                (args.round_id, args.customer_id),
            ).fetchone()
            dname = row[0] if row else args.customer_id
            res["coo_notified"] = notify_coo_escalation(
                customer_id=args.customer_id,
                display_name=dname,
                round_id=args.round_id,
                reason=args.reason,
                coo_box=args.cos_box,
                account_slug=acct,
            )
        else:
            raise ValueError(f"unknown gate subcmd {args.subcmd}")
        print(json.dumps({"ok": True, **res}, ensure_ascii=False, indent=2))
        return 0
    except Exception as exc:  # noqa: BLE001
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 1
    finally:
        conn.close()


def cmd_enqueue_operator(args: argparse.Namespace) -> int:
    """Trusted COO/CTO operator enqueue (e.g. CEO-approved payout amount + slip image)."""
    from tools.care_inbox import validate_reply_bubbles

    ok, errs = validate_reply_bubbles(args.text or [], ceo_approved_amount=args.ceo_approved_amount)
    if not ok and not args.slip_image:
        print(json.dumps({"ok": False, "errors": errs}, ensure_ascii=False), file=sys.stderr)
        return 2
    if args.text and not ok:
        print(json.dumps({"ok": False, "errors": errs}, ensure_ascii=False), file=sys.stderr)
        return 2

    payload: list[dict[str, str]] = []
    if args.slip_image:
        p = Path(args.slip_image)
        if not p.is_file():
            print(json.dumps({"ok": False, "error": f"slip_image_not_found:{p}"}), file=sys.stderr)
            return 2
        payload.append({"type": "image", "file_path": str(p.resolve())})
    for t in args.text or []:
        if t.strip():
            payload.append({"type": "text", "text": t.strip()})
    if not payload:
        print(json.dumps({"ok": False, "error": "empty_payload"}), file=sys.stderr)
        return 2

    acct = getattr(args, "account", "mooniex")
    profile = get_channel_profile(acct)
    conn, outbox, _ = open_runtime(Path(args.db), account_slug=acct)
    try:
        idem = args.idempotency_key or make_idempotency_key(
            profile.channel_basic_id,
            args.customer_id,
            args.display_name,
            datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ"),
        )
        from lib.care.outbound_facts import OutboundFactsBlockedError, notify_enqueue_blocked

        try:
            rid, created = outbox.enqueue(
                idempotency_key=idem,
                recipient_id=args.customer_id,
                recipient_display_name=args.display_name,
                message_kind="care_reply",
                payload=payload,
                reply_token=None,
                channel_basic_id=profile.channel_basic_id,
                author="cos",
            )
        except OutboundFactsBlockedError as exc:
            notify_enqueue_blocked("care_outbox_operator", exc, outbox=outbox, dedupe_key=idem)
            print(
                json.dumps(
                    {"ok": False, "error": str(exc), "code": "outbound_facts_blocked", "reasons": list(exc.reasons)},
                    ensure_ascii=False,
                ),
                file=sys.stderr,
            )
            return 2
        with conn:
            conn.execute(
                "UPDATE care_escalations SET state='resolved' WHERE customer_id=? AND state='pending'",
                (args.customer_id,),
            )
        print(json.dumps({"ok": True, "outbox_id": rid, "created": created, "items": len(payload)}, ensure_ascii=False, indent=2))
        return 0
    finally:
        conn.close()


# Stops the sender sets itself because of the LINE page. Any other reason was set by a person.
AUTO_UNLOCK_REASONS = ("logout", "captcha")
_UNLOCK_PROBE_FLAG = "care_unlock_probe_at"
_UNLOCK_PROBE_EVERY_S = 240
# A second captcha within a day waits for a person: unlocking again would keep provoking LINE.
_CAPTCHA_UNLOCK_FLAG = "care_captcha_unlock_at"
_CAPTCHA_UNLOCK_EVERY_S = 24 * 3600
_WAIT_ALERT_AFTER_S = 15 * 60
_STALE_SENDING_AFTER_S = 15 * 60


def _age_s(stamp: str | None, now: datetime) -> float:
    try:
        then = datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))
    except ValueError:
        return 0.0
    return (now - (then if then.tzinfo else then.replace(tzinfo=timezone.utc))).total_seconds()


def _stop_was_automatic(outbox: Any) -> bool:
    if outbox.get_flag(SENDER_ENABLED_FLAG) != "false":
        return False
    if outbox.get_flag(KILL_REASON_FLAG) not in AUTO_UNLOCK_REASONS:
        return False
    stamps = dict(
        outbox.conn.execute(
            "SELECT key, updated_at FROM care_state WHERE key IN (?, ?)", (SENDER_ENABLED_FLAG, KILL_REASON_FLAG)
        ).fetchall()
    )
    # The automatic stop writes both with one timestamp. A person's switch has its own.
    return stamps[KILL_REASON_FLAG] == stamps[SENDER_ENABLED_FLAG]


def probe_oa_tab(account_slug: str, *, local_cdp_port: int = 19285, winbox_cdp_port: int = 9285) -> bool:
    """True only when the tab is in chat.line.biz, signed in, on this channel. Types nothing."""
    profile = get_channel_profile(account_slug)
    cfg = BrowserSenderConfig(
        channel_basic_id=profile.channel_basic_id,
        channel_display_name=profile.channel_display_name,
        channel_name=profile.channel_account_name,
    )
    with WinboxPlaywrightDriver(
        local_cdp_port=local_cdp_port,
        winbox_cdp_port=winbox_cdp_port,
        bot_id=profile.bot_id,
        channel_basic_id=profile.channel_basic_id,
        channel_display_name=profile.channel_display_name,
        channel_account_name=profile.channel_account_name,
    ) as driver:
        snap = driver.get_page()
    insp = inspect_oa_dom(snap.html, snap.url)
    return (
        snap.url.startswith(f"https://chat.line.biz/{profile.bot_id}")
        and insp.page_state not in KILL_TRIGGERS
        and verify_channel(insp, cfg, profile.channel_basic_id)[0]
    )


def sender_housekeeping(
    outbox: Any,
    *,
    account_slug: str,
    notify_fn: Callable[[str], Any],
    probe_fn: Callable[[str], bool] | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Run before driving the tab. Never sends to a customer and never re-queues a row.

    1. A row left in `sending` may already have arrived: fail it for a person to check.
    2. Re-enable a sender that stopped itself, once the tab is confirmed back.
    3. Tell the COS once about each row that has waited over 15 minutes.
    """
    now = now or datetime.now(timezone.utc)
    result: dict[str, Any] = {"stale_sending": [], "unlocked": False, "waiting_alerted": []}

    for rid in outbox.stuck_sending():
        row = outbox.get(rid)
        if _age_s(row.get("sending_started_at") or row.get("updated_at"), now) > _STALE_SENDING_AFTER_S:
            outbox.mark_failed(rid, "stale_sending_needs_person")
            result["stale_sending"].append(rid)
    if result["stale_sending"]:
        notify_fn(
            f"[{account_slug}] outbox row(s) {result['stale_sending']} stopped mid-send. The message may have "
            "arrived, so it will not be resent. Please check the chat."
        )

    captcha_again = (
        outbox.get_flag(KILL_REASON_FLAG) == "captcha"
        and _age_s(outbox.get_flag(_CAPTCHA_UNLOCK_FLAG) or "1970-01-01", now) < _CAPTCHA_UNLOCK_EVERY_S
    )
    if not captcha_again and _stop_was_automatic(outbox) and _age_s(outbox.get_flag(_UNLOCK_PROBE_FLAG) or "1970-01-01", now) >= _UNLOCK_PROBE_EVERY_S:
        outbox.set_flag(_UNLOCK_PROBE_FLAG, now.isoformat())
        try:
            back = bool((probe_fn or probe_oa_tab)(account_slug))
        except Exception as exc:  # noqa: BLE001 -- not confirmed means stay locked
            print(f"care unlock probe failed: {type(exc).__name__}", file=sys.stderr)
            back = False
        if back and _stop_was_automatic(outbox):  # a person may have stopped it while we looked
            reason = outbox.get_flag(KILL_REASON_FLAG)
            if reason == "captcha":
                outbox.set_flag(_CAPTCHA_UNLOCK_FLAG, now.isoformat())
            outbox.set_flags({SENDER_ENABLED_FLAG: "true", KILL_REASON_FLAG: f"auto_reenabled:{reason}"})
            outbox.clear_flag(KILL_ALERT_FLAG)
            outbox.clear_flag(LOGOUT_ALERT_FLAG)
            outbox.clear_flag(WRONG_PAGE_ALERT_FLAG)
            result["unlocked"] = True

    for rid in outbox.pending():
        if _age_s(outbox.get(rid).get("created_at"), now) > _WAIT_ALERT_AFTER_S:
            if outbox.set_flag_once(f"care_wait_alerted:{rid}", now.isoformat()):
                result["waiting_alerted"].append(rid)
    if result["waiting_alerted"]:
        notify_fn(
            f"[{account_slug}] outbox row(s) {result['waiting_alerted']} waiting over 15 minutes to be sent. "
            f"If LINE is logged out: {RELAY_URL}"
        )
    return result


def drain_outbox_winbox(
    *,
    db_path: Path = DEFAULT_DB_PATH,
    live: bool = False,
    local_cdp_port: int = 19285,
    winbox_cdp_port: int = 9285,
    coo_box: str = DEFAULT_COO_BOX,
    account_slug: str = "mooniex",
    keep_tab_warm: bool = True,
    shared_session: Any | None = None,
) -> dict[str, Any]:
    """Drain queued/deferred `care_outbox` rows strictly through Winbox OA Manager (0 LINE API quota)."""
    profile = get_channel_profile(account_slug)
    conn, outbox, _ = open_runtime(db_path, account_slug=profile.account_slug)
    try:
        if live:
            sender_housekeeping(
                outbox, account_slug=profile.account_slug, notify_fn=lambda m: notify_coo_alert(m, coo_box=coo_box)
            )
        pending_ids = outbox.pending()
        enabled_flag = outbox.get_flag(SENDER_ENABLED_FLAG)
        if not pending_ids:
            return {"ok": True, "pending_count": 0, "outcomes": {}, "sender_enabled": enabled_flag != "false"}

        if enabled_flag == "false":
            return {
                "ok": False,
                "pending_count": len(pending_ids),
                "error": f"kill_switch_active:{outbox.get_flag(KILL_REASON_FLAG)}",
                "outcomes": {},
            }

        base_cfg = BrowserSenderConfig.from_dict(load_care_config())
        cfg = BrowserSenderConfig(
            channel_basic_id=profile.channel_basic_id,
            channel_display_name=profile.channel_display_name,
            channel_name=profile.channel_account_name,
            enabled=base_cfg.enabled,
            cdp_port=base_cfg.cdp_port,
            hourly_ceiling=base_cfg.hourly_ceiling,
            daily_ceiling=base_cfg.daily_ceiling,
            pacing=base_cfg.pacing,
        )
        outcomes: dict[int, str] = {}
        tab_switch_ms: float | None = None

        def _drain_with_driver(drv: Any) -> None:
            from lib.care.follow_events import CANCEL_REASON, is_followup_outbox, is_line_user_blocked

            bs = BrowserSender(
                outbox,
                drv,
                cfg=cfg,
                alert_coo=lambda m: notify_coo_alert(m, coo_box=coo_box),
                http=None,
                token=None,
                dry_run=not live,
                winbox_only=True,
            )
            for rid in pending_ids:
                try:
                    row_now = outbox.get(rid)
                    if (
                        row_now.get("state") in ("queued", "deferred")
                        and is_followup_outbox(conn, rid)
                        and is_line_user_blocked(
                            conn,
                            account_slug=profile.account_slug,
                            line_user_id=str(row_now.get("recipient_id") or ""),
                        )
                    ):
                        ts_cancel = datetime.now(timezone.utc).isoformat(timespec="microseconds")
                        with conn:
                            conn.execute(
                                "UPDATE care_outbox SET state='dropped', last_error=?, updated_at=? "
                                "WHERE id=? AND state IN ('queued','deferred')",
                                (CANCEL_REASON, ts_cancel, rid),
                            )
                        outcomes[rid] = CANCEL_REASON
                        continue
                    out = bs.process(rid)
                except Exception as exc:  # noqa: BLE001 -- one bad chat must not stop the queue
                    print(
                        f"care drain row {rid} failed: {type(exc).__name__}\n"
                        + "".join(traceback.format_tb(exc.__traceback__)),
                        file=sys.stderr,
                    )
                    state = outbox.get(rid)["state"]
                    if state == "sending":  # it may have arrived: never back into the queue
                        outbox.mark_failed(rid, "drain_exception_unconfirmed")
                    elif live and state in ("queued", "deferred"):
                        outbox.mark_deferred(rid, f"drain_exception:{type(exc).__name__}")
                    out = f"error:{type(exc).__name__}"
                outcomes[rid] = out
                if out.startswith("kill_switch_"):
                    break

        if shared_session is not None:
            driver, tab_switch_ms = shared_session.switch_channel(profile)
            _drain_with_driver(driver)
        else:
            with WinboxPlaywrightDriver(
                local_cdp_port=local_cdp_port,
                winbox_cdp_port=winbox_cdp_port,
                bot_id=profile.bot_id,
                channel_basic_id=cfg.channel_basic_id,
                channel_display_name=cfg.channel_display_name,
                channel_account_name=profile.channel_account_name,
                keep_tab_warm=keep_tab_warm,
            ) as driver:
                _drain_with_driver(driver)

        resp: dict[str, Any] = {
            "ok": all(v in ("sent_browser", "would_send_browser") for v in outcomes.values()),
            "live": live,
            "pending_count": len(pending_ids),
            "outcomes": outcomes,
            "kill_reason": outbox.get_flag(KILL_REASON_FLAG),
        }
        if tab_switch_ms is not None:
            resp["tab_switch_ms"] = tab_switch_ms
        return resp
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc)[:200]}
    finally:
        conn.close()


def cmd_drain(args: argparse.Namespace) -> int:
    res = drain_outbox_winbox(
        db_path=Path(args.db),
        live=args.live,
        local_cdp_port=args.cdp_port,
        coo_box=args.cos_box,
        account_slug=args.account,
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res.get("ok") else 1


def cmd_status(args: argparse.Namespace) -> int:
    conn, outbox, _ = open_runtime(Path(args.db), account_slug=args.account)
    try:
        counts = dict(conn.execute("SELECT state, count(*) FROM care_outbox GROUP BY state").fetchall())
        esc_pending = conn.execute("SELECT count(*) FROM care_escalations WHERE state='pending'").fetchone()[0]
        info = {
            "db": str(args.db),
            "sender_enabled": outbox.get_flag(SENDER_ENABLED_FLAG) != "false",
            "kill_reason": outbox.get_flag(KILL_REASON_FLAG),
            "kill_alerted": outbox.get_flag(KILL_ALERT_FLAG),
            "outbox_counts": counts,
            "stuck_sending_ids": outbox.stuck_sending(),
            "pending_ids": outbox.pending(),
            "pending_escalations": esc_pending,
        }
        print(json.dumps(info, ensure_ascii=False, indent=2))
        return 0
    finally:
        conn.close()


def cmd_reenable(args: argparse.Namespace) -> int:
    conn, outbox, _ = open_runtime(Path(args.db), account_slug=args.account)
    try:
        outbox.set_flag("care_sender_hold_20261203", "applied")
        manual_reenable_sender(outbox, operator_id=args.operator)
        print(json.dumps({"ok": True, "account": args.account, "reenabled_by": args.operator}, ensure_ascii=False))
        return 0
    finally:
        conn.close()


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="MoonieX Care Outbox & CareGate CLI (100% Winbox Outbound, 0 LINE Quota)")
    p.add_argument("--account", default="mooniex", help="Account slug: mooniex or black_liquidity")
    p.add_argument("--db", default=None)
    p.add_argument("--cos-box", "--coo-box", dest="cos_box", default=DEFAULT_COS_BOX)
    sub = p.add_subparsers(dest="subcmd", required=True)

    for gcmd in ("history", "skip"):
        sp = sub.add_parser(gcmd)
        sp.add_argument("--round-id", required=True)
        sp.add_argument("--customer-id", required=True)
        sp.set_defaults(func=cmd_gate)

    p_med = sub.add_parser("media")
    p_med.add_argument("--round-id", required=True)
    p_med.add_argument("--customer-id", required=True)
    p_med.add_argument("--event-id", required=True)
    p_med.set_defaults(func=cmd_gate)

    p_rep = sub.add_parser("reply")
    p_rep.add_argument("--round-id", required=True)
    p_rep.add_argument("--customer-id", required=True)
    p_rep.add_argument("--text", action="append", required=True)
    p_rep.set_defaults(func=cmd_gate)

    p_esc = sub.add_parser("escalate")
    p_esc.add_argument("--round-id", required=True)
    p_esc.add_argument("--customer-id", required=True)
    p_esc.add_argument("--reason", required=True)
    p_esc.add_argument("--text", action="append", default=[])
    p_esc.set_defaults(func=cmd_gate)

    p_op = sub.add_parser("enqueue-operator", help="COO/CTO enqueue (e.g. CEO-approved payout + slip image)")
    p_op.add_argument("--customer-id", required=True)
    p_op.add_argument("--display-name", required=True)
    p_op.add_argument("--text", action="append", default=[])
    p_op.add_argument("--slip-image", default=None)
    p_op.add_argument("--ceo-approved-amount", action="store_true")
    p_op.add_argument("--idempotency-key", default=None)
    p_op.set_defaults(func=cmd_enqueue_operator)

    p_dr = sub.add_parser("drain")
    p_dr.add_argument("--live", action="store_true", help="Send via winbox:9285 (default: dry-run check)")
    p_dr.add_argument("--cdp-port", type=int, default=19285)
    p_dr.set_defaults(func=cmd_drain)

    p_st = sub.add_parser("status")
    p_st.set_defaults(func=cmd_status)

    p_re = sub.add_parser("reenable")
    p_re.add_argument("--operator", required=True)
    p_re.set_defaults(func=cmd_reenable)

    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if not args.db:
        args.db = str(get_channel_profile(args.account).default_db_path)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
