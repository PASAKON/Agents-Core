"""MX-EA-LINE-01 Mandatory Suite 3: IB Verification Gate, Mid-Confirm Revocation & XM Fixture."""

from __future__ import annotations

import json
import sys
import urllib.parse
from pathlib import Path

import pytest

PROTO_ROOT = Path(__file__).resolve().parent.parent / "prototypes" / "mx-ea-line-01"
if str(PROTO_ROOT) not in sys.path:
    sys.path.insert(0, str(PROTO_ROOT))

from mx_ea_line import AccountEnv, CommandState, IBStatus, OfflineSimulator  # noqa: E402


def _extract_postback_data(flex: dict, button_idx: int = 0) -> dict[str, str]:
    btn = flex["contents"]["footer"]["contents"][button_idx]
    return dict(urllib.parse.parse_qsl(btn["action"]["data"]))


@pytest.mark.parametrize(
    ("server", "acct_num", "expected_status"),
    [
        ("XMGlobal-MT5-Demo1", "90001234", IBStatus.VERIFIED),
        ("XMGlobal-MT5-Demo2", "90001234", IBStatus.PENDING),
        ("XMGlobal-MT5-Demo1", "90005678", IBStatus.DENIED),
        ("XMGlobal-MT5-Demo1", "90007777", IBStatus.UNAVAILABLE),
    ],
)
def test_xm_fixture_all_four_ib_statuses(server: str, acct_num: str, expected_status: IBStatus):
    sim = OfflineSimulator()
    sess, pairing_flex = sim.router.issue_pairing_session(
        user_id="U_TESTER_A",
        broker_server=server,
        account_number=acct_num,
        env=AccountEnv.DEMO,
    )
    assert "ห้ามส่งรหัสผ่าน MT5 ในแชท" in json.dumps(pairing_flex, ensure_ascii=False)

    acct = sim.router.complete_pairing(user_id="U_TESTER_A", code=sess.code)
    assert acct.ib_status == expected_status

    dec = sim.send_webhook(
        [{
            "type": "postback",
            "webhookEventId": f"ev-ib-{server}-{acct_num}",
            "timestamp": 1,
            "replyToken": "rt-ib",
            "source": {"type": "user", "userId": "U_TESTER_A"},
            "postback": {"data": f"ns=mxea.v1&action=pause_new_entries&account_ref={acct.account_ref}"},
        }]
    )
    reply_flex = dec.ea_replies[0][1]
    if expected_status == IBStatus.VERIFIED:
        assert reply_flex["template"] == "action_confirmation"
    else:
        assert reply_flex["template"] == "pending_verification"
        assert dec.rejected_ea_events[0]["reason"] == f"ib_{expected_status.value}"


def test_mid_confirm_ib_revocation_rejects_command():
    sim = OfflineSimulator()
    sess, _ = sim.router.issue_pairing_session(
        user_id="U_TESTER_A",
        broker_server="XMGlobal-MT5-Demo1",
        account_number="90001234",
        env=AccountEnv.DEMO,
    )
    acct = sim.router.complete_pairing(user_id="U_TESTER_A", code=sess.code)
    assert acct.ib_status == IBStatus.VERIFIED

    dec_issue = sim.send_webhook(
        [{
            "type": "postback",
            "webhookEventId": "ev-mid-1",
            "timestamp": 1,
            "replyToken": "rt-1",
            "source": {"type": "user", "userId": "U_TESTER_A"},
            "postback": {"data": f"ns=mxea.v1&action=pause_new_entries&account_ref={acct.account_ref}"},
        }]
    )
    confirm_params = _extract_postback_data(dec_issue.ea_replies[0][1], 0)

    sim.ib_verifier.revoke(acct.key, status=IBStatus.DENIED, reason="ib_unlinked_mid_confirm")

    dec_confirm = sim.send_webhook(
        [{
            "type": "postback",
            "webhookEventId": "ev-mid-2",
            "timestamp": 2,
            "replyToken": "rt-2",
            "source": {"type": "user", "userId": "U_TESTER_A"},
            "postback": {"data": urllib.parse.urlencode(confirm_params)},
        }]
    )
    assert dec_confirm.ea_commands_triggered == 0
    assert dec_confirm.rejected_ea_events[0]["reason"] == "ib_revoked"
    cmd = sim.router.get_command(confirm_params["command_id"])
    assert cmd is not None
    assert cmd.state == CommandState.REJECTED
    assert cmd.executed_count == 0


def test_estimated_and_confirmed_rebate_never_summed():
    sim = OfflineSimulator()
    sess, _ = sim.router.issue_pairing_session(
        user_id="U_TESTER_A",
        broker_server="XMGlobal-MT5-Demo1",
        account_number="90001234",
        env=AccountEnv.DEMO,
    )
    sim.router.complete_pairing(user_id="U_TESTER_A", code=sess.code)
    dash = sim.router.get_user_dashboard("U_TESTER_A")
    rebates = dash["active_account"]["dashboard"]["rebates"]

    assert rebates["estimated_rebate_usd"] == 12.40
    assert rebates["confirmed_rebate_usd"] == 8.20
    assert rebates["do_not_sum"] is True
    assert "total_rebate" not in rebates
    assert "ห้ามนำมาบวกซ้ำ" in rebates["note_th"]
    assert dash["active_account"]["dashboard"]["vps_contains_password_or_remote_link"] is False
    assert "period" in dash["active_account"]["dashboard"]["metadata"]
    assert "currency" in dash["active_account"]["dashboard"]["metadata"]
    assert "source" in dash["active_account"]["dashboard"]["metadata"]


def test_verified_ib_alone_does_not_prove_account_ownership():
    sim = OfflineSimulator()
    sess, _ = sim.router.issue_pairing_session(
        user_id="U_TESTER_A",
        broker_server="XMGlobal-MT5-Demo1",
        account_number="90001234",
        env=AccountEnv.DEMO,
    )
    acct = sim.router.complete_pairing(user_id="U_TESTER_A", code=sess.code)
    assert acct.ib_status == IBStatus.VERIFIED
    assert acct.ownership_verified is True

    acct.ownership_verified = False
    dec = sim.send_webhook(
        [{
            "type": "postback",
            "webhookEventId": "ev-owner-unverified",
            "timestamp": 1,
            "replyToken": "rt-own",
            "source": {"type": "user", "userId": "U_TESTER_A"},
            "postback": {"data": f"ns=mxea.v1&action=pause_new_entries&account_ref={acct.account_ref}"},
        }]
    )
    assert dec.ea_commands_triggered == 0
    assert dec.rejected_ea_events[0]["reason"] == "ownership_unverified"
