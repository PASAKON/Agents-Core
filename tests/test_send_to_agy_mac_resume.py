"""Mac mesh delivery must request a turn and distinguish delivery from wake."""
from unittest.mock import Mock

import pytest

from tools import node_dispatch as nd, send_to_agy as send


UUID = "a753ef73-6f10-4c9c-a2c0-8b0e2088a111"
BOX = "project_head-agy-a753ef73"


@pytest.mark.parametrize("result,woke", [
    ({"delivered": True, "woke": True}, True),
    ({"delivered": True, "woke": False}, False),
    ({"already_delivered": True}, False),
])
def test_mac_send_requests_resume_and_reports_idle(monkeypatch, result, woke):
    monkeypatch.setattr(send, "resolve_target", lambda *a, **k: {
        "box": BOX, "conversation_id": UUID, "host": "mac", "surface": "App",
    })
    monkeypatch.setattr(send, "route_for", lambda *a, **k: "mesh")
    monkeypatch.setattr(send, "_log_cto_event", lambda *a, **k: None)
    monkeypatch.setattr(send.db, "create_letter", lambda *a, **k: 42)
    dispatch = Mock(return_value={"ok": True, "result": result})
    monkeypatch.setattr(send.mesh, "dispatch", dispatch)
    out = send.send(BOX, "Continue", from_box="cto-af348bcd", env={"ORG_HOST": "contabo"})
    dispatch.assert_called_once_with("mac", "agy_resume", "42")
    assert out["delivered"] is True
    assert out["woke"] is woke
    assert out["ok"] is woke
    assert out["status"] == ("woke" if woke else "room_idle")


@pytest.mark.parametrize("activity", [True, False])
def test_remote_resume_falls_back_and_requires_activity(monkeypatch, activity):
    import time
    monkeypatch.setattr(time, "sleep", lambda _: None)
    chain = Mock(return_value=["gemini-4-neon-high"])
    monkeypatch.setattr(send.ph_brain, "select_model_chain", chain)
    spawn = Mock(return_value=123)
    monkeypatch.setattr(send, "_spawn_detached_local_agy", spawn)
    marker = Mock(side_effect=[()] + [("new",) if activity else ()] * 8)
    monkeypatch.setattr(send, "_agy_turn_marker", marker)
    out = send._resume_registered_agy({
        "to_role": "project_head", "to_session": "agy-a753ef73",
        "from_role": "cto", "from_session": "af348bcd",
        "from_host": "contabo", "body": "Continue",
    }, {"conversation_id": UUID, "model": "claude-sonnet-4-6", "surface": "App"})
    chain.assert_called_once_with("claude-sonnet-4-6")
    assert spawn.call_args.kwargs["model"] == "gemini-4-neon-high"
    assert spawn.call_args.kwargs["surface"] == "App"
    assert out["woke"] is activity
    if not activity:
        assert out["why"] == "room_idle"


def test_resume_dispatch_uses_delivery_claim(monkeypatch):
    monkeypatch.setattr(nd, "_self_host", lambda: "mac")
    deliver = Mock(return_value={"delivered": True, "woke": False})
    monkeypatch.setattr(nd, "verb_deliver_letter", deliver)
    monkeypatch.setattr(nd, "_audit", lambda *a, **k: None)
    out = nd.dispatch("agy_resume", ["42"])
    deliver.assert_called_once_with("42", resume_agy=True)
    assert out["result"]["woke"] is False
    assert nd.dispatch("agy_resume", ["42;whoami"])["ok"] is False


def test_resume_keeps_delivery_when_spawn_fails(monkeypatch, tmp_path):
    path = tmp_path / "letter.json"
    path.write_text("{}")
    monkeypatch.setattr(nd, "_is_windows", lambda: False)
    monkeypatch.setattr(nd, "_agy_record", lambda *a: {"conversation_id": UUID})
    monkeypatch.setattr(nd, "_letter_sender", lambda *a: ("cto", "af348bcd"))
    monkeypatch.setattr(nd.mailbox, "send", lambda *a, **k: path)
    monkeypatch.setattr(send, "_resume_registered_agy", Mock(side_effect=OSError("spawn failed")))
    out = nd._write_agy_letter({"body": "Continue"}, "project_head", "agy-a753ef73", resume=True)
    assert out["woke"] is False
    assert "spawn failed" in out["why"]


def test_resume_refuses_non_mac(monkeypatch):
    monkeypatch.setattr(nd, "_self_host", lambda: "winbox")
    with pytest.raises(nd.Refusal):
        nd.verb_agy_resume("42")


def test_resume_delivery_marks_letter_without_generic_wake(monkeypatch):
    letter = {"to_host": "mac", "status": "pending", "to_role": "project_head",
              "to_session": "agy-a753ef73", "body": "Continue"}
    monkeypatch.setattr(nd, "_self_host", lambda: "mac")
    monkeypatch.setattr(nd.db, "get_letter", lambda _: letter)
    mark = Mock(return_value=True)
    monkeypatch.setattr(nd.db, "mark_letter_delivered", mark)
    monkeypatch.setattr(nd, "_claim_letter", lambda _: "claim")
    release = Mock()
    monkeypatch.setattr(nd, "_release_letter", release)
    write = Mock(return_value={"woke": False, "why": "room_idle"})
    monkeypatch.setattr(nd, "_write_agy_letter", write)
    monkeypatch.setattr(nd, "_write_letter", Mock(side_effect=AssertionError("generic wake")))
    out = nd.verb_agy_resume("42")
    write.assert_called_once_with(letter, "project_head", "agy-a753ef73", resume=True)
    mark.assert_called_once_with(42)
    release.assert_called_once_with(42, "claim")
    assert out["delivered"] is True
    assert out["woke"] is False
