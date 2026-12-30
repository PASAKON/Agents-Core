"""MX-EA-LINE-01 Mandatory Suite 4: Dedup, Double-Tap, Expiry, ACK, Offline & Account Switch."""

from __future__ import annotations

import concurrent.futures
import json
import sys
import urllib.parse
from pathlib import Path

import pytest

PROTO_ROOT = Path(__file__).resolve().parent.parent / "prototypes" / "mx-ea-line-01"
if str(PROTO_ROOT) not in sys.path:
    sys.path.insert(0, str(PROTO_ROOT))

from mx_ea_line import AccountEnv, AccountSnapshot, CommandState, OfflineSimulator  # noqa: E402
from mx_ea_line.flex_messages import build_execution_result_flex  # noqa: E402
from mx_ea_line.models import InvalidStateTransition  # noqa: E402


def _extract_postback_data(flex: dict, button_idx: int = 0) -> dict[str, str]:
    btn = flex["contents"]["footer"]["contents"][button_idx]
    return dict(urllib.parse.parse_qsl(btn["action"]["data"]))


def _setup_verified_user(sim: OfflineSimulator, *, server: str = "XMGlobal-MT5-Demo1", acct_num: str = "90001234", env: AccountEnv = AccountEnv.DEMO) -> str:
    sess, _ = sim.router.issue_pairing_session(
        user_id="U_TESTER_A",
        broker_server=server,
        account_number=acct_num,
        env=env,
    )
    acct = sim.router.complete_pairing(user_id="U_TESTER_A", code=sess.code)
    return acct.account_ref


def _issue_pause(sim: OfflineSimulator, acc_ref: str, event_id: str) -> dict[str, str]:
    dec = sim.send_webhook(
        [{
            "type": "postback",
            "webhookEventId": event_id,
            "timestamp": 1,
            "replyToken": f"rt-{event_id}",
            "source": {"type": "user", "userId": "U_TESTER_A"},
            "postback": {"data": f"ns=mxea.v1&action=pause_new_entries&account_ref={acc_ref}"},
        }]
    )
    return _extract_postback_data(dec.ea_replies[0][1], 0)


def test_redelivery_and_concurrent_double_tap_execute_at_most_once():
    sim = OfflineSimulator()
    acc_ref = _setup_verified_user(sim)
    confirm_params = _issue_pause(sim, acc_ref, "ev-issue-1")
    confirm_data = urllib.parse.urlencode(confirm_params)

    ev_same = {
        "type": "postback",
        "webhookEventId": "ev-confirm-dup",
        "timestamp": 2,
        "replyToken": "rt-c",
        "source": {"type": "user", "userId": "U_TESTER_A"},
        "postback": {"data": confirm_data},
    }
    d1 = sim.send_webhook([ev_same])
    d2 = sim.send_webhook([ev_same])
    assert d1.ea_commands_triggered == 1
    assert d2.ea_commands_triggered == 0
    assert d2.deduplicated_event_ids == ["ev-confirm-dup"]

    def send_tap(idx: int) -> int:
        d = sim.send_webhook(
            [{
                "type": "postback",
                "webhookEventId": f"ev-tap-{idx}",
                "timestamp": 3,
                "replyToken": f"rt-tap-{idx}",
                "source": {"type": "user", "userId": "U_TESTER_A"},
                "postback": {"data": confirm_data},
            }]
        )
        return d.ea_commands_triggered

    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(send_tap, range(6)))
    assert sum(results) == 0

    cmd = sim.router.get_command(confirm_params["command_id"])
    assert cmd is not None
    assert cmd.executed_count == 1
    assert cmd.state == CommandState.PENDING
    assert cmd.can_report_success() is False
    pending_flex = build_execution_result_flex(command=cmd, now_ts=sim.clock.now())
    assert "ยังไม่สำเร็จจนกว่าจะได้รับ ACK" in json.dumps(pending_flex, ensure_ascii=False)

    cmd_after, changed1, ok_flex = sim.router.receive_ea_ack(cmd.command_id, accepted=True)
    cmd_dup, changed2, _ = sim.router.receive_ea_ack(cmd.command_id, accepted=True)
    assert changed1 is True
    assert changed2 is False
    assert cmd_after.state == CommandState.ACKNOWLEDGED
    assert cmd_dup.state == CommandState.ACKNOWLEDGED
    assert "สำเร็จ (acknowledged)" in ok_flex["altText"]

    with pytest.raises(InvalidStateTransition):
        cmd_after.transition(CommandState.PENDING, now_ts=sim.clock.now())


def test_cancel_and_60s_expiry_prevent_execution():
    sim = OfflineSimulator()
    acc_ref = _setup_verified_user(sim)

    p1 = _issue_pause(sim, acc_ref, "ev-cancel-issue")
    dec_issue = sim.send_webhook(
        [{
            "type": "postback",
            "webhookEventId": "ev-cancel-tap",
            "timestamp": 2,
            "replyToken": "rt-cancel",
            "source": {"type": "user", "userId": "U_TESTER_A"},
            "postback": {"data": f"ns=mxea.v1&action=cancel_command&command_id={p1['command_id']}&nonce={p1['nonce']}"},
        }]
    )
    assert "ยกเลิก" in dec_issue.ea_replies[0][1]["altText"]
    dec_late = sim.send_webhook(
        [{
            "type": "postback",
            "webhookEventId": "ev-late-confirm-after-cancel",
            "timestamp": 3,
            "replyToken": "rt-late",
            "source": {"type": "user", "userId": "U_TESTER_A"},
            "postback": {"data": urllib.parse.urlencode(p1)},
        }]
    )
    assert dec_late.ea_commands_triggered == 0
    assert sim.router.get_command(p1["command_id"]).state == CommandState.CANCELLED

    p2 = _issue_pause(sim, acc_ref, "ev-exp-issue")
    sim.clock.advance(61)
    dec_exp = sim.send_webhook(
        [{
            "type": "postback",
            "webhookEventId": "ev-exp-confirm",
            "timestamp": 4,
            "replyToken": "rt-exp",
            "source": {"type": "user", "userId": "U_TESTER_A"},
            "postback": {"data": urllib.parse.urlencode(p2)},
        }]
    )
    assert dec_exp.ea_commands_triggered == 0
    assert dec_exp.rejected_ea_events[0]["reason"] == "expired_60s"
    assert sim.router.get_command(p2["command_id"]).state == CommandState.EXPIRED


def test_offline_stale_disables_commands_and_reconnect_does_not_replay_expired():
    sim = OfflineSimulator()
    acc_ref = _setup_verified_user(sim)
    p = _issue_pause(sim, acc_ref, "ev-offline-issue")

    sim.clock.advance(185)
    dec_status = sim.send_webhook(
        [{
            "type": "postback",
            "webhookEventId": "ev-offline-status",
            "timestamp": 10,
            "replyToken": "rt-off",
            "source": {"type": "user", "userId": "U_TESTER_A"},
            "postback": {"data": f"ns=mxea.v1&action=status&account_ref={acc_ref}"},
        }]
    )
    off_flex = dec_status.ea_replies[0][1]
    assert off_flex["template"] == "offline_stale"
    assert off_flex["meta"]["command_buttons_enabled"] is False

    sim.router.update_snapshot(
        acc_ref,
        AccountSnapshot(ea_state="running", vps_state="online", last_heartbeat_ts=sim.clock.now()),
    )
    cmd_after, changed, _ = sim.router.receive_ea_ack(p["command_id"], accepted=True)
    assert changed is True
    assert cmd_after.state == CommandState.EXPIRED


def test_account_switch_cancels_pending_command_on_previous_account():
    sim = OfflineSimulator()
    acc1 = _setup_verified_user(sim, server="XMGlobal-MT5-Demo1", acct_num="90001234", env=AccountEnv.DEMO)
    acc2 = _setup_verified_user(sim, server="XMGlobal-MT5-Live1", acct_num="90009999", env=AccountEnv.LIVE)
    sim.router.switch_user_account(user_id="U_TESTER_A", target_account_ref=acc1)

    p = _issue_pause(sim, acc1, "ev-switch-pending")
    sw = sim.router.switch_user_account(user_id="U_TESTER_A", target_account_ref=acc2)
    assert p["command_id"] in sw["cancelled_command_ids"]
    assert sim.router.get_command(p["command_id"]).state == CommandState.CANCELLED


def test_premature_ack_before_confirmation_is_ignored_without_mutation():
    sim = OfflineSimulator()
    acc_ref = _setup_verified_user(sim)
    params = _issue_pause(sim, acc_ref, "before-confirm")
    cmd_id = params["command_id"]

    # Account starts running; command is issued but NOT confirmed/dispatched yet.
    acct_before = sim.router.get_account_for_user("U_TESTER_A", acc_ref)
    assert acct_before.snapshot.ea_state == "running"
    cmd_before = sim.router.get_command(cmd_id)
    assert cmd_before is not None
    assert cmd_before.confirmed is False
    assert cmd_before.executed_count == 0

    # Premature ACK (accepted=True and accepted=False) MUST be ignored with zero mutation.
    cmd_after, changed, flex = sim.router.receive_ea_ack(cmd_id, accepted=True)
    assert changed is False
    assert cmd_after.state == CommandState.PENDING
    assert cmd_after.acked_at is None
    assert cmd_after.can_report_success() is False
    assert "ยังไม่สำเร็จจนกว่าจะได้รับ ACK" in json.dumps(flex, ensure_ascii=False)
    assert sim.router.get_account_for_user("U_TESTER_A", acc_ref).snapshot.ea_state == "running"

    cmd_nack, changed_nack, _ = sim.router.receive_ea_ack(cmd_id, accepted=False)
    assert changed_nack is False
    assert cmd_nack.state == CommandState.PENDING

    # Normal flow still works once the user confirms & dispatches, then ACK arrives.
    dec_confirm = sim.send_webhook(
        [{
            "type": "postback",
            "webhookEventId": "ev-confirm-after-premature-ack",
            "timestamp": 2,
            "replyToken": "rt-ok",
            "source": {"type": "user", "userId": "U_TESTER_A"},
            "postback": {"data": urllib.parse.urlencode(params)},
        }]
    )
    assert dec_confirm.ea_commands_triggered == 1
    cmd_ack, changed_ok, _ = sim.router.receive_ea_ack(cmd_id, accepted=True)
    assert changed_ok is True
    assert cmd_ack.state == CommandState.ACKNOWLEDGED
    assert sim.router.get_account_for_user("U_TESTER_A", acc_ref).snapshot.ea_state == "paused"
