"""Offline tests for tools/cos_report_pdf.py (reusing shared lib/report_pdf_layout.py).

100% synthetic test fixtures (zero real figures, customer names, handles, or IDs).
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import sqlite3

from lib import report_pdf_layout as layout
from tools import cos_report_pdf as cos

TH = timezone(timedelta(hours=7))


def _fake_meta(tmp_path: Path) -> Path:
    p = tmp_path / "private_meta.json"
    p.write_text(
        json.dumps({
            "company": {
                "name_th": "บริษัท ทดสอบ จำกัด",
                "name_en": "SYNTHETIC CO., LTD.",
                "reg_id": "0000000000000",
                "approved_by_title": "Approved by",
                "approved_by_name": "Test Signatory",
            },
            "fonts_and_render": {"thai_font_ttf": "", "chromium_bin": "", "pdftoppm_dpi": 180},
        }),
        encoding="utf-8",
    )
    return p


def _fake_pdf(html_path: Path, pdf_path: Path, **_: object) -> Path:
    assert html_path.is_file()
    pdf_path.parent.mkdir(parents=True, exist_ok=True)
    pdf_path.write_bytes(b"%PDF-1.4\n% synthetic ops pdf\n")
    return pdf_path


def _make_dm_db(path: Path) -> None:
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE messages (direction TEXT, status TEXT, ts TEXT);
        CREATE TABLE escalations (mode TEXT, created_at TEXT);
        INSERT INTO messages VALUES ('in', 'ok', '2027-01-03T10:00:00+07:00');
        INSERT INTO messages VALUES ('out', 'sent', '2027-01-03T10:05:00+07:00');
        INSERT INTO escalations VALUES ('live', '2027-01-03T11:00:00+07:00');
        """
    )
    conn.commit()
    conn.close()


def _make_comment_db(path: Path) -> None:
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE actions (kind TEXT, status TEXT, updated_at TEXT);
        INSERT INTO actions VALUES ('reply', 'sent', '2027-01-03T08:00:00Z');
        INSERT INTO actions VALUES ('reply', 'retry_ok', '2027-01-03T09:00:00Z');
        INSERT INTO actions VALUES ('reply', 'skipped', '2027-01-03T10:00:00Z');
        """
    )
    conn.commit()
    conn.close()


def _make_openchat_db(path: Path) -> None:
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE post_queue (group_slug TEXT, state TEXT, created_at TEXT, finished_at TEXT);
        INSERT INTO post_queue VALUES ('mooniex_vip', 'done', '2027-01-03T05:00:00Z', '2027-01-03T05:02:00Z');
        INSERT INTO post_queue VALUES ('mooniex_tradetech', 'done', '2027-01-03T06:00:00Z', '2027-01-03T06:02:00Z');
        """
    )
    conn.commit()
    conn.close()


def _make_care_db(path: Path) -> None:
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE care_outbox (state TEXT, created_at TEXT, sent_at TEXT, recipient_id TEXT, last_error TEXT);
        CREATE TABLE care_queue (received_at TEXT, customer_id TEXT);
        CREATE TABLE care_escalations (round_id TEXT, state TEXT);
        CREATE TABLE care_followups (followup_count INTEGER, last_followup_at TEXT);
        CREATE TABLE care_follow_event_counts (event_date_th TEXT, event_type TEXT);
        INSERT INTO care_queue VALUES ('2027-01-03T10:00:00+07:00', 'u1');
        INSERT INTO care_outbox VALUES ('sent', '2027-01-03T10:01:00+07:00', '2027-01-03T10:01:00+07:00', 'u1', '');
        INSERT INTO care_followups VALUES (2, '2027-01-03T10:02:00+07:00');
        INSERT INTO care_follow_event_counts VALUES ('2027-01-03', 'follow');
        INSERT INTO care_follow_event_counts VALUES ('2027-01-03', 'unfollow');
        """
    )
    conn.commit()
    conn.close()


class _FakeConn:
    def __init__(self) -> None:
        self.queries: list[str] = []

    def execute(self, sql: str, params=()):
        assert "%s" not in sql, "lib.db.get_conn() requires '?' placeholders, never %s"
        self.queries.append(sql)

        class _Cur:
            def __init__(self, rows, one):
                self._rows = rows
                self._one = one

            def fetchall(self):
                return self._rows

            def fetchone(self):
                return self._one

        if "partner_accounts" in sql:
            return _Cur([("xm", 3), ("exness", 5)], None)
        return _Cur([], (4,))


def test_cos_report_all_5_cadences_uses_qmark_and_line_only_daily_weekly(tmp_path: Path):
    meta_path = _fake_meta(tmp_path)
    dm1, dm2 = tmp_path / "bl_dm.sqlite3", tmp_path / "mpk_dm.sqlite3"
    _make_dm_db(dm1)
    _make_dm_db(dm2)
    cm1, cm2 = tmp_path / "bl_cm.sqlite3", tmp_path / "mpk_cm.sqlite3"
    _make_comment_db(cm1)
    _make_comment_db(cm2)
    oc = tmp_path / "queue.sqlite3"
    _make_openchat_db(oc)
    cr1, cr2 = tmp_path / "care1.db", tmp_path / "care2.db"
    _make_care_db(cr1)
    _make_care_db(cr2)
    rev = tmp_path / "reviews.jsonl"
    rev.write_text(json.dumps({"ts": "2027-01-03T09:00:00+07:00", "rating_stars": 5}) + "\n", encoding="utf-8")
    open_md = tmp_path / "OPEN.md"
    open_md.write_text("| 1 | Task A | CTO | open |\n| 2 | Task B | COS | DONE |\n", encoding="utf-8")
    fake_conn = _FakeConn()

    @contextmanager
    def _conn_ctx():
        yield fake_conn

    now = datetime(2027, 1, 4, 9, 5, tzinfo=TH)

    def _collector(cad, key, **kw):
        return cos.collect_cos_data(
            cad, key,
            is_backfill=kw.get("is_backfill", False),
            now_utc=now,
            partner_conn_ctx=_conn_ctx,
            care_dbs=(("@mooniex", cr1), ("@484hmkqs", cr2)),
            dm_dbs=(("@black_liquidity", dm1), ("@mypasakon", dm2)),
            comment_dbs=(("@black_liquidity", cm1), ("@mypasakon", cm2)),
            openchat_db=oc,
            reviews_path=rev,
            open_md_path=open_md,
        )

    for cad, key, want_line in (
        ("daily", "2027-01-03", True),
        ("weekly", "2026-W53", True),
        ("monthly", "2027-01", False),
        ("quarterly", "2027-Q1", False),
        ("annual", "2027", False),
    ):
        rc, out = cos.generate_cos_report(
            cad, key, tmp_path / cad,
            is_backfill=(cad == "daily"),
            private_meta_path=meta_path,
            now_utc=now,
            collector_fn=_collector,
            pdf_renderer=_fake_pdf,
        )
        assert rc == 0 and out["status"] == "ok"
        assert out["md5"] == hashlib.md5(Path(out["pdf_path"]).read_bytes()).hexdigest()
        assert out["totals"]["total_signups"] == 8
        assert out["totals"]["total_in"] == 4
        assert out["totals"]["total_out"] == 10
        assert fake_conn.queries and all("%s" not in q for q in fake_conn.queries)
        html_txt = (tmp_path / cad / f"{Path(out['filename']).stem}.html").read_text(encoding="utf-8")
        assert "A4 portrait" in html_txt
        if cad == "daily":
            assert "[BACKFILL]" in html_txt
        if want_line:
            assert isinstance(out["line_text"], str) and "ยอดสมัครรวม" in out["line_text"]
            assert "**" not in out["line_text"] and "⚠️ แจ้งเตือนเพิ่มเติม" in out["line_text"]
        else:
            assert out["line_text"] is None


def test_cos_missing_sources_exit_2_and_allow_partial_prints_no_data_never_zero(tmp_path: Path):
    meta_path = _fake_meta(tmp_path)

    def _empty_collector(cad, key, **kw):
        return cos.collect_cos_data(
            cad, key,
            care_dbs=(("@mooniex", tmp_path / "m1.db"),),
            dm_dbs=(("@black_liquidity", tmp_path / "m2.db"),),
            comment_dbs=(("@black_liquidity", tmp_path / "m3.db"),),
            openchat_db=tmp_path / "m4.db",
            reviews_path=tmp_path / "m5.jsonl",
            open_md_path=tmp_path / "m6.md",
        )

    rc_wait, wait_out = cos.generate_cos_report(
        "daily", "2027-01-03", tmp_path / "w",
        private_meta_path=meta_path,
        collector_fn=_empty_collector,
        pdf_renderer=_fake_pdf,
    )
    assert rc_wait == 2 and wait_out["status"] == "waiting" and wait_out["pdf_path"] is None

    rc_ok, out = cos.generate_cos_report(
        "daily", "2027-01-03", tmp_path / "p",
        allow_partial_gross=True,
        private_meta_path=meta_path,
        collector_fn=_empty_collector,
        pdf_renderer=_fake_pdf,
    )
    assert rc_ok == 0 and out["status"] == "ok"
    assert out["totals"]["total_signups"] is None
    assert out["totals"]["total_in"] is None
    assert out["totals"]["total_out"] is None
    html_txt = (tmp_path / "p" / f"{Path(out['filename']).stem}.html").read_text(encoding="utf-8")
    assert layout.NO_DATA_LABEL in html_txt
    assert layout.NO_DATA_LABEL in out["line_text"]
