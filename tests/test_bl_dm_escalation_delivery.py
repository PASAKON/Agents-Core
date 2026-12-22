"""The COO escalation fallback says `delivered` only when the woken session can read the letter."""
from __future__ import annotations

import json

import pytest

import lib.mailbox as mailbox_mod
import tools.mail_wake as mail_wake_mod
import tools.send_to_agy as send_to_agy_mod
import tools.send_to_cxo as send_to_cxo_mod
from tools.bl_dm import cli


@pytest.fixture
def world(tmp_path, monkeypatch):
    """Every outbound path is a fake; each call is written down."""
    calls: dict[str, list] = {"agy": [], "mail": [], "wake": []}
    state = {"live_coo": "synthsid", "woke": True, "saved_body": None}

    def agy(*a, **_kw):
        calls["agy"].append(a)
        raise RuntimeError("synthetic: room unreachable")

    def mail(to_role, to_sid, body, *_a, **_kw):
        calls["mail"].append((to_role, to_sid, body))
        path = tmp_path / "letter.json"
        saved = body if state["saved_body"] is None else state["saved_body"]
        path.write_text(json.dumps({"body": saved}), encoding="utf-8")
        return path

    def wake(box, label=""):
        calls["wake"].append(box)
        return {"woke": state["woke"], "reason": "woke" if state["woke"] else "no live session reached"}

    monkeypatch.setattr(send_to_agy_mod, "send", agy)
    monkeypatch.setattr(send_to_agy_mod, "current_host", lambda env=None: "contabo")
    monkeypatch.setattr(mailbox_mod, "send", mail)
    monkeypatch.setattr(mail_wake_mod, "wake", wake)
    monkeypatch.setattr(send_to_cxo_mod, "_active_session_id", lambda role: state["live_coo"])
    return calls, state


@pytest.mark.parametrize("text", ["", "   \n\t "])
def test_an_empty_alert_is_refused_before_anything_is_sent(world, text):
    calls, _ = world
    res = cli.deliver_coo_escalation_alert(text, explicit_recipient="contabo:project_head-synthcoo1")
    assert res["delivered"] is False and res["channel"] == "refused"
    assert calls == {"agy": [], "mail": [], "wake": []}


def test_a_room_on_another_machine_cannot_be_reached_by_a_local_letter(world, capsys):
    calls, _ = world
    res = cli.deliver_coo_escalation_alert("synthetic body", explicit_recipient="mac:project_head-synthcoo1")
    assert res["delivered"] is False and res["channel"] == "failed"
    assert calls["mail"] == [] and calls["wake"] == []
    assert "NOT delivered" in capsys.readouterr().err


def test_no_named_session_goes_to_the_live_coo_box(world):
    calls, _ = world
    res = cli.deliver_coo_escalation_alert("synthetic body", explicit_recipient="coo")
    assert res["delivered"] is True and res["recipient"] == "coo-synthsid"
    assert calls["mail"] == [("coo", "synthsid", "synthetic body")] and calls["wake"] == ["coo-synthsid"]


def test_with_no_live_coo_session_nothing_is_written_to_a_box_nobody_reads(world):
    calls, state = world
    state["live_coo"] = None
    res = cli.deliver_coo_escalation_alert("synthetic body", explicit_recipient="coo")
    assert res["delivered"] is False and calls["mail"] == [] and calls["wake"] == []


def test_a_letter_that_does_not_hold_the_text_wakes_nobody(world):
    calls, state = world
    state["saved_body"] = ""
    res = cli.deliver_coo_escalation_alert("synthetic body", explicit_recipient="contabo:project_head-synthcoo1")
    assert res["delivered"] is False and calls["wake"] == []


def test_a_wake_that_reaches_no_session_is_not_delivered(world):
    _, state = world
    state["woke"] = False
    res = cli.deliver_coo_escalation_alert("synthetic body", explicit_recipient="contabo:project_head-synthcoo1")
    assert res["delivered"] is False and "no live session reached" in res["detail"]
