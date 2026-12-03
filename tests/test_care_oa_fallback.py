"""Offline OA replay through the real CareGate and persistent runtime."""
import sqlite3

import pytest

from tools import care_outbox, care_runner


@pytest.fixture
def replay(tmp_path, monkeypatch):
    monkeypatch.setattr(care_runner.care_inbox, "_load_claudeflow_supabase_creds", lambda: (None, None))
    monkeypatch.setattr(care_runner.care_inbox, "_load_line_access_token", lambda: None)
    monkeypatch.setattr(care_runner, "_stage_customer_media", lambda *a, **k: (tmp_path, []))
    monkeypatch.setattr(care_outbox, "notify_coo_escalation", lambda **k: True)
    calls, drains, marked = [], [], []
    thread = {"name": "Customer", "unread": 1, "time": "Yesterday"}
    chat = {"ok": True, "text": "Hello"}
    decision = {"action": "reply", "bubbles": ["Hello there"]}

    def run(**overrides):
        kwargs = dict(
            db_path=tmp_path / "care.db", force_outside_hours=True, live_send=True,
            fetch_ready_fn=lambda **k: {"ok": True, "rows": []},
            fetch_oa_fn=lambda **k: {"ok": True, "threads": [thread]},
            read_oa_fn=lambda name: dict(chat),
            turn_fn=lambda **k: calls.append(k) or dict(decision),
            drain_fn=lambda **k: drains.append(k) or {"ok": True},
            mark_done_fn=lambda ids: marked.extend(ids),
        )
        kwargs.update(overrides)
        return care_runner.run_hourly_batch(**kwargs)

    return run, thread, chat, decision, calls, drains, marked


def test_unread_processed_once_across_runs(replay, tmp_path):
    run, thread, chat, _, calls, drains, marked = replay
    assert len(run()["threads"]) == 1
    assert run()["status"] == "idle_zero_tokens"
    assert len(calls) == 1
    assert marked == []
    assert all(d["live"] is False for d in drains)
    with sqlite3.connect(tmp_path / "care.db") as conn:
        assert conn.execute("SELECT count(*) FROM care_processed_threads").fetchone()[0] == 1
    chat["text"] = "Another question"
    assert len(run()["threads"]) == 1
    assert len(calls) == 2


def test_today_without_unread_and_old_thread_ignored(replay):
    run, thread, _, _, calls, _, _ = replay
    thread.update(unread=0, time="Yesterday")
    assert run()["status"] == "idle_zero_tokens"
    assert not calls
    thread["time"] = "10:42"
    assert len(run()["threads"]) == 1


def test_queue_preferred_and_message_id_dedupes_oa(replay):
    run, thread, chat, _, calls, _, marked = replay
    thread.update(sender_id="Ucustomer")
    chat["last_message_id"] = "123"
    row = {"id": 7, "sender_id": "Ucustomer", "status": "ready", "line_content_id": "123",
           "message_type": "text", "payload": {"text": "Hello"}}
    run(fetch_ready_fn=lambda **k: {"ok": True, "rows": [row]},
        fetch_oa_fn=lambda **k: pytest.fail("OA must only run on empty queue"))
    assert marked == [7]
    assert run()["status"] == "idle_zero_tokens"
    assert len(calls) == 1


@pytest.mark.parametrize("action,bubble", [("reply", "Please send QR"), ("escalate", "Checking")])
def test_oa_preserves_holds(replay, tmp_path, action, bubble):
    run, _, _, decision, _, _, _ = replay
    decision.update(action=action, bubbles=[bubble], reason="Review")
    assert run()["threads"][0]["action"].startswith("held:")
    with sqlite3.connect(tmp_path / "care.db") as conn:
        state, reason = conn.execute("SELECT state,last_error FROM care_outbox WHERE message_kind='care_reply'").fetchone()
    assert state == "dropped"
    assert reason.startswith("held_for_coo:")


def test_read_failure_is_retriable(replay):
    run, _, chat, _, calls, _, _ = replay
    chat["ok"] = False
    with pytest.raises(RuntimeError, match="oa_fallback_read_failed"):
        run()
    assert not calls
    chat["ok"] = True
    assert len(run()["threads"]) == 1


def test_new_message_id_with_same_text_is_processed(replay):
    run, _, chat, _, calls, _, _ = replay
    chat["last_message_id"] = "123"
    run()
    chat["last_message_id"] = "124"
    run()
    assert len(calls) == 2
    assert run()["status"] == "idle_zero_tokens"


def test_failed_turn_is_not_marked_processed(replay):
    run, _, _, _, calls, _, _ = replay

    def fail(**kwargs):
        raise RuntimeError("model unavailable")

    with pytest.raises(RuntimeError, match="model unavailable"):
        run(turn_fn=fail)
    assert len(run()["threads"]) == 1
    assert len(calls) == 1
