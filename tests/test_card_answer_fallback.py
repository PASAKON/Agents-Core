"""Card fallback tests use isolated mailboxes and mocked session/AGY transports."""
import json
from unittest.mock import Mock

import pytest

from lib import mailbox
from tools import agy_card_run, card_answer_fallback as fallback, mail_wake


BOX = "project_head-1ec-blackl-ep36"
CARD = "Q-20261202-1602-06d7"


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setattr(mailbox, "INBOX_ROOT", tmp_path / "inbox")
    monkeypatch.delenv("ORG_MAIL_ENVELOPE", raising=False)
    active = Mock(return_value="active-id")
    monkeypatch.setattr(fallback.agent_transport, "_active_session_id", active)
    scan = Mock(return_value={"conversations": []})
    send = Mock(return_value={"ok": True})
    monkeypatch.setattr(fallback.send_to_agy, "list_conversations", scan)
    monkeypatch.setattr(fallback.send_to_agy, "send", send)
    hub = Mock(side_effect=AssertionError("unexpected hub lookup"))
    monkeypatch.setattr(fallback.ask_run, "_call", hub)
    wakes = []

    def wake(box, label):
        wakes.append(box)
        return {"box": box, "woke": box != BOX,
                "reason": "no live session reached" if box == BOX else "woke"}

    monkeypatch.setattr(mail_wake, "_wake", wake)
    rec = {"status": "answered", "requester": {"role": "project_head", "lane": "cmo"},
           "answer": {"choice": 1, "label": "Go", "text": "Keep all these CEO notes " * 20}}
    path = agy_card_run.record_to_letter(CARD, rec, BOX)
    return rec, path, wakes, active, scan, send, hub


def test_dead_requester_forwards_full_answer_and_wakes_lane(setup):
    rec, path, wakes, active, scan, send, hub = setup
    result = mail_wake.wake(BOX)
    active.assert_called_once_with("cmo")
    assert wakes == [BOX, "cmo-active-id"]
    letters = list((mailbox.INBOX_ROOT / "cmo-active-id").glob("*.json"))
    assert len(letters) == 1
    body = json.loads(letters[0].read_text(encoding="utf-8"))["body"]
    assert rec["answer"]["text"] in body
    assert CARD in body and BOX in body
    assert path.exists()  # requester can still read the original
    assert result["fallback"][0]["woke"] is True
    send.assert_not_called()


@pytest.mark.parametrize("explicit", [False, True])
def test_mac_agy_answer_delivery(setup, explicit):
    rec, path, wakes, active, scan, send, hub = setup
    conv = "aced3034-2643-403e-ac26-42f1884593d6"
    if explicit:
        letter = json.loads(path.read_text(encoding="utf-8"))
        letter["requester"]["agy_conversation_id"] = conv
        path.write_text(json.dumps(letter), encoding="utf-8")
    else:
        scan.return_value = {"conversations": [{"box": BOX, "host": "mac"}]}
    mail_wake.wake(BOX)
    assert send.call_args.args[0] == (conv if explicit else BOX)
    assert rec["answer"]["text"] in send.call_args.args[1]
    assert send.call_args.kwargs["host"] == "mac"
    assert "cmo-active-id" in wakes


def test_live_requester_unchanged(setup, monkeypatch):
    rec, path, wakes, active, scan, send, hub = setup
    expected = {"box": BOX, "woke": True, "reason": "woke"}
    monkeypatch.setattr(mail_wake, "_wake", Mock(return_value=expected))
    assert mail_wake.wake(BOX) == expected
    active.assert_not_called()
    scan.assert_not_called()
    send.assert_not_called()
    hub.assert_not_called()


def test_console_letter_without_metadata_reads_card(setup):
    rec, path, wakes, active, scan, send, hub = setup
    letter = json.loads(path.read_text(encoding="utf-8"))
    del letter["requester"]
    path.write_text(json.dumps(letter), encoding="utf-8")
    hub.side_effect = None
    hub.return_value = rec
    mail_wake.wake(BOX)
    hub.assert_called_once_with("GET", fallback.ask_run._record_path(CARD))
    active.assert_called_once_with("cmo")


def test_failed_lane_wake_does_not_recurse_or_block_agy(setup, monkeypatch):
    rec, path, wakes, active, scan, send, hub = setup
    monkeypatch.setattr(mail_wake, "_wake", lambda box, label: {
        "box": box, "woke": False, "reason": "no live session reached"})
    scan.return_value = {"conversations": [{"box": BOX}]}
    mail_wake.wake(BOX)
    active.assert_called_once_with("cmo")
    send.assert_called_once()


def test_agy_watcher_uses_fallback(setup, monkeypatch):
    rec, path, wakes, active, scan, send, hub = setup
    monkeypatch.setattr(agy_card_run.ask_run, "wait_result", lambda *a, **k: {
        **rec, "terminal": True})
    monkeypatch.setattr(agy_card_run, "wake_session", lambda *a, **k: {
        "ok": False, "woke": False})
    result = agy_card_run.watch_card(CARD, BOX)
    assert result["wake"]["fallback"][0]["woke"] is True
    assert wakes == ["cmo-active-id"]


def test_no_active_lane_still_delivers_to_mac_agy(setup):
    rec, path, wakes, active, scan, send, hub = setup
    active.return_value = None
    scan.return_value = {"conversations": [{"box": BOX}]}
    mail_wake.wake(BOX)
    assert wakes == [BOX]
    send.assert_called_once()


def test_non_card_letter_does_not_trigger_fallback(setup):
    rec, path, wakes, active, scan, send, hub = setup
    letter = json.loads(path.read_text(encoding="utf-8"))
    letter.pop("card_id")
    letter["body"] = "ordinary mail"
    path.write_text(json.dumps(letter), encoding="utf-8")
    assert "fallback" not in mail_wake.wake(BOX)
    active.assert_not_called()
    scan.assert_not_called()
    hub.assert_not_called()


def test_card_role_supplies_lane_when_requester_is_project_head(setup):
    rec, path, wakes, active, scan, send, hub = setup
    letter = json.loads(path.read_text(encoding="utf-8"))
    del letter["requester"]["lane"]
    letter["role"] = "coo"
    path.write_text(json.dumps(letter), encoding="utf-8")
    mail_wake.wake(BOX)
    active.assert_called_once_with("coo")
    assert wakes == [BOX, "coo-active-id"]


def test_same_card_forwarded_once(monkeypatch, tmp_path):
    from tools import card_answer_fallback as caf
    monkeypatch.setattr(caf, "DONE_DIR", tmp_path)
    sent = []
    monkeypatch.setattr(caf.agent_transport, "_active_session_id", lambda role: "abcd1234")
    monkeypatch.setattr(caf.mailbox, "send", lambda *a, **k: sent.append(a))
    from tools import mail_wake
    monkeypatch.setattr(mail_wake, "wake", lambda *a, **k: {"woke": True})
    monkeypatch.setattr(caf.send_to_agy, "list_conversations", lambda **k: {"conversations": []})
    letter = {"from": {"role": "run-inbox"}, "card_id": "Q-20261203-1317-252a",
              "requester": {"role": "cmo"}}
    caf.deliver("project_head-dead0001", [letter])
    caf.deliver("project_head-dead0001", [letter])
    assert len(sent) == 1


import pytest


@pytest.fixture(autouse=True)
def _isolated_done_dir(monkeypatch, tmp_path):
    from tools import card_answer_fallback as caf
    monkeypatch.setattr(caf, "DONE_DIR", tmp_path / "card-fallback")


def test_stale_answer_not_forwarded(monkeypatch):
    """4 Dec: 9 Nov answers were replayed into a live Mac room; >48 h old = skip, mark done."""
    from tools import card_answer_fallback as caf
    sent, agy = [], []
    monkeypatch.setattr(caf.agent_transport, "_active_session_id", lambda role: "abcd1234")
    monkeypatch.setattr(caf.mailbox, "send", lambda *a, **k: sent.append(a))
    monkeypatch.setattr(caf.send_to_agy, "send", lambda *a, **k: agy.append(a))
    monkeypatch.setattr(caf.send_to_agy, "list_conversations", lambda **k: {"conversations": []})
    letter = {"from": {"role": "run-inbox"}, "card_id": "Q-20261109-0447-822a",
              "sent_at": "2026-11-09T04:50:43Z",
              "requester": {"role": "cto", "conversation_id": "5e00df47-82c6-4268-a12f-3377d70c2d23"}}
    assert caf.deliver("cto-agy-5e00df47", [letter]) == []
    assert sent == [] and agy == []
    assert "Q-20261109-0447-822a" in caf._done("cto-agy-5e00df47")


def test_stale_cutoff():
    from datetime import datetime, timezone
    from tools import card_answer_fallback as caf
    now = datetime(2026, 12, 4, 18, 0, tzinfo=timezone.utc)
    assert caf._stale({"sent_at": "2026-12-01T00:00:00Z"}, now)
    assert not caf._stale({"sent_at": "2026-12-04T10:00:00Z"}, now)
    assert not caf._stale({}, now)
    assert not caf._stale({"sent_at": "garbage"}, now)
