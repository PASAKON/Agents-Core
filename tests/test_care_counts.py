"""tools/care_counts.py: counts only. Every customer, id and text here is made up."""
import json
import sqlite3
from datetime import datetime, timedelta, timezone

from tools import care_counts as m

NOW = datetime(2026, 12, 23, 3, 0, tzinfo=timezone.utc)


def make_db(path, *, followups=True):
    c = sqlite3.connect(path)
    c.execute("CREATE TABLE care_outbox (state, created_at, sent_at, recipient_id, last_error)")
    c.execute("CREATE TABLE care_queue (received_at, customer_id, text, display_name)")
    c.execute("CREATE TABLE care_escalations (round_id, customer_id, reason, state)")
    day = NOW.isoformat()
    c.executemany("INSERT INTO care_outbox VALUES (?,?,?,?,?)", [
        ("sent", day, day, "SECRET-ID", None),
        ("sent", day, "2026-12-22T17:30:00+00:00", "SECRET-ID", None),          # 00:30 on the 23rd in Thailand
        ("failed", day, None, "SECRET-ID", "held_for_coo:SECRET-TEXT"),
        ("failed", day, None, "SECRET-ID", "SECRET TEXT without a code"),
        ("sent", "2026-11-01T00:00:00+00:00", "2026-11-01T00:00:00+00:00", "OLD", None)])
    c.execute("INSERT INTO care_queue VALUES (?,?,?,?)", (day, "SECRET-ID", "SECRET-TEXT", "Made Up"))
    c.executemany("INSERT INTO care_escalations VALUES (?,?,?,?)", [
        ((NOW - timedelta(hours=50)).isoformat(), "SECRET-ID", "asks about U0123456789abcdef", "pending"),
        (day, "SECRET-ID", "SECRET-TEXT", "resolved")])
    if followups:
        c.execute("CREATE TABLE care_followups (followup_count, last_followup_at)")
        c.execute("INSERT INTO care_followups VALUES (2, ?)", (day,))
    c.commit()
    c.close()


def test_counts_by_thai_day_and_nothing_personal(tmp_path):
    make_db(tmp_path / "care_runtime.db")
    make_db(tmp_path / "care_bl_runtime.db", followups=False)
    out = m.build(tmp_path, now=NOW, days=7)
    a = out["accounts"]["mooniex"]
    assert a["days"] == {"2026-12-23": {"messages_received": 1, "replies_failed": 2, "replies_sent": 2}}
    assert a["customers"] == {"sent_to": 1, "wrote_in": 1}
    assert a["errors"] == {"held_for_coo": 1, "other": 1}
    assert [h["age_hours"] for h in a["open_handoffs"]] == [50.0]
    assert a["followups"]["sent_total"] == 2 and out["accounts"]["black_liquidity"]["followups"] is None
    assert "SECRET" not in json.dumps(out)


def test_the_file_is_group_readable_only_and_a_missing_db_is_reported(tmp_path):
    make_db(tmp_path / "care_runtime.db")
    out = tmp_path / "report" / "line-counts.json"
    assert m.main(["--state-dir", str(tmp_path), "--out", str(out), "--group", ""]) == 1
    assert out.stat().st_mode & 0o777 == 0o640 and out.parent.stat().st_mode & 0o007 == 0
    assert json.loads(out.read_text())["accounts"]["black_liquidity"] == {"error": "OperationalError"}
    cases = json.loads(out.with_name(m.HANDOFFS).read_text())["cases"]
    assert out.with_name(m.HANDOFFS).stat().st_mode & 0o777 == 0o640
    assert [(c["channel"], c["customer"], c["reason"]) for c in cases] == [
        ("mooniex", "Made Up", "asks about [line-id]")]
    assert "SECRET" not in json.dumps(cases)
