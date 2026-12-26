"""Card fallback tests use isolated mailboxes and mocked session/AGY transports."""
from datetime import datetime, timezone
import json
from unittest.mock import Mock

import pytest

from lib import mailbox
from tools import agy_card_run, card_answer_fallback as fallback, mail_wake


BOX = "project_head-1ec-blackl-ep36"
CARD = "Q-20261202-1602-06d7"


@pytest.fixture(autouse=True)
def _isolated_done_dir(monkeypatch, tmp_path):
    monkeypatch.setattr(fallback, "DONE_DIR", tmp_path / "card-fallback")


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setattr(mailbox, "INBOX_ROOT", tmp_path / "inbox")
    monkeypatch.delenv("ORG_MAIL_ENVELOPE", raising=False)
    active = Mock(return_value="active-id")
    monkeypatch.setattr(fallback.agent_transport, "_active_session_id", active)
    scan = Mock(return_value={"conversations": []})
    send = Mock(return_value={"ok": True, "woke": True, "method": "agentapi"})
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


def test_dead_requester_sends_single_line_summary_and_wakes_lane(setup):
    """Contabo #1: when no AGY room wakes, C-level gets a strict 1-line summary (no 3KB JSON dump)."""
    rec, path, wakes, active, scan, send, hub = setup
    result = mail_wake.wake(BOX)
    active.assert_called_once_with("cmo")
    assert wakes == [BOX, "cmo-active-id"]
    letters = list((mailbox.INBOX_ROOT / "cmo-active-id").glob("*.json"))
    assert len(letters) == 1
    body = json.loads(letters[0].read_text(encoding="utf-8"))["body"]
    assert "\n" not in body
    assert len(body) < 400
    assert CARD in body and BOX in body
    assert "choice=1 (Go)" in body
    assert "room_delivered: no" in body
    assert path.exists()  # dead requester can still read the original
    assert result["fallback"][0]["woke"] is True
    send.assert_not_called()


@pytest.mark.parametrize("explicit", [False, True])
def test_mac_agy_answer_delivery_wakes_room_first_without_false_lane_alarm(setup, explicit):
    """Gap A: when Mac AGY wakes via agentapi, drain Hub copy and do NOT spam/wake C-level lane."""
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
    assert wakes == [BOX]
    active.assert_not_called()


def test_mac_agy_uuid_prefix_matches_across_box_aliases(setup):
    """Q-20261206-1212-93dc regression: requester `cto-agy-f22cf62a` matches Mac room `project_head-f22cf62a`."""
    rec, _, wakes, active, scan, send, _ = setup
    alias_box = "cto-agy-f22cf62a"
    agy_card_run.record_to_letter("Q-20261206-1212-93dc", rec, alias_box)
    scan.return_value = {
        "conversations": [
            {
                "box": "project_head-f22cf62a",
                "conversation_id": "f22cf62a-91b2-4e77-8a11-001122334455",
                "host": "mac",
                "parked": False,
            }
        ]
    }
    monkeypatch_wake = mail_wake._wake
    mail_wake._wake = lambda b, l: {"box": b, "woke": False, "reason": "no live session reached"}
    try:
        res = mail_wake.wake(alias_box)
    finally:
        mail_wake._wake = monkeypatch_wake
    send.assert_called_once()
    assert send.call_args.args[0] == "project_head-f22cf62a"
    assert res["fallback"][0]["route"] == "agy"
    active.assert_not_called()


def test_run_command_card_also_routes_through_agy_and_fallback(setup):
    """Gap A: `RUN-...` command cards are routed just like `Q-...` question cards."""
    _, _, _, active, scan, send, _ = setup
    run_box = "cto-agy-f22cf62a"
    run_id = "RUN-20261206-2010-abcd"
    run_rec = {
        "status": "succeeded",
        "exit_code": 0,
        "stdout": "service restarted ok",
        "requester": {"role": "project_head", "lane": "cto"},
    }
    agy_card_run.record_to_letter(run_id, run_rec, run_box)
    scan.return_value = {"conversations": []}
    orig_wake = mail_wake._wake
    mail_wake._wake = lambda b, l: {"box": b, "woke": b != run_box, "reason": "woke" if b != run_box else "no live session reached"}
    try:
        mail_wake.wake(run_box)
    finally:
        mail_wake._wake = orig_wake
    active.assert_called_once_with("cto")
    letters = list((mailbox.INBOX_ROOT / "cto-active-id").glob("*.json"))
    assert len(letters) == 1
    body = json.loads(letters[0].read_text(encoding="utf-8"))["body"]
    assert run_id in body and "succeeded (exit=0)" in body and "\n" not in body


def test_unconfirmed_agy_wake_escalates_one_liner_to_lane(setup):
    """When Mac AGY is unreachable or returns woke=False, C-level lane still gets the 1-line alert."""
    rec, path, wakes, active, scan, send, hub = setup
    scan.return_value = {"conversations": [{"box": BOX, "host": "mac"}]}
    send.return_value = {"ok": False, "woke": False, "status": "room_idle", "error": "hub_down"}
    mail_wake.wake(BOX)
    send.assert_called_once()
    active.assert_called_once_with("cmo")
    assert "cmo-active-id" in wakes
    letters = list((mailbox.INBOX_ROOT / "cmo-active-id").glob("*.json"))
    body = json.loads(letters[0].read_text(encoding="utf-8"))["body"]
    assert "room_delivered: queued_unconfirmed" in body and "hub_down" in body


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
    monkeypatch.setattr(fallback, "DONE_DIR", tmp_path)
    sent = []
    monkeypatch.setattr(fallback.agent_transport, "_active_session_id", lambda role: "abcd1234")
    monkeypatch.setattr(fallback.mailbox, "send", lambda *a, **k: sent.append(a))
    monkeypatch.setattr(mail_wake, "wake", lambda *a, **k: {"woke": True})
    monkeypatch.setattr(fallback.send_to_agy, "list_conversations", lambda **k: {"conversations": []})
    letter = {"from": {"role": "run-inbox"}, "card_id": "Q-20261203-1317-252a",
              "requester": {"role": "cmo"}}
    fallback.deliver("project_head-dead0001", [letter])
    fallback.deliver("project_head-dead0001", [letter])
    assert len(sent) == 1


def test_stale_answer_not_forwarded(monkeypatch):
    """4 Dec: 9 Nov answers were replayed into a live Mac room; >48 h old = skip, mark done."""
    sent, agy = [], []
    monkeypatch.setattr(fallback.agent_transport, "_active_session_id", lambda role: "abcd1234")
    monkeypatch.setattr(fallback.mailbox, "send", lambda *a, **k: sent.append(a))
    monkeypatch.setattr(fallback.send_to_agy, "send", lambda *a, **k: agy.append(a))
    monkeypatch.setattr(fallback.send_to_agy, "list_conversations", lambda **k: {"conversations": []})
    letter = {"from": {"role": "run-inbox"}, "card_id": "Q-20261109-0447-822a",
              "sent_at": "2026-11-09T04:50:43Z",
              "requester": {"role": "cto", "conversation_id": "5e00df47-82c6-4268-a12f-3377d70c2d23"}}
    assert fallback.deliver("cto-agy-5e00df47", [letter]) == []
    assert sent == [] and agy == []
    assert "Q-20261109-0447-822a" in fallback._done("cto-agy-5e00df47")


def test_stale_cutoff():
    now = datetime(2026, 12, 4, 18, 0, tzinfo=timezone.utc)
    assert fallback._stale({"sent_at": "2026-12-01T00:00:00Z"}, now)
    assert not fallback._stale({"sent_at": "2026-12-04T10:00:00Z"}, now)
    assert not fallback._stale({}, now)
    assert not fallback._stale({"sent_at": "garbage"}, now)
