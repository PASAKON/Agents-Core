"""Chats parked for a reason the planner has since learned to answer are tried again, once."""
from __future__ import annotations

import pytest

from tests.test_bl_dm_lunar import SYNTH_PRIVATE_VARS
from tools.bl_dm import cli
from tools.bl_dm.browser import DmMessage, ThreadState
from tools.bl_dm.intent import load_config
from tools.bl_dm.ledger import DMLedger
from tools.bl_dm.lunar import UNREADABLE_SHARE_REPLY, plan_lunar_turn, validate_lunar_reply

HANDLE = "synth_parked_peer"
CID = "0:1:synth_parked:self"
SHAPE = "lunar_agno_policy_rejected(too_many_questions:2): draft had 2 questions"


def _thread(*messages: DmMessage) -> ThreadState:
    return ThreadState(handle=HANDLE, exists=True, conv_id=CID, folder="requests", messages=messages)


class _Browser:
    dry_run = True

    def __init__(self, *messages: DmMessage) -> None:
        self.messages = messages

    def read_conversation(self, conv_id, *, allow_unread=False, folder="auto"):
        return _thread(*self.messages)


def _park(ledger: DMLedger, reason: str) -> None:
    ledger.upsert_conversation(HANDLE, external_id=CID, stage="commented")
    ledger.mark_needs_human(HANDLE, reason)
    ledger.update_last_handled_preview(HANDLE, "seen", external_id=CID)


def _row() -> dict:
    return {"conv_id": CID, "handle": HANDLE, "folder": "requests", "unread": False, "preview_text": "seen"}


def _defend(ledger: DMLedger, *messages: DmMessage) -> dict:
    out = cli.run_defense([], ledger=ledger, config=load_config(), browser=_Browser(*messages),
                          private_vars=SYNTH_PRIVATE_VARS, live=False, allow_unread=True, engine="lunar",
                          conv_targets=[{"conv_id": CID, "folder": "requests", "unread": True}])
    return out["handled"][0]


@pytest.mark.parametrize("reason,opened", [
    ("unsupported_media", True),
    (SHAPE, True),
    ("retried:unsupported_media", False),
    (f"retried:{SHAPE}", False),
    ("lunar_agno_policy_rejected(rebate_percent)", False),
    ("lunar_agno_policy_rejected(rebate_percent, too_many_questions:2)", False),
    ("sponsor_or_human_requested", False),
    ("image", False),
])
def test_only_fixed_holds_are_opened_again(tmp_path, reason, opened) -> None:
    with DMLedger(tmp_path) as ledger:
        _park(ledger, reason)
        assert cli.should_inspect_inbox_row(_row(), ledger) is opened


def test_parked_text_chat_is_answered(tmp_path) -> None:
    with DMLedger(tmp_path) as ledger:
        _park(ledger, SHAPE)
        res = _defend(ledger, DmMessage(direction="in", kind="text", text="ขอรีเบทxm"))
    assert res["action"] == "would_reply", res


def test_unreadable_share_gets_one_opening_line(tmp_path) -> None:
    with DMLedger(tmp_path) as ledger:
        _park(ledger, "unsupported_media")
        res = _defend(ledger, DmMessage(direction="in", kind="text", text=""))
    assert res["action"] == "would_reply", res
    assert res["first_message_text"] == UNREADABLE_SHARE_REPLY
    assert validate_lunar_reply(UNREADABLE_SHARE_REPLY) == []


def test_second_hold_is_marked_and_stays_closed(tmp_path) -> None:
    with DMLedger(tmp_path) as ledger:
        _park(ledger, "unsupported_media")
        res = _defend(ledger, DmMessage(direction="out", kind="text", text="สวัสดีครับ"),
                      DmMessage(direction="in", kind="text", text=""))
        assert res["action"] == "needs_human", res
        conv = ledger.get_conversation(user_handle=HANDLE)
        assert conv["needs_human_reason"] == "retried:unsupported_media"
        assert cli.should_inspect_inbox_row(_row(), ledger) is False


def test_image_and_answered_chat_still_go_to_a_person() -> None:
    assert plan_lunar_turn([{"side": "peer", "text": "", "has_image": True}],
                           private_vars=SYNTH_PRIVATE_VARS).reason == "image"
    d = plan_lunar_turn([{"side": "self", "text": "สวัสดีครับ"}, {"side": "peer", "text": ""}],
                        private_vars=SYNTH_PRIVATE_VARS)
    assert (d.action, d.reason) == ("needs_human", "unsupported_media")
