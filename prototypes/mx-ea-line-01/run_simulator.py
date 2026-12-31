"""Deterministic offline CLI replay runner for MX-EA-LINE-01 Stage A."""

from __future__ import annotations

import json
import sys
import urllib.parse
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from mx_ea_line import AccountEnv, CommandState, IBStatus, OfflineSimulator  # noqa: E402


def run_all_scenarios() -> dict[str, object]:
    sim = OfflineSimulator()

    # 1. Mixed batch event split
    sess, pairing_flex = sim.router.issue_pairing_session(
        user_id="U_TESTER_A",
        broker_server="XMGlobal-MT5-Demo1",
        account_number="90001234",
        env=AccountEnv.DEMO,
    )
    acct = sim.router.complete_pairing(user_id="U_TESTER_A", code=sess.code)
    d1 = sim.send_webhook(
        [
            {"type": "message", "webhookEventId": "sim-buy", "timestamp": 1, "replyToken": "rt-1", "source": {"type": "user", "userId": "U_TESTER_A"}, "message": {"id": "m1", "type": "text", "text": "Buy"}},
            {"type": "message", "webhookEventId": "sim-close", "timestamp": 2, "replyToken": "rt-2", "source": {"type": "user", "userId": "U_TESTER_A"}, "message": {"id": "m2", "type": "text", "text": "Close All"}},
            {"type": "postback", "webhookEventId": "sim-status", "timestamp": 3, "replyToken": "rt-3", "source": {"type": "user", "userId": "U_TESTER_A"}, "postback": {"data": f"ns=mxea.v1&action=status&account_ref={acct.account_ref}"}},
        ]
    )

    # 2. Forged signature rejected before log
    logs_before = len(sim.router.logs)
    d2 = sim.send_webhook([], raw_override=b'{"bad":true}', signature="forged")
    forged_logged = len(sim.router.logs) > logs_before

    # 3. Action confirm + ACK idempotency
    d_issue = sim.send_webhook(
        [{"type": "postback", "webhookEventId": "sim-pause-issue", "timestamp": 4, "replyToken": "rt-4", "source": {"type": "user", "userId": "U_TESTER_A"}, "postback": {"data": f"ns=mxea.v1&action=pause_new_entries&account_ref={acct.account_ref}"}}]
    )
    params = dict(urllib.parse.parse_qsl(d_issue.ea_replies[0][1]["contents"]["footer"]["contents"][0]["action"]["data"]))
    d_c1 = sim.send_webhook(
        [{"type": "postback", "webhookEventId": "sim-pause-c1", "timestamp": 5, "replyToken": "rt-5", "source": {"type": "user", "userId": "U_TESTER_A"}, "postback": {"data": urllib.parse.urlencode(params)}}]
    )
    d_c2 = sim.send_webhook(
        [{"type": "postback", "webhookEventId": "sim-pause-c2", "timestamp": 6, "replyToken": "rt-6", "source": {"type": "user", "userId": "U_TESTER_A"}, "postback": {"data": urllib.parse.urlencode(params)}}]
    )
    cmd_pre_ack = sim.router.get_command(params["command_id"]).state.value
    cmd_post_ack, changed_ack, _ = sim.router.receive_ea_ack(params["command_id"], accepted=True)
    _, changed_dup_ack, _ = sim.router.receive_ea_ack(params["command_id"], accepted=True)

    # 4. Kill-switch OFF
    ks = sim.router.set_ea_enabled(False)

    return {
        "scenario_1_routing": {
            "care_events_intact": len(d1.care_events),
            "ea_replies": len(d1.ea_replies),
            "ea_commands_from_typed_chat": d1.ea_commands_triggered,
        },
        "scenario_2_forged_sig": {
            "http_status": d2.http_status,
            "reason": d2.reason,
            "logged_unverified_body": forged_logged,
        },
        "scenario_3_pairing_password_warning": "ห้ามส่งรหัสผ่าน MT5 ในแชท" in json.dumps(pairing_flex, ensure_ascii=False),
        "scenario_4_idempotency": {
            "first_confirm_triggered": d_c1.ea_commands_triggered,
            "duplicate_confirm_triggered": d_c2.ea_commands_triggered,
            "state_before_ack": cmd_pre_ack,
            "state_after_ack": cmd_post_ack.state.value,
            "first_ack_transitioned": changed_ack,
            "duplicate_ack_transitioned": changed_dup_ack,
            "no_success_before_ack": cmd_pre_ack == CommandState.PENDING.value,
        },
        "scenario_5_kill_switch": ks,
        "ib_status_vs_ownership": {
            "ib_status": acct.ib_status.value,
            "ownership_verified": acct.ownership_verified,
            "expected_ib_verified": acct.ib_status == IBStatus.VERIFIED,
        },
    }


if __name__ == "__main__":
    print(json.dumps(run_all_scenarios(), ensure_ascii=False, indent=2))
