"""The PM wake must not wait for the PM's whole turn (27 Dec 2026: 68 of 71 delivered wakes were logged as failed)."""
import types

from tools import pm_watch

AID = "c4ce0907-373e-434e-a6db-382d2d19c307"


def _wake(monkeypatch, result):
    calls = []
    monkeypatch.setattr(pm_watch, "_default_paseo_run", lambda *a, **kw: calls.append(a) or result)
    return pm_watch._default_waker({"agent_id": AID}, "-- hello"), calls


def test_wake_returns_at_once_and_queues(monkeypatch):
    res, calls = _wake(monkeypatch, types.SimpleNamespace(returncode=0))
    assert res["woke"] is True and "error" not in res
    assert calls == [("agent", "send", "--no-wait", "--behavior", "queue", AID, "--", "-- hello")]


def test_a_failed_wake_says_why(monkeypatch):
    assert "timed out" in _wake(monkeypatch, None)[0]["error"]
    assert "rc=3" in _wake(monkeypatch, types.SimpleNamespace(returncode=3))[0]["error"]
