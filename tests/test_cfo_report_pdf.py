"""Offline tests for lib/report_pdf_layout.py and tools/cfo_report_pdf.py.

Zero real money figures, company names, registration IDs, personal names, client names,
or Drive folder IDs — 100% synthetic test fixtures.
"""
from __future__ import annotations

import hashlib
import json
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

from lib import report_pdf_layout as layout
from lib.spend_ledger import SpendLedger
from tools import cfo_report_pdf as cfo

TH = timezone(timedelta(hours=7))


def _fake_meta(tmp_path: Path) -> Path:
    meta = {
        "company": {
            "name_th": "บริษัท ทดสอบ จำกัด",
            "name_en": "SYNTHETIC CO., LTD.",
            "reg_id": "0000000000000",
            "office_label": "Synthetic Finance Office",
            "prepared_by_title": "Prepared by",
            "prepared_by_name": "Test Preparer",
            "approved_by_title": "Approved by",
            "approved_by_name": "Test Approver",
        },
        "drive_folders": {"financial_reports": "fld_test_only"},
        "numbering": {
            "report_filenames": {
                "daily": "{YYYY}-{MM}-{DD}_DAILY_Test.pdf",
                "weekly": "{YYYY}-{MM}-{DD}_WEEKLY_{ISO_WEEK}_Test.pdf",
                "monthly": "{ISSUE_YYYY}-{ISSUE_MM}_MONTHLY_{PERIOD_YYYY}-{PERIOD_MM}_Test.pdf",
                "quarterly": "{YYYY}-Q{Q}_QUARTERLY_Test.pdf",
                "annual": "{YYYY}_ANNUAL_FY{YYYY}_Test.pdf",
            }
        },
        "policy": {
            "default_fx_thb_per_usd": 35.0,
            "xm_partner_split_name": "Partner Test",
            "xm_partner_split_ratio": 0.5,
            "xm_expense_deduction_cap_usd": 100.0,
            "sme_tax_reserve_rate": 0.2,
            "exness_manual_rebate_label": "before manual rebate",
            "missing_rebate_label": "รอ API จริง",
            "daily_line_max_chars": 4500,
            "fal_floor_usd": 3.0,
        },
        "fonts_and_render": {
            "thai_font_ttf": "",
            "chromium_bin": "",
            "pdftoppm_dpi": 180,
            "margins_mm": {"top": 15, "right": 15, "bottom": 15, "left": 18},
        },
        "fixed_subscriptions_2027_01": [
            {"vendor": "SynthSub A", "orig": "$10.00", "usd": 10.0, "thb": 350.0, "billing_day": 1},
            {"vendor": "SynthSub B", "orig": "$5.00", "usd": 5.0, "thb": 175.0, "billing_day": 15},
        ],
    }
    p = tmp_path / "private_meta.json"
    p.write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    return p


def _fake_pdf_renderer(html_path: Path, pdf_path: Path, **_: object) -> Path:
    assert html_path.is_file()
    pdf_path.parent.mkdir(parents=True, exist_ok=True)
    pdf_path.write_bytes(b"%PDF-1.4\n% synthetic test pdf\n")
    return pdf_path


def _fake_png_renderer(pdf_path: Path, out_prefix: Path, *, dpi: int = 180, **_: object) -> list[Path]:
    assert pdf_path.is_file() and dpi == 180
    p1 = out_prefix.parent / f"{out_prefix.name}-1.png"
    p1.write_bytes(b"\x89PNG\r\n\x1a\n")
    return [p1]


def _fake_brokers(pf: str, pt: str) -> dict[str, dict[str, object]]:
    return {
        "xm": {"gross_commission_usd": 100.0, "rebate_paid_usd": 20.0, "net_after_rebate_usd": 80.0, "reasons": {}},
        "exness": {"gross_commission_usd": 50.0, "rebate_paid_usd": 10.0, "net_after_rebate_usd": 40.0, "reasons": {}},
    }


def test_layout_period_bounds_and_no_data_formatting():
    assert layout.period_bounds("daily", "2027-01-03") == (date(2027, 1, 3), date(2027, 1, 3))
    assert layout.period_bounds("weekly", "2026-W53") == (date(2026, 12, 28), date(2027, 1, 3))
    assert layout.period_bounds("monthly", "2027-02") == (date(2027, 2, 1), date(2027, 2, 28))
    assert layout.period_bounds("quarterly", "2027-Q2") == (date(2027, 4, 1), date(2027, 6, 30))
    assert layout.period_bounds("annual", "2027") == (date(2027, 1, 1), date(2027, 12, 31))
    assert layout.fmt_usd(None) == layout.NO_DATA_LABEL
    assert layout.fmt_thb(None) == layout.NO_DATA_LABEL
    assert layout.fmt_usd(12.5, paren=True) == "(12.50)"
    assert layout.fmt_usd(12.5, sign_dollar=True) == "$12.50"
    line = layout.format_line_summary(
        title="**Header**",
        subtitle="Sub",
        top_totals=["In: $1"],
        sections=[("# Sec", ["`item` one"])],
        alerts=["ok"],
    )
    assert "**" not in line and "`" not in line and "#" not in line
    assert "- item one" in line and "⚠️ แจ้งเตือนเพิ่มเติม" in line


def test_all_5_cadences_generate_ok_and_line_text_only_daily_weekly(tmp_path: Path):
    meta_path = _fake_meta(tmp_path)
    now = datetime(2027, 1, 5, 10, 0, tzinfo=TH)

    # Synthetic spend_guard snapshot + credit_ledger + spend_ledger.
    data_root = tmp_path / "data"
    sg_dir = data_root / "state" / "spend_guard"
    sg_dir.mkdir(parents=True)
    snaps = [
        {"at": "2027-01-03T01:00:00Z", "fal": {"ok": True, "balance": 10.0}, "openrouter": {"ok": True, "balance": 20.0}},
        {"at": "2027-01-03T05:00:00Z", "fal": {"ok": True, "balance": 8.0}, "openrouter": {"ok": True, "balance": 19.5}},
    ]
    (sg_dir / "snapshots.jsonl").write_text("\n".join(json.dumps(s) for s in snaps) + "\n", encoding="utf-8")

    cl_path = tmp_path / "credit-ledger.jsonl"
    cl_path.write_text(
        json.dumps({"ts": "2027-01-03T10:00:00+07:00", "engine": "flow", "unit": "credits", "amount": 25}) + "\n",
        encoding="utf-8",
    )
    sl = SpendLedger(tmp_path / "spend.sqlite3")
    sl.reserve(lane="cto", provider="gemini", unit="usd", reserved_amount=1.5, reserved_by="tester")

    def _collector(cad, key, meta, **kw):
        return cfo.collect_cfo_data(
            cad, key, meta,
            is_backfill=kw.get("is_backfill", False),
            now_utc=now,
            data_root=data_root,
            broker_fn=_fake_brokers,
            ledger_factory=lambda: sl,
            credit_ledger_path=cl_path,
            credit_snapshot_fn=lambda: {
                "api_rows": [{"id": "fal", "value": 2.5}, {"id": "openrouter", "value": 19.5}],
                "sub_rows": [{"id": "flow", "value": 500}, {"id": "colab", "value": 100}],
                "plans": {"claude": {"left_pct": 80}, "agy": {"left_pct": 60}, "chatgpt": {"left_pct": 90}},
            },
            sponsor_fn=lambda s, e: {"paid": [{"quote_no": "QT1", "sponsor_label": "Sponsor X", "receipt_no": "REC2027010001", "confirmed_amount": 3500, "wht_amount": 0, "quoted_currency": "THB"}], "ar": []},
        )

    cases = (
        ("daily", "2027-01-03", True, "2027-01-03_DAILY_Test.pdf"),
        ("weekly", "2026-W53", True, "2027-01-03_WEEKLY_W53_Test.pdf"),
        ("monthly", "2027-01", False, "2027-02_MONTHLY_2027-01_Test.pdf"),
        ("quarterly", "2027-Q1", False, "2027-Q1_QUARTERLY_Test.pdf"),
        ("annual", "2027", False, "2027_ANNUAL_FY2027_Test.pdf"),
    )
    for cad, key, want_line, want_name in cases:
        rc, out = cfo.generate_cfo_report(
            cad, key, tmp_path / cad,
            is_backfill=(cad == "daily"),
            private_meta_path=meta_path,
            render_png=(cad == "daily"),
            now_utc=now,
            collector_fn=_collector,
            pdf_renderer=_fake_pdf_renderer,
            png_renderer=_fake_png_renderer,
        )
        assert rc == 0
        assert out["status"] == "ok" and out["filename"] == want_name
        pdf_bytes = Path(out["pdf_path"]).read_bytes()
        assert out["md5"] == hashlib.md5(pdf_bytes).hexdigest()
        assert out["totals"]["gross_usd"] == 150.0
        assert out["totals"]["rebate_usd"] == 30.0
        assert out["totals"]["net_usd"] == 120.0
        assert out["totals"]["sponsor_paid_thb"] == 3500.0
        html_txt = (tmp_path / cad / f"{Path(want_name).stem}.html").read_text(encoding="utf-8")
        assert "A4 portrait" in html_txt
        assert "SYNTHETIC CO., LTD." in html_txt
        if cad == "daily":
            assert "[BACKFILL]" in html_txt
            assert len(out["png_paths"]) == 1
        if want_line:
            assert isinstance(out["line_text"], str) and "รายรับรวม" in out["line_text"]
            assert "**" not in out["line_text"] and "MTD" not in out["line_text"]
            if cad == "daily":
                assert "fal.ai ใกล้พื้น $3.00" in out["line_text"]
                assert "SynthSub" not in out["line_text"]
        else:
            assert out["line_text"] is None
    sl.close()


def test_missing_broker_exits_2_waiting_and_partial_prints_no_data_never_zero(tmp_path: Path):
    meta_path = _fake_meta(tmp_path)

    def _broken_brokers(pf: str, pt: str):
        raise RuntimeError("timeout")

    def _collector(cad, key, meta, **kw):
        return cfo.collect_cfo_data(
            cad, key, meta,
            data_root=tmp_path / "empty",
            broker_fn=_broken_brokers,
            ledger_factory=lambda: (_ for _ in ()).throw(RuntimeError("no_db")),
            credit_ledger_path=tmp_path / "missing-ledger.jsonl",
            credit_snapshot_fn=lambda: (_ for _ in ()).throw(RuntimeError("no_snap")),
            sponsor_fn=lambda s, e: (_ for _ in ()).throw(RuntimeError("no_table")),
        )

    rc_wait, wait_out = cfo.generate_cfo_report(
        "daily", "2027-01-03", tmp_path / "w",
        private_meta_path=meta_path,
        collector_fn=_collector,
        pdf_renderer=_fake_pdf_renderer,
    )
    assert rc_wait == 2 and wait_out["status"] == "waiting" and wait_out["pdf_path"] is None and wait_out["line_text"] is None

    rc_part, part_out = cfo.generate_cfo_report(
        "daily", "2027-01-03", tmp_path / "p",
        allow_partial_gross=True,
        private_meta_path=meta_path,
        collector_fn=_collector,
        pdf_renderer=_fake_pdf_renderer,
    )
    assert rc_part == 0 and part_out["status"] == "ok"
    assert part_out["totals"]["gross_usd"] is None
    assert part_out["totals"]["net_usd"] is None
    assert part_out["totals"]["sponsor_paid_thb"] is None
    assert part_out["totals"]["variable_api_usd"] is None
    html_txt = (tmp_path / "p" / "2027-01-03_DAILY_Test.html").read_text(encoding="utf-8")
    assert layout.NO_DATA_LABEL in html_txt
    assert layout.NO_DATA_LABEL in part_out["line_text"]


def test_missing_private_meta_fails_closed(tmp_path: Path):
    with pytest.raises(layout.PrivateMetaError):
        cfo.generate_cfo_report(
            "daily", "2027-01-03", tmp_path / "out",
            private_meta_path=tmp_path / "does-not-exist.json",
            pdf_renderer=_fake_pdf_renderer,
        )


def test_sponsor_query_reaches_postgres_with_two_placeholders(monkeypatch: pytest.MonkeyPatch):
    """lib.db escapes a literal %s, so the SQL must use '?' (a %s query failed on the hub and read as table_unavailable)."""
    from contextlib import contextmanager

    from lib import db, db_pg

    seen: list[tuple[str, tuple]] = []

    class _Conn:
        def execute(self, sql: str, params: tuple = ()):  # same translation as the hub connection
            seen.append((db_pg._translate(sql, has_params=bool(params)), tuple(params)))
            return self

        def fetchall(self) -> list:
            return []

    @contextmanager
    def _fake_conn(**_: object):
        yield _Conn()

    monkeypatch.setenv("ORG_DB_URL", "postgresql://unused")
    monkeypatch.setattr(db, "get_conn", _fake_conn)
    data, missing = cfo._collect_sponsor_deals(date(2027, 1, 1), date(2027, 1, 31))
    assert data == {"paid": [], "ar": []} and missing == []
    for sql, params in seen:
        assert sql.replace("%%", "").count("%s") == len(params)
