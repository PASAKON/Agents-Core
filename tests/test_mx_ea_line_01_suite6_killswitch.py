"""MX-EA-LINE-01 Mandatory Suite 6: Kill-Switch Feature Flag OFF."""

from __future__ import annotations

import sys
import urllib.parse
from pathlib import Path

PROTO_ROOT = Path(__file__).resolve().parent.parent / "prototypes" / "mx-ea-line-01"
if str(PROTO_ROOT) not in sys.path:
    sys.path.insert(0, str(PROTO_ROOT))

from mx_ea_line import AccountEnv, CommandState, OfflineSimulator  # noqa: E402


def _extract_postback_data(flex: dict, button_idx: int = 0) -> dict[str, str]:
    btn = flex["contents"]["footer"]["contents"][button_idx]
    return dict(urllib.parse.parse_qsl(btn["action"]["data"]))


def test_kill_switch_halts_commands_cancels_pending_restores_menus_care_unaffected():
    sim = OfflineSimulator()

    sim.rich_menu.set_existing_user_menu("U_TESTER_A", "richmenu-vip-a")
    sim.rich_menu.set_existing_user_menu("U_CARE_ONLY", "richmenu-care-default-user")

    sess, _ = sim.router.issue_pairing_session(
        user_id="U_TESTER_A",
        broker_server="XMGlobal-MT5-Demo1",
        account_number="90001234",
        env=AccountEnv.DEMO,
    )
    acct = sim.router.complete_pairing(user_id="U_TESTER_A", code=sess.code)
    assert sim.rich_menu.get_active_tab("U_TESTER_A") == "ea"

    dec_issue = sim.send_webhook(
        [{
            "type": "postback",
            "webhookEventId": "ev-ks-issue",
            "timestamp": 1,
            "replyToken": "rt-ks-1",
            "source": {"type": "user", "userId": "U_TESTER_A"},
            "postback": {"data": f"ns=mxea.v1&action=pause_new_entries&account_ref={acct.account_ref}"},
        }]
    )
    confirm_params = _extract_postback_data(dec_issue.ea_replies[0][1], 0)
    cmd_id = confirm_params["command_id"]
    assert sim.router.get_command(cmd_id).state == CommandState.PENDING

    ks_result = sim.router.set_ea_enabled(False)
    assert ks_result["ea_enabled"] is False
    assert cmd_id in ks_result["cancelled_command_ids"]
    assert ks_result["restored_user_count"] == 1
    assert sim.router.get_command(cmd_id).state == CommandState.CANCELLED
    assert sim.router.get_command(cmd_id).reason == "kill_switch"

    assert sim.rich_menu.get_effective_menu("U_TESTER_A") == "richmenu-vip-a"
    assert sim.rich_menu.get_effective_menu("U_CARE_ONLY") == "richmenu-care-default-user"
    assert sim.rich_menu.channel_default_mutations == 0

    care_msg = {"type": "message", "webhookEventId": "ev-ks-care", "timestamp": 2, "replyToken": "rt-ks-care", "source": {"type": "user", "userId": "U_CARE_ONLY"}, "message": {"id": "m-ks-1", "type": "text", "text": "#ติดต่อแอดมิน"}}
    ea_confirm_attempt = {"type": "postback", "webhookEventId": "ev-ks-ea", "timestamp": 3, "replyToken": "rt-ks-ea", "source": {"type": "user", "userId": "U_TESTER_A"}, "postback": {"data": urllib.parse.urlencode(confirm_params)}}
    dec_off = sim.send_webhook([care_msg, ea_confirm_attempt])
    assert dec_off.http_status == 200
    assert dec_off.ea_commands_triggered == 0
    assert dec_off.care_events == [care_msg]
    assert dec_off.rejected_ea_events[0]["reason"] == "kill_switch_off"
    assert "Kill-Switch" in dec_off.ea_replies[0][1]["text"]

    sim.router.set_ea_enabled(True)
    dec_replay = sim.send_webhook(
        [{
            "type": "postback",
            "webhookEventId": "ev-ks-replay",
            "timestamp": 4,
            "replyToken": "rt-ks-replay",
            "source": {"type": "user", "userId": "U_TESTER_A"},
            "postback": {"data": urllib.parse.urlencode(confirm_params)},
        }]
    )
    assert dec_replay.ea_commands_triggered == 0
    assert sim.router.get_command(cmd_id).state == CommandState.CANCELLED
