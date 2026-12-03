"""Care escalations go to the live COO mailbox, not a Mac AGY conversation (CTO check 3 Dec 2026)."""
from tools import care_outbox


def test_escalation_goes_to_live_coo_mailbox(monkeypatch):
    from lib import mailbox
    from tools import agent_transport, mail_wake, send_to_agy

    sent, woke = [], []
    monkeypatch.setattr(agent_transport, "_active_session_id", lambda role: "abc12345" if role == "coo" else None)
    monkeypatch.setattr(mailbox, "send", lambda *a, **k: sent.append((a, k)))
    monkeypatch.setattr(mail_wake, "wake", lambda box, label="": woke.append(box))
    monkeypatch.setattr(send_to_agy, "send", lambda *a, **k: (_ for _ in ()).throw(AssertionError("agy route used")))

    ok = care_outbox.notify_coo_escalation(customer_id="Uxxx", display_name="T", round_id="r1", reason="needs COO")
    assert ok is True
    (args, kw), = sent
    assert args[:2] == ("coo", "abc12345") and args[3:] == ("system", "care-mooniex")
    assert kw["kind"] == "blocker" and "needs COO" in args[2]
    assert woke == ["coo-abc12345"]


def test_no_live_coo_returns_false(monkeypatch):
    from tools import agent_transport

    monkeypatch.setattr(agent_transport, "_active_session_id", lambda role: None)
    assert care_outbox.notify_coo_escalation(customer_id="U", display_name="T", round_id="r", reason="x") is False


def test_explicit_box_keeps_agy_route(monkeypatch):
    from tools import send_to_agy

    calls = []
    monkeypatch.setattr(send_to_agy, "send", lambda box, body, from_box: calls.append(box) or {"ok": True})
    assert care_outbox.notify_coo_escalation(customer_id="U", display_name="T", round_id="r", reason="x",
                                             coo_box="cto-agy-1") is True
    assert calls == ["cto-agy-1"]
