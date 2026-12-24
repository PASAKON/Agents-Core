"""lunar_watch: one log, one alarm, no model, no customer text."""
import json
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from tools import lunar_watch as w

NOW = datetime(2026, 12, 24, 12, 0, tzinfo=timezone.utc)


def ago(minutes: float) -> str:
    return (NOW - timedelta(minutes=minutes)).isoformat(timespec="seconds").replace("+00:00", "Z")


@pytest.fixture
def box(tmp_path):
    agent, care = tmp_path / "agent", tmp_path / "care"
    agent.mkdir(), care.mkdir()
    dbs = {"cron": agent / "lunar_cron.sqlite3", "agno": agent / "lunar_agno.db",
           "mx": care / "care_runtime.db", "bl": care / "care_bl_runtime.db", "dm": tmp_path / "dm.sqlite3"}
    run_sql(dbs["cron"], "CREATE TABLE lunar_cron_runs(id INTEGER PRIMARY KEY, job_id, started_at, finished_at, "
                         "duration_ms, ok, summary)")
    run_sql(dbs["agno"], "CREATE TABLE lunar_sessions_runs(run_id, session_id, status, created_at INTEGER, run_data)")
    for k in ("mx", "bl"):
        run_sql(dbs[k], "CREATE TABLE care_state(key, value, updated_at)",
                "CREATE TABLE care_outbox(id INTEGER PRIMARY KEY, state, updated_at)",
                "CREATE TABLE care_queue(customer_id, received_at, round_id, text)")
    run_sql(dbs["dm"], "CREATE TABLE conversations(id INTEGER PRIMARY KEY, user_handle, stage, needs_human, "
                       "last_user_msg_at, last_out_at, last_handled_preview)",
            "CREATE TABLE messages(conversation_id, ts, text)")
    for job in w.SILENT_AFTER_MIN:
        job_run(dbs, job, 1)
    letters = []

    def go(now=NOW, answer=True):
        return w.run(tmp_path / "log.sqlite3", agent=agent, care=care, dm=dbs["dm"], now=now,
                     tell=lambda body: letters.append(body) or answer)
    return dbs, go, letters


def run_sql(path, *statements):
    with sqlite3.connect(path) as c:
        for s in statements:
            c.execute(*s) if isinstance(s, tuple) else c.execute(s)


def job_run(dbs, job, minutes, ok=1, summary="{}"):
    run_sql(dbs["cron"], ("INSERT INTO lunar_cron_runs(job_id, started_at, finished_at, duration_ms, ok, summary) "
                          "VALUES (?,?,?,?,?,?)", (job, ago(minutes), ago(minutes), 1, ok, summary)))


def test_a_healthy_system_sends_nothing(box):
    _, go, letters = box
    assert go()["open_problems"] == [] and letters == []


def test_a_busy_browser_is_logged_as_that_and_three_in_a_row_is_a_problem(box):
    dbs, go, letters = box
    for m in (0.9, 0.8):
        job_run(dbs, "bl_tiktok_dm_defense", m, 0, '{"lock_held": true, "error": "HomeLockHeld: x"}')
    r = go()
    assert r["events_24h"]["bl_tiktok_dm_defense/browser_busy"] == 2 and letters == []
    job_run(dbs, "bl_tiktok_dm_defense", 0.7, 0, '{"lock_held": true}')
    assert "browser_busy" in go()["open_problems"][0]["detail"] and len(letters) == 1


def test_a_job_that_stops_running_is_noticed_without_any_error_row(box):
    dbs, go, letters = box
    run_sql(dbs["cron"], "DELETE FROM lunar_cron_runs WHERE job_id='bl_tiktok_dm_followup'")
    job_run(dbs, "bl_tiktok_dm_followup", 121)
    assert [p["feature"] for p in go()["open_problems"]] == ["bl_tiktok_dm_followup"]


def test_one_letter_per_problem_then_a_reminder_after_a_day_and_silence_once_it_is_fixed(box):
    dbs, go, letters = box
    run_sql(dbs["bl"], f"INSERT INTO care_outbox VALUES (33, 'failed', '{ago(5)}')")
    go(), go(NOW + timedelta(minutes=5))
    assert len(letters) == 1 and "33" in letters[0]
    later = NOW + timedelta(hours=25)
    go(later)
    assert len(letters) == 2
    run_sql(dbs["bl"], "UPDATE care_outbox SET state='sent'")
    assert not any("33" in p["detail"] for p in go(later)["open_problems"])


def test_a_failed_row_stops_being_reported_after_a_week(box):
    dbs, go, letters = box
    run_sql(dbs["bl"], f"INSERT INTO care_outbox VALUES (33, 'failed', '{ago(8 * 24 * 60)}')")
    assert go()["open_problems"] == [] and letters == []


def test_a_letter_that_was_not_delivered_is_tried_again(box):
    dbs, go, letters = box
    run_sql(dbs["bl"], f"INSERT INTO care_outbox VALUES (1, 'failed', '{ago(5)}')")
    assert go(answer=False)["letter"] == {"due": 1, "sent": False}
    assert go()["letter"] == {"due": 1, "sent": True}
    assert len(letters) == 2


def test_line_sender_off_stuck_row_and_unread_customer(box):
    dbs, go, letters = box
    run_sql(dbs["mx"], f"INSERT INTO care_state VALUES ('care_sender_enabled', 'false', '{ago(31)}')",
            f"INSERT INTO care_outbox VALUES (7, 'sending', '{ago(21)}')",
            f"INSERT INTO care_outbox VALUES (8, 'pending', '{ago(2)}')",
            f"INSERT INTO care_queue VALUES ('Uabc', '{ago(61)}', NULL, 'ความลับลูกค้า')",
            f"INSERT INTO care_queue VALUES ('Udef', '{ago(500)}', 'r1', 'x')")
    assert len(go()["open_problems"]) == 3
    assert "ความลับ" not in letters[0] and "Uabc" not in letters[0]


def test_only_a_chat_nobody_finished_looking_at_is_a_problem(box):
    dbs, go, _ = box
    rows = {"never_seen": (0, 61, None, None), "stale": (0, 61, 70, "คุณ: ใช้โบรกไหนอยู่ครับ"),
            "person_answered": (0, 61, 70, "ได้เลยครับ คนตอบเอง"), "needs_no_reply": (0, 61, 70, "ขอบคุณครับ"),
            "handed_over": (1, 61, 70, None), "just_now": (0, 5, 70, None), "answered": (0, 90, 70, None)}
    for i, (name, (human, user, out, preview)) in enumerate(rows.items(), 1):
        run_sql(dbs["dm"], ("INSERT INTO conversations VALUES (?,?,'replied',?,?,?,?)",
                            (i, name, human, ago(user), ago(out) if out else None, preview)),
                ("INSERT INTO messages VALUES (?,?,?)", (i, ago(70), "สวัสดีครับ\nใช้โบรกไหนอยู่ครับ")),
                ("INSERT INTO messages VALUES (?,?,?)", (i, ago(user), "ขอบคุณครับ")))
    assert {p["detail"].split()[0] for p in go()["open_problems"]} == {"@never_seen", "@stale"}


def test_tokens_are_counted_once_per_turn_and_survive_a_pruned_agno_table(box):
    dbs, go, _ = box
    data = json.dumps({"model": "m", "metrics": {"input_tokens": 100, "output_tokens": 20, "cache_read_tokens": 60}})
    ts = int(NOW.timestamp()) - 60
    for i in range(2):
        run_sql(dbs["agno"], ("INSERT INTO lunar_sessions_runs VALUES (?,?,?,?,?)",
                              (f"r{i}", "bl_tiktok_dm:someone", "COMPLETED", ts, data)))
    go()
    run_sql(dbs["agno"], "DELETE FROM lunar_sessions_runs")
    assert go()["tokens_by_day"] == {"2026-12-24": {"bl_tiktok_dm": {
        "turns": 2, "input": 200, "cached": 120, "output": 40, "per_turn": 120}}}


def test_an_unreadable_ledger_is_reported_and_hides_nothing_else(box):
    dbs, go, _ = box
    dbs["dm"].unlink()
    run_sql(dbs["bl"], f"INSERT INTO care_outbox VALUES (1, 'failed', '{ago(5)}')")
    assert {p["feature"] for p in go()["open_problems"]} == {"tiktok_dm", "line_black_liquidity"}
