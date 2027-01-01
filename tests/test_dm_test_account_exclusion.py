"""Tests for runtime test-account exclusion across BL/MPK chat, keyword, and funnel counters.

100% synthetic handles, conversation IDs, and messages (never stores any real handle).
"""
from __future__ import annotations

from datetime import date, datetime, timezone
import json
import os
from pathlib import Path
import sqlite3
import sys

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from lib import dm_test_account as dta  # noqa: E402
from tools import cos_report_pdf  # noqa: E402
from tools import crm_backfill  # noqa: E402
from tools import rebate_leads_export as rle  # noqa: E402
from tools.bl_dm.ledger import DMLedger  # noqa: E402

_SYNTH_VIEWER = "SynthViewer_Test99"
_SYNTH_VIEWER_NORM = _SYNTH_VIEWER.casefold()
_SYNTH_OTHER = "synth_real_customer_01"
_BEFORE_UTC = "2027-01-01T10:25:59Z"  # 17:25:59 TH
_AT_CUTOFF_UTC = "2027-01-01T10:26:00Z"  # 17:26:00 TH
_AFTER_UTC = "2027-01-01T11:00:00Z"  # 18:00:00 TH


def _write_viewer_json(path: Path, handle: str, *, mode: int = 0o600) -> Path:
    path.write_text(json.dumps({"viewer_handle": handle}), encoding="utf-8")
    os.chmod(path, mode)
    return path


def _make_comment_db(path: Path, rows: list[tuple]) -> Path:
    con = sqlite3.connect(path)
    con.execute(
        """
        CREATE TABLE actions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            account TEXT, subject TEXT, kind TEXT, status TEXT, reason TEXT,
            author TEXT, context TEXT, comment_text TEXT, text TEXT, text_norm TEXT,
            created_at TEXT, updated_at TEXT
        )
        """
    )
    con.executemany(
        """
        INSERT INTO actions
          (account, subject, kind, status, reason, author, context, comment_text, text, text_norm, created_at, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        rows,
    )
    con.commit()
    con.close()
    return path


def _make_dm_db(path: Path, *, convs: list[tuple], msgs: list[tuple], escs: list[tuple] = ()) -> Path:
    con = sqlite3.connect(path)
    con.execute(
        """
        CREATE TABLE conversations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_handle TEXT, intent TEXT, broker TEXT, stage TEXT,
            needs_human INTEGER DEFAULT 0, last_user_msg_at TEXT,
            created_at TEXT, updated_at TEXT
        )
        """
    )
    con.execute(
        """
        CREATE TABLE messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            conversation_id INTEGER, user_handle TEXT, direction TEXT,
            intent TEXT, text TEXT, ts TEXT, status TEXT
        )
        """
    )
    con.execute(
        """
        CREATE TABLE escalations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_handle TEXT, mode TEXT, created_at TEXT
        )
        """
    )
    con.executemany(
        "INSERT INTO conversations (id, user_handle, intent, broker, stage, needs_human, last_user_msg_at, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        convs,
    )
    con.executemany(
        "INSERT INTO messages (conversation_id, user_handle, direction, intent, text, ts, status) VALUES (?, ?, ?, ?, ?, ?, ?)",
        msgs,
    )
    if escs:
        con.executemany(
            "INSERT INTO escalations (user_handle, mode, created_at) VALUES (?, ?, ?)",
            escs,
        )
    con.commit()
    con.close()
    return path


def _make_care_db(path: Path) -> Path:
    con = sqlite3.connect(path)
    con.execute(
        "CREATE TABLE care_queue (customer_id TEXT, text TEXT, received_at TEXT, round_id TEXT)"
    )
    con.execute("CREATE TABLE care_threads (last_received TEXT)")
    con.execute("CREATE TABLE care_escalations (customer_id TEXT, state TEXT)")
    con.execute("INSERT INTO care_threads VALUES (?)", (_AFTER_UTC,))
    con.commit()
    con.close()
    return path


def _synth_kw_cfg() -> dict:
    return {
        "settings": {"anchor_hour_th": 6, "anchor_minute_th": 30, "stale_after_hours": 48},
        "broker_keywords": {"xm": ["xm"], "exness": ["exness"]},
        "unique_clip_keywords": [
            {
                "channel": "black_liquidity",
                "clip_id": "ep_test_1",
                "video_id": "7400000000000000001",
                "arm": "a",
                "keyword": "ตรุษจีน88",
            },
            {
                "channel": "mypasakon",
                "clip_id": "mpk_test_1",
                "video_id": "7400000000000000002",
                "arm": "b",
                "keyword": "ทองตรุษจีน",
            },
        ],
        "generic_intent_keywords": [],
    }


def test_load_excluded_test_viewer_modes_errors_and_cutoff(tmp_path: Path, capsys) -> None:
    missing = tmp_path / "missing.json"
    h, w = dta.load_excluded_test_viewer(missing, warn=True)
    assert h is None and w == dta.WARN_VIEWER_MISSING
    assert "WARN:dm_test_viewer_missing" in capsys.readouterr().err

    bad_mode = _write_viewer_json(tmp_path / "loose.json", _SYNTH_VIEWER, mode=0o644)
    h, w = dta.load_excluded_test_viewer(bad_mode, warn=True)
    assert h is None and w == dta.WARN_VIEWER_INVALID
    err_loose = capsys.readouterr().err
    assert "WARN:dm_test_viewer_invalid" in err_loose and _SYNTH_VIEWER not in err_loose

    bad_json = tmp_path / "broken.json"
    bad_json.write_text("{not-json", encoding="utf-8")
    os.chmod(bad_json, 0o600)
    h, w = dta.load_excluded_test_viewer(bad_json, warn=False)
    assert h is None and w == dta.WARN_VIEWER_INVALID

    target = _write_viewer_json(tmp_path / "real.json", f"@{_SYNTH_VIEWER}")
    link = tmp_path / "sym.json"
    link.symlink_to(target)
    h, w = dta.load_excluded_test_viewer(link, warn=False)
    assert h is None and w == dta.WARN_VIEWER_UNREADABLE

    h, w = dta.load_excluded_test_viewer(target, warn=False)
    assert h == _SYNTH_VIEWER_NORM and w is None
    assert dta.is_excluded_test_account(_SYNTH_VIEWER.upper(), _BEFORE_UTC, excluded_handle=h) is False
    assert dta.is_excluded_test_account(f"@{_SYNTH_VIEWER.lower()}", _AT_CUTOFF_UTC, excluded_handle=h) is True
    assert dta.is_excluded_test_account(_SYNTH_VIEWER, "not-a-timestamp", excluded_handle=h) is False
    assert dta.is_excluded_test_account(_SYNTH_OTHER, _AFTER_UTC, excluded_handle=h) is False

    # Runtime re-read: updating the file immediately changes the returned handle.
    _write_viewer_json(target, "OtherSynthViewer_02")
    h2, w2 = dta.load_excluded_test_viewer(target, warn=False)
    assert h2 == "othersynthviewer_02" and w2 is None


def test_rebate_leads_and_cta_funnel_exclude_bl_and_mpk_post_cutoff(tmp_path: Path, capsys) -> None:
    viewer_file = _write_viewer_json(tmp_path / "viewer.json", _SYNTH_VIEWER)
    cfg = _synth_kw_cfg()

    bl_c = _make_comment_db(
        tmp_path / "bl_c.sqlite3",
        [
            ("black_liquidity", "s1", "reply", "sent", "", f"@{_SYNTH_VIEWER}", "7400000000000000001", "ตรุษจีน88", "ok", "ok", _BEFORE_UTC, _BEFORE_UTC),
            ("black_liquidity", "s2", "reply", "sent", "", _SYNTH_VIEWER.lower(), "7400000000000000001", "ตรุษจีน88", "ok", "ok", _AT_CUTOFF_UTC, _AT_CUTOFF_UTC),
            ("black_liquidity", "s3", "reply", "sent", "", _SYNTH_OTHER, "7400000000000000001", "ตรุษจีน88", "ok", "ok", _AFTER_UTC, _AFTER_UTC),
        ],
    )
    mpk_c = _make_comment_db(
        tmp_path / "mpk_c.sqlite3",
        [
            ("mypasakon", "m1", "reply", "sent", "", _SYNTH_VIEWER, "7400000000000000002", "ทองตรุษจีน", "ok", "ok", _AFTER_UTC, _AFTER_UTC),
            ("mypasakon", "m2", "reply", "sent", "", _SYNTH_OTHER, "7400000000000000002", "ทองตรุษจีน", "ok", "ok", _AFTER_UTC, _AFTER_UTC),
        ],
    )
    bl_d = _make_dm_db(
        tmp_path / "bl_d.sqlite3",
        convs=[
            (1, _SYNTH_VIEWER, "rebate", "xm", "needs_human", 1, _AFTER_UTC, _AFTER_UTC, _AFTER_UTC),
            (2, _SYNTH_OTHER, "rebate", "exness", "replied", 1, _AFTER_UTC, _AFTER_UTC, _AFTER_UTC),
        ],
        msgs=[
            (1, _SYNTH_VIEWER, "in", "rebate", "ตรุษจีน88", _AFTER_UTC, "live"),
            (2, _SYNTH_OTHER, "in", "rebate", "ตรุษจีน88 exness", _AFTER_UTC, "live"),
        ],
    )
    mpk_d = _make_dm_db(
        tmp_path / "mpk_d.sqlite3",
        convs=[
            (1, f"@{_SYNTH_VIEWER}", "rebate", "xm", "replied", 0, _AFTER_UTC, _BEFORE_UTC, _AFTER_UTC),
            (2, _SYNTH_OTHER, "rebate", "xm", "replied", 0, _AFTER_UTC, _AFTER_UTC, _AFTER_UTC),
        ],
        msgs=[
            (1, f"@{_SYNTH_VIEWER}", "in", "rebate", "ทองตรุษจีน", _BEFORE_UTC, "live"),
            (1, f"@{_SYNTH_VIEWER}", "in", "rebate", "ทองตรุษจีน repeat", _AFTER_UTC, "live"),
            (2, _SYNTH_OTHER, "in", "rebate", "ทองตรุษจีน", _AFTER_UTC, "live"),
        ],
    )
    care_db = _make_care_db(tmp_path / "care.db")

    out = rle.build_rebate_leads(
        date_str="2027-01-02",
        cfg=cfg,
        comments_db=bl_c,
        dm_db=bl_d,
        mpk_comments_db=mpk_c,
        mpk_dm_db=mpk_d,
        care_db=care_db,
        line_counts_json=tmp_path / "none.json",
        channel="all",
        viewer_config=viewer_file,
    )
    # Comments: BL keeps s1 (before) + s3 (other) = 2; MPK keeps m2 (other) = 1 => total 3.
    # Note BL dedups by (w, account, author, clip_id), so s1 (viewer) + s3 (other) = 2.
    assert out["totals"]["d7"]["comment_matches"] == 3
    # DMs: BL skips conv 1 (after cutoff), keeps conv 2 = 1; MPK keeps conv 1 pre-cutoff msg + conv 2 = 2 => total 3.
    assert out["totals"]["d7"]["dm_inquiries"] == 3
    # Open handoffs: BL conv 1 (viewer, after cutoff) excluded, conv 2 kept = 1.
    assert out["totals"]["d7"]["human_handoffs_open"] == 1
    assert _SYNTH_VIEWER_NORM not in json.dumps(out).casefold()
    assert capsys.readouterr().err == ""

    # Missing viewer file counts everything as today and emits one warning code (no handle leak).
    out_missing = rle.build_rebate_leads(
        date_str="2027-01-02",
        cfg=cfg,
        comments_db=bl_c,
        dm_db=bl_d,
        mpk_comments_db=mpk_c,
        mpk_dm_db=mpk_d,
        care_db=care_db,
        line_counts_json=tmp_path / "none.json",
        channel="all",
        viewer_config=tmp_path / "absent.json",
    )
    assert out_missing["totals"]["d7"]["comment_matches"] == 5
    assert out_missing["totals"]["d7"]["dm_inquiries"] == 4
    assert out_missing["totals"]["d7"]["human_handoffs_open"] == 2
    assert "warn:dm_test_viewer_missing" in out_missing["data_quality_flags"]
    assert "WARN:dm_test_viewer_missing" in capsys.readouterr().err

    # T003 funnel event export skips post-cutoff test comment row s2.
    funnel_jsonl = tmp_path / "funnel.jsonl"
    f_res = rle.export_cta_comment_funnel_events(
        comments_db=bl_c,
        out_jsonl=funnel_jsonl,
        cfg=cfg,
        env={"CGO_FUNNEL_HMAC_KEY": "synth-test-hmac-key-0123456789abcdef"},
        viewer_config=viewer_file,
    )
    assert f_res["ok"] is True and f_res["emitted"] == 2
    assert _SYNTH_VIEWER_NORM not in funnel_jsonl.read_text(encoding="utf-8").casefold()


def test_cos_report_pdf_excludes_test_viewer_post_cutoff(tmp_path: Path, capsys) -> None:
    viewer_file = _write_viewer_json(tmp_path / "viewer.json", _SYNTH_VIEWER)
    bl_d = _make_dm_db(
        tmp_path / "bl_d.sqlite3",
        convs=[(1, _SYNTH_VIEWER, "rebate", "xm", "replied", 0, _AFTER_UTC, _BEFORE_UTC, _AFTER_UTC)],
        msgs=[
            (1, _SYNTH_VIEWER, "in", "rebate", "pre", _BEFORE_UTC, "live"),
            (1, _SYNTH_VIEWER, "in", "rebate", "post", _AFTER_UTC, "live"),
            (1, _SYNTH_VIEWER, "out", "rebate", "reply", _AFTER_UTC, "sent"),
            (1, _SYNTH_OTHER, "in", "rebate", "real", _AFTER_UTC, "live"),
        ],
        escs=[
            (_SYNTH_VIEWER, "live", _AFTER_UTC),
            (_SYNTH_OTHER, "live", _AFTER_UTC),
        ],
    )
    bl_c = _make_comment_db(
        tmp_path / "bl_c.sqlite3",
        [
            ("black_liquidity", "s1", "reply", "sent", "", _SYNTH_VIEWER, "vid", "kw", "r", "r", _BEFORE_UTC, _BEFORE_UTC),
            ("black_liquidity", "s2", "reply", "sent", "", _SYNTH_VIEWER, "vid", "kw", "r", "r", _AFTER_UTC, _AFTER_UTC),
            ("black_liquidity", "s3", "reply", "sent", "", _SYNTH_OTHER, "vid", "kw", "r", "r", _AFTER_UTC, _AFTER_UTC),
        ],
    )
    start_d = date(2027, 1, 1)
    end_d = date(2027, 1, 2)
    dm_res, _ = cos_report_pdf._collect_tiktok_dm(
        start_d, end_d, dm_dbs=(("@black_liquidity", bl_d),), viewer_config=viewer_file
    )
    cm_res, _ = cos_report_pdf._collect_tiktok_comments(
        start_d, end_d, comment_dbs=(("@black_liquidity", bl_c),), viewer_config=viewer_file
    )
    assert dm_res["channels"]["@black_liquidity"] == {"in": 2, "out": 0, "escalated": 1}
    assert cm_res["channels"]["@black_liquidity"] == 2
    assert capsys.readouterr().err == ""

    # Missing viewer file -> counts all rows as today and prints one warning code.
    dm_all, _ = cos_report_pdf._collect_tiktok_dm(
        start_d, end_d, dm_dbs=(("@black_liquidity", bl_d),), viewer_config=tmp_path / "absent.json"
    )
    assert dm_all["channels"]["@black_liquidity"] == {"in": 3, "out": 1, "escalated": 2}
    assert "WARN:dm_test_viewer_missing" in capsys.readouterr().err


def test_dm_ledger_build_report_and_crm_backfill_exclude_post_cutoff(tmp_path: Path) -> None:
    viewer_file = _write_viewer_json(tmp_path / "viewer.json", _SYNTH_VIEWER)
    with DMLedger(tmp_path / "state") as ledger:
        c1 = ledger.upsert_conversation(_SYNTH_VIEWER, stage="replied", now_iso=_AFTER_UTC)
        ledger.mark_needs_human(_SYNTH_VIEWER, "test", now_iso=_AFTER_UTC)
        ledger.record_message(
            conversation_id=c1["id"],
            user_handle=_SYNTH_VIEWER,
            direction="out",
            mode="offense",
            text="hi",
            first_message=True,
            status="sent",
            ts=_AFTER_UTC,
        )
        c2 = ledger.upsert_conversation(_SYNTH_OTHER, stage="replied", now_iso=_AFTER_UTC)
        ledger.record_message(
            conversation_id=c2["id"],
            user_handle=_SYNTH_OTHER,
            direction="out",
            mode="offense",
            text="hi2",
            first_message=True,
            status="sent",
            ts=_AFTER_UTC,
        )

        rep = ledger.build_report(viewer_config=viewer_file)
        assert rep["summary"]["total_conversations"] == 1
        assert rep["summary"]["total_first_messages"] == 1
        assert rep["summary"]["needs_human_count"] == 0
        assert _SYNTH_VIEWER_NORM not in json.dumps(rep).casefold()
        # Pacing counter MUST still include real sends to respect TikTok rate limits.
        assert ledger.count_outbound_since("2027-01-01T10:00:00Z") == 2

        class _FakeStore:
            skills_root = tmp_path

            def __init__(self) -> None:
                self.handles: list[str] = []

            def upsert_turn(self, payload):
                self.handles.append(str(payload.get("platform_user_id") or ""))
                return {"ok": True}

        fake = _FakeStore()
        res = crm_backfill.backfill_tiktok_dm_sqlite(fake, ledger.db_path, viewer_config=viewer_file)
        assert res["upserted"] == 1
        assert _SYNTH_VIEWER_NORM not in " ".join(fake.handles).casefold()
