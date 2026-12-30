"""MX-EA-LINE-01 Mandatory Suite 1: Event-Split Routing & Care/Support Isolation."""

from __future__ import annotations

import copy
import sys
from pathlib import Path

PROTO_ROOT = Path(__file__).resolve().parent.parent / "prototypes" / "mx-ea-line-01"
if str(PROTO_ROOT) not in sys.path:
    sys.path.insert(0, str(PROTO_ROOT))

from mx_ea_line import AccountEnv, OfflineSimulator  # noqa: E402
from mx_ea_line.router import parse_strict_mxea_postback  # noqa: E402


def _pair_user_a(sim: OfflineSimulator) -> str:
    sess, _ = sim.router.issue_pairing_session(
        user_id="U_TESTER_A",
        broker_server="XMGlobal-MT5-Demo1",
        account_number="90001234",
        env=AccountEnv.DEMO,
    )
    acct = sim.router.complete_pairing(user_id="U_TESTER_A", code=sess.code)
    return acct.account_ref


def test_mixed_batch_routes_only_signed_mxea_v1_user_postback():
    sim = OfflineSimulator()
    acc_ref = _pair_user_a(sim)

    typed_buy = {"type": "message", "webhookEventId": "ev-buy", "timestamp": 1, "replyToken": "rt-buy", "source": {"type": "user", "userId": "U_TESTER_A"}, "message": {"id": "m1", "type": "text", "text": "Buy"}}
    typed_close_all = {"type": "message", "webhookEventId": "ev-close", "timestamp": 2, "replyToken": "rt-close", "source": {"type": "user", "userId": "U_TESTER_A"}, "message": {"id": "m2", "type": "text", "text": "Close All"}}
    typed_admin = {"type": "message", "webhookEventId": "ev-admin", "timestamp": 3, "replyToken": "rt-admin", "source": {"type": "user", "userId": "U_TESTER_A"}, "message": {"id": "m3", "type": "text", "text": "#ติดต่อแอดมิน"}}
    spoofed_text = {"type": "message", "webhookEventId": "ev-spoof-text", "timestamp": 4, "replyToken": "rt-spoof", "source": {"type": "user", "userId": "U_TESTER_A"}, "message": {"id": "m4", "type": "text", "text": "ns=mxea.v1&action=pause_new_entries"}}
    media_image = {"type": "message", "webhookEventId": "ev-img", "timestamp": 5, "replyToken": "rt-img", "source": {"type": "user", "userId": "U_TESTER_A"}, "message": {"id": "m5", "type": "image"}}
    media_sticker = {"type": "message", "webhookEventId": "ev-stk", "timestamp": 6, "replyToken": "rt-stk", "source": {"type": "user", "userId": "U_TESTER_A"}, "message": {"id": "m6", "type": "sticker"}}
    follow_ev = {"type": "follow", "webhookEventId": "ev-follow", "timestamp": 7, "replyToken": "rt-follow", "source": {"type": "user", "userId": "U_NEW_CARE_USER"}}
    group_postback = {"type": "postback", "webhookEventId": "ev-group-pb", "timestamp": 8, "replyToken": "rt-group", "source": {"type": "group", "groupId": "G_TEST_1", "userId": "U_TESTER_A"}, "postback": {"data": f"ns=mxea.v1&action=pause_new_entries&account_ref={acc_ref}"}}
    valid_ea_postback = {"type": "postback", "webhookEventId": "ev-valid-ea", "timestamp": 9, "replyToken": "rt-ea", "source": {"type": "user", "userId": "U_TESTER_A"}, "postback": {"data": f"ns=mxea.v1&action=status&account_ref={acc_ref}"}}

    batch = [typed_buy, typed_close_all, typed_admin, spoofed_text, media_image, media_sticker, follow_ev, group_postback, valid_ea_postback]
    batch_snapshot = copy.deepcopy(batch)

    decision = sim.send_webhook(batch)

    assert decision.http_status == 200
    assert decision.ea_commands_triggered == 0
    assert len(decision.ea_replies) == 1
    assert decision.ea_replies[0][0] == "rt-ea"
    assert decision.ea_replies[0][1]["template"] == "ea_status"
    assert len(decision.care_events) == 8
    assert [e["webhookEventId"] for e in decision.care_events] == [e["webhookEventId"] for e in batch_snapshot[:-1]]
    for got, expected in zip(decision.care_events, batch_snapshot[:-1]):
        assert got == expected
    assert any(r["reason"] == "non_user_source" for r in decision.rejected_ea_events)


def test_non_mxea_and_malformed_postbacks_pass_to_care():
    assert parse_strict_mxea_postback("action=help") is None
    assert parse_strict_mxea_postback("ns=mxea.v2&action=status") is None
    assert parse_strict_mxea_postback("ns=mxea.v1&action=close_all") is None
    assert parse_strict_mxea_postback("ns=mxea.v1&action=status&extra=1") is None
    assert parse_strict_mxea_postback("ns=mxea.v1&action=status&action=unlink_account") is None
    assert parse_strict_mxea_postback("{broken json") is None
    assert parse_strict_mxea_postback("ns=mxea.v1&action=status") == {"ns": "mxea.v1", "action": "status"}

    sim = OfflineSimulator()
    care_pb = {"type": "postback", "webhookEventId": "ev-care-pb", "timestamp": 1, "replyToken": "rt-care", "source": {"type": "user", "userId": "U_TESTER_A"}, "postback": {"data": "ns=care.v1&action=faq"}}
    decision = sim.send_webhook([care_pb])
    assert decision.ea_replies == []
    assert decision.ea_commands_triggered == 0
    assert decision.care_events == [care_pb]
