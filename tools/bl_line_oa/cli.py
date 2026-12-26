"""CLI & 2-Gear Standby Runner for BLACK LIQUIDITY LINE OA (`@484hmkqs` · `winbox:9285`).

Commands:
    python -m tools.bl_line_oa probe [--open-all] [--limit 10]
    python -m tools.bl_line_oa run [--live] [--gear2-seconds 1200] [--gear2-interval 18]
    python -m tools.bl_line_oa test-text "<customer message>"
    python -m tools.bl_line_oa status

2-Gear Operation:
- Gear 1 (Periodic Sweep): triggered every 3 minutes `07:00-23:30 Asia/Bangkok` by
  `org-bl-line-oa.timer`. Checks `.list-group-item-chat` sidebar rows; opens only unread
  or preview-changed/unseeded threads (`0` AI tokens when idle).
- Gear 2 (Active Standby): whenever a customer conversation is active (received an inbound
  turn or just received our reply), polls every ~15-20s for 20 minutes (releasing
  `home:winbox:9285` between ticks while holding `<state_dir>/runner.lock` so overlapping
  timer ticks exit cleanly in 0s).
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import json
import os
from pathlib import Path
import sys
import time
from typing import Any, Callable, Iterator, Mapping, Sequence
from zoneinfo import ZoneInfo

from tools.bl_dm.cli import deliver_coo_escalation_alert, resolve_coo_recipient
from tools.bl_line_oa import BL_BASIC_ID, BL_BOT_ID, BL_DISPLAY_NAME
from tools.bl_line_oa.browser import (
    BlLineOaBrowser,
    LineOaHazardError,
    LineOaLiveGateBlocked,
    LineOaRefused,
    LineOaThreadState,
    check_live_gate,
)
from tools.bl_line_oa.engine import (
    LineOaMessage,
    plan_bl_line_oa_turn,
    validate_bl_line_oa_bubbles,
)
from tools.bl_line_oa.ledger import (
    DEFAULT_STATE_DIR,
    BlLineOaLedger,
    load_private_vars,
    message_hash,
    utc_iso,
    utc_now,
    validate_state_dir,
)
from tools.home_lock import HomeLockHeld

TH_TZ = ZoneInfo("Asia/Bangkok")
DEFAULT_COS_RECIPIENT = "coo"
DEFAULT_COO_RECIPIENT = DEFAULT_COS_RECIPIENT

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_LOCK_HELD = 2
EXIT_HAZARD = 4
EXIT_LIVE_REFUSED = 5


def is_within_operating_hours(now: datetime | None = None) -> bool:
    """Operating window: `07:00-23:35 Asia/Bangkok`."""
    local = (now or utc_now()).astimezone(TH_TZ)
    hm = (local.hour, local.minute)
    return (7, 0) <= hm <= (23, 35)


@contextmanager
def single_instance_runner_lock(state_dir: Path) -> Iterator[bool]:
    """Non-blocking `flock` on `<state_dir>/runner.lock` so Gear-1 timer ticks exit cleanly
    while an active Gear-2 20-minute standby process is already polling."""
    state_dir.mkdir(parents=True, exist_ok=True)
    lock_path = state_dir / "runner.lock"
    fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o600)
    acquired = False
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            acquired = True
            os.ftruncate(fd, 0)
            os.write(fd, f"{os.getpid()} {utc_iso()}\n".encode("utf-8"))
        except BlockingIOError:
            acquired = False
        yield acquired
    finally:
        if acquired:
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            except OSError:
                pass
        os.close(fd)


def normalize_sidebar_preview(raw: str | None) -> str:
    return " ".join(str(raw or "").split()).strip().casefold()


def should_inspect_sidebar_row(row: Mapping[str, Any], ledger: BlLineOaLedger) -> bool:
    """Inspect a sidebar row if `unread > 0`, OR never seeded in SQLite yet, OR sidebar preview changed."""
    unread = int(row.get("unread") or 0)
    if unread > 0:
        return True
    dname = str(row.get("display_name") or "").strip()
    if not dname:
        return False
    rec = ledger.get_thread(display_name=dname)
    if rec is None:
        return True
    cur_prev = normalize_sidebar_preview(row.get("preview"))
    if not cur_prev:
        return False
    prev_recorded = normalize_sidebar_preview(rec.get("last_sidebar_preview"))
    return cur_prev != prev_recorded


def format_line_oa_cos_alert(
    *,
    display_name: str,
    chat_id: str,
    latest_message: str,
    stage: str,
    reason: str,
    facts: Mapping[str, Any],
    messages: Sequence[LineOaMessage],
) -> str:
    transcript_lines: list[str] = []
    for m in list(messages)[-10:]:
        who = "ADMIN" if m.direction == "out" else "CUSTOMER"
        body = (m.text or "").strip() or f"[{m.kind}]"
        ts_part = f" ({m.time})" if m.time else ""
        transcript_lines.append(f"  [{who}{ts_part}] {body}")
    transcript = "\n".join(transcript_lines) if transcript_lines else "  (empty)"
    chat_url = f"https://chat.line.biz/{BL_BOT_ID}/chat/{chat_id}" if chat_id else f"https://chat.line.biz/{BL_BOT_ID}"

    return (
        f"[BL LINE OA AUTO-ESCALATION -> COO] {BL_DISPLAY_NAME} ({BL_BASIC_ID}) — reply held (zero guessing)\n"
        f"- Customer Display Name: {display_name}\n"
        f"- Chat ID / URL: {chat_id or '(sidebar)'} · {chat_url}\n"
        f"- Stage / Reason: {stage} ({reason})\n"
        f"- Facts: {json.dumps(dict(facts or {}), ensure_ascii=False, sort_keys=True)}\n"
        f"- Latest Customer Message: {latest_message or '[non-text media attachment]'}\n"
        "- Recent Thread Transcript:\n"
        f"{transcript}"
    )


def process_opened_thread(
    state: LineOaThreadState,
    *,
    sidebar_preview: str,
    ledger: BlLineOaLedger,
    browser: Any,
    private_vars: Mapping[str, str],
    live: bool,
    gear2_seconds: int = 1200,
    coo_recipient: str | None = None,
    coo_notifier: Callable[[str], dict[str, Any]] | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Evaluate one opened `LineOaThreadState`: seed/skip if already answered, reply, or escalate to COO."""
    ref_now = (now or utc_now()).astimezone(timezone.utc)
    now_str = utc_iso(ref_now)
    dname = state.display_name.strip()
    ckey = state.chat_key
    base: dict[str, Any] = {
        "display_name": dname,
        "chat_id": state.chat_id,
        "chat_key": ckey,
        "exists": state.exists,
    }

    if not state.exists or not state.messages:
        return {**base, "action": "none", "reason": state.detail or "empty_thread"}

    last_msg = state.messages[-1]
    last_hash = message_hash(ckey, last_msg.direction, last_msg.text or f"[{last_msg.kind}]", last_msg.msg_id)
    eff_preview = (sidebar_preview or last_msg.text or f"[{last_msg.kind}]").strip()

    # 1. Existing chat safety: if the latest message in the thread is ALREADY from our OA admin
    #    (e.g. COO manually answered the trader), record watermark and NEVER double-reply!
    if last_msg.direction == "out":
        ledger.upsert_thread(
            chat_key=ckey,
            chat_id=state.chat_id or None,
            display_name=dname,
            last_msg_direction="out",
            last_msg_id=last_msg.msg_id,
            last_msg_hash=last_hash,
            last_sidebar_preview=eff_preview,
            needs_human=False,
            needs_human_reason="",
            now_iso=now_str,
        )
        return {**base, "action": "none", "reason": "already_replied"}

    # 2. Inbound customer turn -> record inbound watermark and arm Gear-2 active standby window!
    peer_text = state.newest_peer_text
    inbound_hash = message_hash(
        ckey,
        "in",
        peer_text or f"[{last_msg.kind}]",
        last_msg.msg_id,
    )
    ledger.upsert_thread(
        chat_key=ckey,
        chat_id=state.chat_id or None,
        display_name=dname,
        last_msg_direction="in",
        last_msg_id=last_msg.msg_id,
        last_msg_hash=inbound_hash,
        last_sidebar_preview=eff_preview,
        now_iso=now_str,
    )
    if live and not browser.dry_run:
        ledger.record_message(
            chat_key=ckey,
            display_name=dname,
            direction="in",
            text=peer_text or f"[{last_msg.kind}]",
            msg_id=last_msg.msg_id,
            msg_hash=inbound_hash,
            status="received",
            created_at=now_str,
        )
    if gear2_seconds > 0:
        ledger.mark_active_standby(ckey, duration_s=gear2_seconds, now=ref_now)

    decision = plan_bl_line_oa_turn(state.messages, private_vars=private_vars)
    if decision.action == "skip":
        return {
            **base,
            "action": "none",
            "reason": decision.reason or decision.stage,
            "stage": decision.stage,
        }

    if decision.action == "needs_human":
        reason = decision.reason or decision.stage or "needs_human"
        ledger.upsert_thread(
            chat_key=ckey,
            chat_id=state.chat_id or None,
            display_name=dname,
            last_msg_direction="in",
            last_msg_id=last_msg.msg_id,
            last_msg_hash=inbound_hash,
            last_sidebar_preview=eff_preview,
            stage=decision.stage,
            broker=decision.broker or None,
            needs_human=True,
            needs_human_reason=reason,
            now_iso=now_str,
        )
        esc_mode = "live" if (live and not browser.dry_run) else "dry_run"
        eff_coo = (
            coo_recipient
            or os.environ.get("BL_LINE_OA_COS_RECIPIENT")
            or os.environ.get("BL_LINE_OA_COO_RECIPIENT")
            or DEFAULT_COS_RECIPIENT
        ).strip()

        if ledger.has_escalation(chat_key=ckey, msg_hash=inbound_hash, mode=esc_mode):
            return {
                **base,
                "action": "needs_human",
                "stage": decision.stage,
                "reason": reason,
                "coo_escalated": False,
                "coo_escalation_deduped": True,
            }

        if esc_mode == "dry_run":
            box, host = resolve_coo_recipient(eff_coo, allow_remote_scan=False)
            target_label = f"{host}:{box}" if host else box
            ledger.record_escalation(
                chat_key=ckey,
                display_name=dname,
                msg_hash=inbound_hash,
                stage=decision.stage,
                reason=reason,
                mode="dry_run",
                coo_recipient=target_label,
                delivered=False,
                delivery_detail="dry_run",
                created_at=now_str,
            )
            return {
                **base,
                "action": "needs_human",
                "stage": decision.stage,
                "reason": reason,
                "coo_escalated": False,
                "coo_would_escalate": True,
                "coo_escalation_deduped": False,
                "coo_recipient": target_label,
            }

        alert_body = format_line_oa_coo_alert(
            display_name=dname,
            chat_id=state.chat_id,
            latest_message=peer_text,
            stage=decision.stage,
            reason=reason,
            facts=decision.facts,
            messages=state.messages,
        )
        if coo_notifier is not None:
            delivery = coo_notifier(alert_body)
        else:
            delivery = deliver_coo_escalation_alert(
                alert_body,
                explicit_recipient=eff_coo,
                snippet=(peer_text or reason)[:140],
            )
        ledger.record_escalation(
            chat_key=ckey,
            display_name=dname,
            msg_hash=inbound_hash,
            stage=decision.stage,
            reason=reason,
            mode="live",
            coo_recipient=str(delivery.get("recipient") or eff_coo),
            delivered=bool(delivery.get("delivered")),
            delivery_detail=str(delivery.get("detail") or ""),
            created_at=now_str,
        )
        delivered_ok = bool(delivery.get("delivered"))
        handoff_sent = False
        if decision.stage == "escalate_sponsor_handoff" and delivered_ok and decision.bubbles:
            # Hardcoded CEO handoff constant (not model output); skip brand regex because
            # CEO-approved sponsor text names คุณกอล์ฟ.
            handoff_bubbles = list(decision.bubbles)
            send_res = browser.send_bubbles(dname, handoff_bubbles)
            handoff_sent = True
            last_hb = handoff_bubbles[-1]
            for hb in handoff_bubbles:
                ledger.record_message(
                    chat_key=ckey,
                    display_name=dname,
                    direction="out",
                    text=hb,
                    status=str(send_res.get("status") or "sent"),
                    created_at=now_str,
                )
            ledger.upsert_thread(
                chat_key=ckey,
                chat_id=state.chat_id or None,
                display_name=dname,
                last_sidebar_preview=last_hb,
                stage=decision.stage,
                broker=decision.broker or None,
                needs_human=True,
                needs_human_reason=reason,
                now_iso=now_str,
            )
        return {
            **base,
            "action": "needs_human",
            "stage": decision.stage,
            "reason": reason,
            "coo_escalated": delivered_ok,
            "coo_escalation_deduped": False,
            "coo_recipient": str(delivery.get("recipient") or eff_coo),
            "handoff_sent": handoff_sent,
        }

    # 3. Validate planned bubbles against hard BLACK LIQUIDITY brand-isolation & compliance rules
    bubbles = list(decision.bubbles)
    violations = validate_bl_line_oa_bubbles(bubbles)
    if violations:
        v_reason = "validation_failed:" + ",".join(violations)
        ledger.upsert_thread(
            chat_key=ckey,
            chat_id=state.chat_id or None,
            display_name=dname,
            last_sidebar_preview=eff_preview,
            stage=decision.stage,
            needs_human=True,
            needs_human_reason=v_reason,
            now_iso=now_str,
        )
        return {
            **base,
            "action": "needs_human",
            "stage": decision.stage,
            "reason": v_reason,
        }

    if not live or browser.dry_run:
        return {
            **base,
            "action": "would_reply",
            "stage": decision.stage,
            "broker": decision.broker,
            "bubbles": bubbles,
        }

    send_res = browser.send_bubbles(dname, bubbles)
    last_bubble = bubbles[-1]
    out_hash = message_hash(ckey, "out", last_bubble, "")
    for b in bubbles:
        ledger.record_message(
            chat_key=ckey,
            display_name=dname,
            direction="out",
            text=b,
            status=str(send_res.get("status") or "sent"),
            created_at=now_str,
        )
    ledger.upsert_thread(
        chat_key=ckey,
        chat_id=state.chat_id or None,
        display_name=dname,
        last_msg_direction="out",
        last_msg_hash=out_hash,
        last_sidebar_preview=last_bubble,
        stage=decision.stage,
        broker=decision.broker or None,
        needs_human=False,
        needs_human_reason="",
        now_iso=now_str,
    )
    if gear2_seconds > 0:
        ledger.mark_active_standby(ckey, duration_s=gear2_seconds, now=ref_now)

    return {
        **base,
        "action": "replied",
        "stage": decision.stage,
        "broker": decision.broker,
        "bubbles": bubbles,
        "sent_count": int(send_res.get("sent_count") or len(bubbles)),
    }


def run_single_sweep(
    *,
    ledger: BlLineOaLedger,
    browser_factory: Callable[[bool], Any],
    private_vars: Mapping[str, str],
    live: bool,
    limit: int = 15,
    gear2_seconds: int = 1200,
    keep_tab_warm: bool = False,
    coo_recipient: str | None = None,
    coo_notifier: Callable[[str], dict[str, Any]] | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Execute one inbox poll tick (acquiring and releasing `home:winbox:9285` cleanly within the tick)."""
    handled: list[dict[str, Any]] = []
    with browser_factory(keep_tab_warm) as browser:
        rows = browser.list_threads(limit=limit)
        for row in rows:
            if not should_inspect_sidebar_row(row, ledger):
                continue
            dname = str(row.get("display_name") or "").strip()
            state = browser.read_thread(dname, unread_hint=int(row.get("unread") or 0))
            res = process_opened_thread(
                state,
                sidebar_preview=str(row.get("preview") or ""),
                ledger=ledger,
                browser=browser,
                private_vars=private_vars,
                live=live,
                gear2_seconds=gear2_seconds,
                coo_recipient=coo_recipient,
                coo_notifier=coo_notifier,
                now=now,
            )
            handled.append(res)
        return {
            "sidebar_count": len(rows),
            "inspected_count": len(handled),
            "replied_count": sum(1 for h in handled if h.get("action") in ("replied", "would_reply")),
            "needs_human_count": sum(1 for h in handled if h.get("action") == "needs_human"),
            "handled": handled,
        }


def run_two_gear_responder(
    *,
    ledger: BlLineOaLedger,
    browser_factory: Callable[[bool], Any],
    private_vars: Mapping[str, str],
    live: bool = False,
    limit: int = 15,
    gear2_seconds: int = 1200,
    gear2_interval_s: float = 18.0,
    max_gear2_ticks: int | None = None,
    coo_recipient: str | None = None,
    coo_notifier: Callable[[str], dict[str, Any]] | None = None,
    clock_fn: Callable[[], datetime] = utc_now,
    sleep_fn: Callable[[float], None] = time.sleep,
    ignore_hours: bool = False,
) -> dict[str, Any]:
    """Run Gear 1 sweep, then seamlessly enter Gear 2 (15-20s rapid standby for 20m) if any thread is active."""
    now0 = clock_fn()
    if not ignore_hours and not is_within_operating_hours(now0):
        return {
            "ok": True,
            "mode": "live" if live else "dry_run",
            "skipped": "quiet_hours",
            "gear1": None,
            "gear2_ticks": 0,
        }

    # Gear 1 sweep: keep tab warm only if live Gear-2 standby is enabled and threads may stay active
    g1 = run_single_sweep(
        ledger=ledger,
        browser_factory=browser_factory,
        private_vars=private_vars,
        live=live,
        limit=limit,
        gear2_seconds=gear2_seconds if live else 0,
        keep_tab_warm=bool(live and gear2_seconds > 0),
        coo_recipient=coo_recipient,
        coo_notifier=coo_notifier,
        now=now0,
    )

    gear2_summaries: list[dict[str, Any]] = []
    ticks = 0
    if live and gear2_seconds > 0:
        while True:
            now_tick = clock_fn()
            if not ignore_hours and not is_within_operating_hours(now_tick):
                break
            active = ledger.list_active_standby_threads(now=now_tick)
            if not active:
                break
            if max_gear2_ticks is not None and ticks >= max_gear2_ticks:
                break

            sleep_fn(max(1.0, float(gear2_interval_s)))
            ticks += 1
            now_after_sleep = clock_fn()
            still_active = bool(ledger.list_active_standby_threads(now=now_after_sleep))
            try:
                g2 = run_single_sweep(
                    ledger=ledger,
                    browser_factory=browser_factory,
                    private_vars=private_vars,
                    live=live,
                    limit=limit,
                    gear2_seconds=gear2_seconds,
                    keep_tab_warm=still_active,
                    coo_recipient=coo_recipient,
                    coo_notifier=coo_notifier,
                    now=now_after_sleep,
                )
                gear2_summaries.append(g2)
            except HomeLockHeld:
                # Another winbox:9285 job (e.g. @mooniex Care) is using the home lock right now;
                # yield this 18s tick gracefully and check again on the next tick!
                gear2_summaries.append({"yielded": "home_lock_held"})

        # Final tidy close of the warm BL tab once Gear-2 standby exits
        try:
            with browser_factory(False):
                pass
        except Exception:
            pass

    return {
        "ok": True,
        "generated_at": utc_iso(clock_fn()),
        "mode": "live" if live else "dry_run",
        "gear1": g1,
        "gear2_ticks": ticks,
        "gear2_replied_count": sum(int(s.get("replied_count") or 0) for s in gear2_summaries),
        "active_standby_remaining": len(ledger.list_active_standby_threads(now=clock_fn())),
    }


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="bl_line_oa",
        description="BLACK LIQUIDITY LINE OA (@484hmkqs) 2-Gear LuNar Responder on winbox:9285",
    )
    p.add_argument("--state-dir", default=str(DEFAULT_STATE_DIR))
    p.add_argument("--cdp-port", type=int, default=19285, help="local tunnel port -> winbox:9285")
    p.add_argument("--winbox-port", type=int, default=9285)
    sub = p.add_subparsers(dest="command", required=True)

    pr = sub.add_parser("probe", help="100% read-only probe of winbox:9285 BLACK LIQUIDITY LINE OA")
    pr.add_argument("--limit", type=int, default=10)
    pr.add_argument("--open-all", action="store_true", help="also read each visible thread's bubbles")

    rn = sub.add_parser("run", help="run Gear-1 sweep + Gear-2 20m active standby (dry-run unless --live)")
    rn.add_argument("--live", action="store_true", help="enable live replies (requires BL_LINE_OA_LIVE=1 & LIVE_APPROVED)")
    rn.add_argument("--limit", type=int, default=15)
    rn.add_argument("--gear2-seconds", type=int, default=1200, help="Gear-2 active standby window (default 1200s = 20m; 0 disables)")
    rn.add_argument("--gear2-interval", type=float, default=18.0, help="Gear-2 poll interval in seconds (default 18s)")
    rn.add_argument("--max-gear2-ticks", type=int, default=None)
    rn.add_argument("--cos-recipient", "--coo-recipient", dest="cos_recipient", default=None, help=f"COS mailbox or AGY box (default {DEFAULT_COS_RECIPIENT})")
    rn.add_argument("--ignore-hours", action="store_true", help="bypass 07:00-23:35 TH operating window check")

    tt = sub.add_parser("test-text", help="offline classification & bubble plan for one customer message")
    tt.add_argument("text")

    sub.add_parser("status", help="show SQLite thread watermarks, active Gear-2 standby threads, and escalations")
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    state_dir = validate_state_dir(args.state_dir)

    if args.command == "test-text":
        pvars = load_private_vars(state_dir)
        dec = plan_bl_line_oa_turn([{"direction": "in", "text": args.text}], private_vars=pvars)
        violations = validate_bl_line_oa_bubbles(dec.bubbles) if dec.bubbles else []
        print(json.dumps({**dec.to_dict(), "violations": violations}, ensure_ascii=False, indent=2))
        return EXIT_OK if not violations else EXIT_ERROR

    if args.command == "status":
        with BlLineOaLedger(state_dir) as ledger:
            out = {
                "state_dir": str(state_dir),
                "live_gate": dict(zip(("ok", "refusal"), check_live_gate(state_dir))),
                "active_standby_threads": ledger.list_active_standby_threads(),
                "threads": ledger.list_threads(),
                "escalations": ledger.list_escalations(),
            }
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return EXIT_OK

    if args.command == "probe":
        ok_gate, refusal = check_live_gate(state_dir)
        try:
            with BlLineOaBrowser(
                local_cdp_port=args.cdp_port,
                winbox_cdp_port=args.winbox_port,
                state_dir=state_dir,
                dry_run=True,
                keep_tab_warm=False,
            ) as browser:
                rows = browser.list_threads(limit=args.limit)
                opened: list[dict[str, Any]] = []
                if args.open_all:
                    for r in rows:
                        st = browser.read_thread(str(r["display_name"]), unread_hint=int(r.get("unread") or 0))
                        opened.append(st.to_dict())
                print(
                    json.dumps(
                        {
                            "ok": True,
                            "bot_id": BL_BOT_ID,
                            "basic_id": BL_BASIC_ID,
                            "channel": BL_DISPLAY_NAME,
                            "live_gate": {"ok": ok_gate, "refusal": refusal},
                            "thread_count": len(rows),
                            "threads": rows,
                            "opened_threads": opened,
                            "sent": 0,
                        },
                        ensure_ascii=False,
                        indent=2,
                    )
                )
                return EXIT_OK
        except HomeLockHeld as exc:
            print(json.dumps({"ok": False, "error": f"HomeLockHeld: {exc}"}))
            return EXIT_LOCK_HELD
        except LineOaHazardError as exc:
            print(json.dumps({"ok": False, "error": f"LineOaHazardError: {exc}"}))
            return EXIT_HAZARD
        except Exception as exc:
            print(json.dumps({"ok": False, "error": f"{type(exc).__name__}: {exc}"}))
            return EXIT_ERROR

    if args.command == "run":
        if args.live:
            ok_gate, refusal = check_live_gate(state_dir)
            if not ok_gate:
                print(json.dumps({"ok": False, "error": f"live_refused: {refusal}"}))
                return EXIT_LIVE_REFUSED

        with single_instance_runner_lock(state_dir) as acquired:
            if not acquired:
                print(json.dumps({"ok": True, "skipped": "gear2_already_running"}))
                return EXIT_OK

            pvars = load_private_vars(state_dir)
            with BlLineOaLedger(state_dir) as ledger:
                def _mk_browser(keep_warm: bool) -> BlLineOaBrowser:
                    return BlLineOaBrowser(
                        local_cdp_port=args.cdp_port,
                        winbox_cdp_port=args.winbox_port,
                        state_dir=state_dir,
                        dry_run=not args.live,
                        keep_tab_warm=keep_warm,
                    )

                try:
                    res = run_two_gear_responder(
                        ledger=ledger,
                        browser_factory=_mk_browser,
                        private_vars=pvars,
                        live=bool(args.live),
                        limit=args.limit,
                        gear2_seconds=args.gear2_seconds,
                        gear2_interval_s=args.gear2_interval,
                        max_gear2_ticks=args.max_gear2_ticks,
                        coo_recipient=args.cos_recipient,
                        ignore_hours=bool(args.ignore_hours),
                    )
                    print(json.dumps(res, ensure_ascii=False, indent=2))
                    return EXIT_OK
                except HomeLockHeld as exc:
                    print(json.dumps({"ok": False, "error": f"HomeLockHeld: {exc}"}))
                    return EXIT_LOCK_HELD
                except LineOaLiveGateBlocked as exc:
                    print(json.dumps({"ok": False, "error": f"LineOaLiveGateBlocked: {exc}"}))
                    return EXIT_LIVE_REFUSED
                except LineOaHazardError as exc:
                    print(json.dumps({"ok": False, "error": f"LineOaHazardError: {exc}"}))
                    return EXIT_HAZARD
                except LineOaRefused as exc:
                    print(json.dumps({"ok": False, "error": f"LineOaRefused: {exc}"}))
                    return EXIT_ERROR

    return EXIT_ERROR


# Legacy aliases kept until Phase C completes (O-20261227-0235-6bba).
format_line_oa_coo_alert = format_line_oa_cos_alert


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
