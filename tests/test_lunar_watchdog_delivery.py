"""The live delivery step of the goal watchdog, and the gateway's answer to a crash. Made-up data only."""
import json
import threading
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from http.server import ThreadingHTTPServer

import pytest

from lib.crm.central_crm import CentralCrmStore
from tools import lunar_gateway_api
from tools import lunar_goal_watchdog as wd
from tools.bl_dm import browser as dm_browser
from tools.bl_dm.ledger import DMLedger


def _iso(delta: timedelta) -> str:
    return (datetime.now(timezone.utc) + delta).isoformat(timespec="seconds").replace("+00:00", "Z")


class _FakeBrowser:
    sent: list = []
    outcome: object = None
    send_clicked = False

    def __init__(self, **_kw):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return None

    def _ensure_page(self):
        return None

    def send_dm(self, handle, text, **kw):
        if isinstance(self.outcome, Exception):
            raise self.outcome
        type(self).sent.append(handle)
        return {"status": "sent", "sent_parts": 1}


@pytest.fixture
def browser(monkeypatch):
    _FakeBrowser.sent, _FakeBrowser.outcome, _FakeBrowser.send_clicked = [], None, False
    monkeypatch.setattr(dm_browser, "BlDmBrowser", _FakeBrowser)
    return _FakeBrowser


def _ledger(path, handle, *, out_age_h=None, in_age_h=1):
    with DMLedger(path) as led:
        conv = led.upsert_conversation(handle, stage="replied")
        for direction, age in (("in", in_age_h), ("out", out_age_h)):
            if age is not None:
                led.record_message(conversation_id=conv["id"], user_handle=handle, direction=direction,
                                   mode="defense", text="made up", status="sent", ts=_iso(-timedelta(hours=age)))


def _deliver(state_dir, handle="synth_user"):
    return wd._default_deliver_message(
        platform="tiktok_dm", channel_slug="mooniex", platform_user_id=handle, display_name="Synth",
        text="hello", live_send=True, bl_dm_state_dir=state_dir,
    )


def test_tiktok_dm_is_sent_and_recorded(tmp_path, browser):
    _ledger(tmp_path, "synth_user")
    assert _deliver(tmp_path)["ok"] is True
    with DMLedger(tmp_path) as led:
        assert led.get_conversation(user_handle="synth_user")["last_out_at"]
    assert _deliver(tmp_path)["code"] == "recent_outbound"  # the record stops a second send
    assert browser.sent == ["synth_user"]


def test_closed_window_and_send_errors_are_coded(tmp_path, browser):
    _ledger(tmp_path, "synth_old", in_age_h=60)
    assert _deliver(tmp_path, "synth_old")["code"] == "tiktok_48h_window_closed"
    assert _deliver(tmp_path, "synth_new")["code"] == "no_dm_record"
    assert _deliver(tmp_path / "nowhere", "synth_new")["code"] == "no_dm_record"
    _ledger(tmp_path, "synth_new")
    browser.outcome = dm_browser.DmRefused("dm_privacy_blocked")
    assert _deliver(tmp_path, "synth_new")["code"] == "dm_blocked"
    browser.outcome = dm_browser.LiveGateBlocked("no key")
    assert _deliver(tmp_path, "synth_new")["code"] == "not_sent:LiveGateBlocked"
    browser.send_clicked = True
    for outcome in (RuntimeError("page closed"), dm_browser.DmRefused("blocked")):
        browser.outcome = outcome
        assert _deliver(tmp_path, "synth_new")["code"] == "send_unconfirmed"
    assert browser.sent == []


def _crm(tmp_path, handles):
    store = CentralCrmStore(sqlite_path=tmp_path / "crm.sqlite3")
    for h in handles:
        store.upsert_turn({"ts": _iso(-timedelta(days=2)), "platform": "tiktok_dm", "channel_slug": "black_liquidity",
                           "platform_user_id": h, "display_name": h, "waiting_for": "broker",
                           "next_action_type": "dm_followup", "next_action_at": _iso(-timedelta(hours=1))})
    return store


def test_one_bad_case_does_not_stop_the_others(tmp_path, capsys):
    store = _crm(tmp_path, ["synth_bad", "synth_good"])

    def deliver(**kw):
        if kw["platform_user_id"] == "synth_bad":
            raise TypeError("private " + "words")
        return {"ok": True}

    res = wd.run_goal_watchdog(store, live_send=False, deliver_fn=deliver)
    assert (res["ok"], res["errors"], res["proactive_messages_sent"]) == (True, 1, 1)
    logged = capsys.readouterr().err
    assert "TypeError" in logged and "private words" not in logged
    assert store.list_due_goal_cases(now_iso=_iso(timedelta()), limit=10) == []  # the bad one waits


def test_unconfirmed_send_is_never_retried(tmp_path):
    store = _crm(tmp_path, ["synth_maybe"])
    letters = []
    res = wd.run_goal_watchdog(store, live_send=False, notify_coo_fn=letters.append,
                               deliver_fn=lambda **k: {"ok": False, "code": "send_unconfirmed"})
    assert res["send_unconfirmed"] == 1 and len(letters) == 1
    assert store.list_due_goal_cases(now_iso=_iso(timedelta(days=30)), limit=10) == []


def test_gateway_crash_answers_json(capsys):
    class _Boom:
        def dispatch(self, *_a):
            raise KeyError("private " + "words")

    server = ThreadingHTTPServer(("127.0.0.1", 0), lunar_gateway_api.make_http_handler(_Boom()))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        with pytest.raises(urllib.error.HTTPError) as err:
            urllib.request.urlopen(f"http://127.0.0.1:{server.server_address[1]}/x", timeout=20)
        assert err.value.code == 500
        assert json.loads(err.value.read())["error"] == "internal:KeyError"
    finally:
        server.shutdown()
        server.server_close()
    assert "private words" not in capsys.readouterr().err
