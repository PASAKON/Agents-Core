"""Offline tests for tools/cos_report_pdf.py using real writer schemas & exact keys.

100% synthetic test fixtures (zero real figures, customer names, handles, or IDs).
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import sqlite3

from lib import report_pdf_layout as layout
from lib.care import follow_events as care_fe
from lib.care import outbox as care_outbox
from lib.care import pipeline as care_pipeline
from tools import cos_report_pdf as cos
from tools.bl_dm.ledger import DMLedger
from tools.desktop_ops.ledger import STATUS_RETRY_OK, STATUS_SENT, Ledger as CommentLedger
from tools.line_group_post import PostQueue

TH = timezone(timedelta(hours=7))

_CARE_FOLLOWUPS_DDL = """
CREATE TABLE IF NOT EXISTS care_followups (
    customer_id TEXT PRIMARY KEY,
    display_name TEXT NOT NULL,
    followup_count INTEGER NOT NULL DEFAULT 0,
    steps_sent INTEGER NOT NULL DEFAULT 0,
    verified_done INTEGER NOT NULL DEFAULT 0,
    is_rebate_hold INTEGER NOT NULL DEFAULT 0,
    last_out_at TEXT NOT NULL,
    last_followup_at TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL
);
"""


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


def _make_dm_db_real(state_dir: Path, filename: str) -> Path:
    with DMLedger(state_dir, ledger_filename=filename) as ledger:
        conv = ledger.upsert_conversation(
            "@synth_user",
            stage="replied",
            now_iso="2027-01-03T03:00:00Z",
        )
        ledger.record_message(
            conversation_id=conv["id"],
            user_handle="@synth_user",
            direction="in",
            mode="defense",
            text="synthetic inbound",
            ts="2027-01-03T03:00:00Z",
            status="received",
        )
        ledger.record_message(
            conversation_id=conv["id"],
            user_handle="@synth_user",
            direction="out",
            mode="defense",
            text="synthetic sent",
            ts="2027-01-03T03:05:00Z",
            status="sent",
        )
        ledger.record_message(
            conversation_id=conv["id"],
            user_handle="@synth_user",
            direction="out",
            mode="offense",
            first_message=True,
            intent="rebate",
            text="synthetic dry run",
            ts="2027-01-03T03:06:00Z",
            status="dry_run",
        )
        ledger._conn.execute(
            "INSERT INTO escalations (conv_key, user_handle, inbound_key, stage, reason, mode, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            ("c1", "@synth_user", "k1", "replied", "synth", "live", "2027-01-03T04:00:00Z"),
        )
        ledger._conn.execute(
            "INSERT INTO escalations (conv_key, user_handle, inbound_key, stage, reason, mode, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            ("c1", "@synth_user", "k2", "replied", "synth", "dry_run", "2027-01-03T04:01:00Z"),
        )
        ledger._conn.commit()
    return state_dir / filename


def _make_comment_db_real(path: Path) -> Path:
    ledger = CommentLedger(path, clock=lambda: datetime(2027, 1, 3, 8, 0, tzinfo=timezone.utc))
    assert ledger.begin("synth_acct", "cmt_1", "reply", text="hello", author="@a", context="100")
    ledger.mark("synth_acct", "cmt_1", "reply", STATUS_SENT, "verified")
    assert ledger.begin("synth_acct", "cmt_2", "reply", text="retry", author="@b", context="100")
    ledger.mark("synth_acct", "cmt_2", "reply", STATUS_RETRY_OK, "recovered_absent_live")
    ledger.record_skip("synth_acct", "cmt_3", "ignored", author="@c", context="100")
    return path


def _make_openchat_db_real(path: Path) -> Path:
    pq = PostQueue(path)
    t1 = pq.enqueue(post_key="a" * 16, group_slug="mooniex_vip", canonical_group="VIP", holder="t1")
    pq.finish(t1, "done", "ok")
    t2 = pq.enqueue(post_key="b" * 16, group_slug="mooniex_tradetech", canonical_group="TT", holder="t2")
    pq.finish(t2, "done", "ok")
    t3 = pq.enqueue(post_key="c" * 16, group_slug="black_liquidity", canonical_group="BL", holder="t3")
    pq.finish(t3, "failed", "err")
    # Pin timestamps to synthetic report date 2027-01-03 BKK.
    conn = sqlite3.connect(path)
    conn.execute("UPDATE post_queue SET created_at='2027-01-03T05:00:00Z', finished_at='2027-01-03T05:02:00Z'")
    conn.commit()
    conn.close()
    return path


def _make_care_db_real(path: Path, *, include_follow_events: bool = True) -> Path:
    conn = sqlite3.connect(path)
    conn.executescript(care_outbox.SQLITE_SCHEMA)
    conn.executescript(care_pipeline.SCHEMA)
    conn.executescript(_CARE_FOLLOWUPS_DDL)
    if include_follow_events:
        conn.executescript(care_fe.FOLLOW_STATE_SCHEMA)
        conn.execute(
            "INSERT INTO care_follow_event_counts (account_slug, event_id, event_date_th, event_type) VALUES (?, ?, ?, ?)",
            ("synth", 1, "2027-01-03", "follow"),
        )
        conn.execute(
            "INSERT INTO care_follow_event_counts (account_slug, event_id, event_date_th, event_type) VALUES (?, ?, ?, ?)",
            ("synth", 2, "2027-01-03", "unfollow"),
        )
    conn.execute(
        "INSERT INTO care_queue (event_id, customer_id, display_name, text, media, received_at) VALUES (?, ?, ?, ?, ?, ?)",
        ("ev1", "u_synth_1", "Synth User", "hi", "[]", "2027-01-03T10:00:00+07:00"),
    )
    conn.execute(
        "INSERT INTO care_outbox (idempotency_key, recipient_id, recipient_display_name, message_kind, payload_json, state, sent_at, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        ("ik1", "u_synth_1", "Synth User", "care_reply", "[]", "sent", "2027-01-03T10:01:00+07:00", "2027-01-03T10:01:00+07:00", "2027-01-03T10:01:00+07:00"),
    )
    conn.execute(
        "INSERT INTO care_followups (customer_id, display_name, followup_count, last_out_at, last_followup_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        ("u_synth_1", "Synth User", 2, "2027-01-02T10:00:00+07:00", "2027-01-02T10:02:00+07:00", "2027-01-02T10:02:00+07:00"),
    )
    conn.execute(
        "INSERT INTO care_escalations (round_id, customer_id, reason, state) VALUES (?, ?, ?, ?)",
        ("2027-01-03T02:00:00+00:00", "u_synth_1", "synth reason", "pending"),
    )
    conn.commit()
    conn.close()
    return path


def _make_partner_http(calls: list[str] | None = None, *, active_unavailable: bool = False):
    def _do_http(method: str, url: str, headers=None, timeout_s=15.0):
        assert method == "GET"
        assert headers and headers.get("Authorization") == "Bearer synth-key"
        if calls is not None:
            calls.append(url)
        broker = "xm" if "broker=xm" in url else "exness"
        active = {"value": None, "note": "not in the API"} if active_unavailable else (1 if broker == "xm" else 2)
        return 200, {
            "broker": broker,
            "account_rows": 3 if broker == "xm" else 5,
            "accounts_basis": "rows the accounts endpoint returned for synthetic window",
            "active_accounts": active,
            "lots": 1.5,
            "commission": 10.0,
        }

    return _do_http


def _make_exness_ledger(path: Path, lines: list[dict]) -> Path:
    path.write_text("\n".join(json.dumps(x) for x in lines) + "\n", encoding="utf-8")
    return path


def test_partner_api_summary_real_keys_and_31d_chunk_limit(tmp_path: Path):
    calls: list[str] = []
    env = {"SOMPONG_INTERNAL_KEY": "synth-key", "LUNAR_PARTNER_API_URL": "http://127.0.0.1:3011"}
    ledger = _make_exness_ledger(tmp_path / "exness-group-check.jsonl", [
        {"at": "2027-01-03T02:30:05+00:00", "moved": [], "said": [
            "2 port(s) of a known channel sit in the default group: move them in one batch",
            "group 000000 is not AUTO: Exness pays nobody in it until the owner confirms it with an OTP on the partner site",
        ]},
    ])
    out, miss = cos._collect_partner_signups(
        datetime(2027, 1, 3).date(), datetime(2027, 1, 3).date(),
        snapshot_allowed=True, partner_env=env, do_http=_make_partner_http(calls), exness_check_ledger=ledger,
    )
    assert out["xm_new"] == 3 and out["exness_new"] == 5
    assert out["xm_active_traded"] == 1 and out["exness_active_traded"] == 2 and out["active_traded"] == 3
    assert out["exness_pending_bind"] == 2 and out["exness_pending_bind_at"] == "2027-01-03 09:30 TH"
    assert miss == [] and len(calls) == 2

    # `{value: null, note: "not in the API"}` -> None, never 0.
    out_na, miss_na = cos._collect_partner_signups(
        datetime(2027, 1, 3).date(), datetime(2027, 1, 3).date(),
        snapshot_allowed=True, partner_env=env,
        do_http=_make_partner_http(active_unavailable=True), exness_check_ledger=ledger,
    )
    assert out_na["xm_active_traded"] is None and out_na["active_traded"] is None
    assert any(m["reason"] == "active_accounts_unavailable" for m in miss_na)

    # Multi-chunk (> 31d) sums account_rows across chunks but suppresses non-distinct active_accounts.
    q_calls: list[str] = []
    out_q, miss_q = cos._collect_partner_signups(
        datetime(2027, 1, 1).date(), datetime(2027, 3, 31).date(),
        snapshot_allowed=True, partner_env=env, do_http=_make_partner_http(q_calls), exness_check_ledger=ledger,
    )
    assert out_q["xm_new"] == 9 and out_q["exness_new"] == 15
    assert out_q["xm_active_traded"] is None and out_q["exness_active_traded"] is None and out_q["active_traded"] is None
    assert any(m["reason"] == "range_exceeds_31d_not_distinct" for m in miss_q)

    # Missing key / HTTP 502 -> None + missing_inputs.
    out_nokey, miss_nokey = cos._collect_partner_signups(
        datetime(2027, 1, 3).date(), datetime(2027, 1, 3).date(),
        snapshot_allowed=True, partner_env={}, exness_check_ledger=ledger,
    )
    assert out_nokey["xm_new"] is None and out_nokey["exness_new"] is None
    assert any(m["reason"] == "no_partner_key" for m in miss_nokey)

    out_502, miss_502 = cos._collect_partner_signups(
        datetime(2027, 1, 3).date(), datetime(2027, 1, 3).date(),
        snapshot_allowed=True, partner_env=env,
        do_http=lambda *_a, **_kw: (502, {"error": "partner_upstream_error"}), exness_check_ledger=ledger,
    )
    assert out_502["xm_new"] is None and any(m["reason"] == "http_502" for m in miss_502)


def test_exness_group_check_real_note_schema_and_backfill(tmp_path: Path):
    # Omitted pending line (with known AUTO warning) -> 0.
    led_zero = _make_exness_ledger(tmp_path / "z.jsonl", [
        {"at": "2027-01-03T02:30:08+00:00", "moved": [], "said": [
            "group 000000 is not AUTO: Exness pays nobody in it until the owner confirms it with an OTP on the partner site",
        ]},
    ])
    val, at_lbl, err = cos._parse_exness_pending_bind(led_zero)
    assert val == 0 and at_lbl == "2027-01-03 09:30 TH" and err is None

    # Unknown error string -> None, never 0.
    led_err = _make_exness_ledger(tmp_path / "e.jsonl", [
        {"at": "2027-01-03T02:30:08+00:00", "moved": [], "said": ["hub unreachable"]},
    ])
    val_e, _, err_e = cos._parse_exness_pending_bind(led_err)
    assert val_e is None and err_e == "last_check_error"

    # Backfill suppresses snapshot completely.
    out_bf, miss_bf = cos._collect_partner_signups(
        datetime(2027, 1, 3).date(), datetime(2027, 1, 3).date(),
        snapshot_allowed=False, partner_env={}, exness_check_ledger=led_zero,
    )
    assert out_bf["exness_pending_bind"] is None
    assert any(m["source"] == "exness_group_bind" and m["reason"] == "snapshot_unavailable_for_backfill" for m in miss_bf)


def test_line_oa_real_schemas_follow_events_missing_and_backfill(tmp_path: Path):
    now = datetime(2027, 1, 4, 9, 5, tzinfo=TH)
    db_ok = _make_care_db_real(tmp_path / "ok.db", include_follow_events=True)
    db_nofe = _make_care_db_real(tmp_path / "nofe.db", include_follow_events=False)

    res_ok, miss_ok = cos._collect_line_oa(
        datetime(2027, 1, 3).date(), datetime(2027, 1, 3).date(),
        snapshot_allowed=True, care_dbs=(("@mooniex", db_ok),), now_utc=now,
    )
    assert miss_ok == []
    assert res_ok["total_in"] == 1 and res_ok["total_out"] == 1
    assert res_ok["total_follows"] == 1 and res_ok["total_unfollows"] == 1
    assert res_ok["followups_running_total"] == 2 and res_ok["open_handoffs"] == 1

    # Missing care_follow_event_counts -> None (never 0).
    res_nf, miss_nf = cos._collect_line_oa(
        datetime(2027, 1, 3).date(), datetime(2027, 1, 3).date(),
        snapshot_allowed=True, care_dbs=(("@mooniex", db_nofe),), now_utc=now,
    )
    assert res_nf["total_follows"] is None and res_nf["total_unfollows"] is None
    assert any(m["source"] == "line_oa_follow_events:@mooniex" for m in miss_nf)

    # Backfill suppresses running total followups and open_handoffs.
    res_bf, miss_bf = cos._collect_line_oa(
        datetime(2027, 1, 3).date(), datetime(2027, 1, 3).date(),
        snapshot_allowed=False, care_dbs=(("@mooniex", db_ok),), now_utc=now,
    )
    assert res_bf["total_in"] == 1 and res_bf["total_out"] == 1
    assert res_bf["followups_running_total"] is None and res_bf["open_handoffs"] is None
    assert any(m["source"] == "line_oa_followups" for m in miss_bf)
    assert any(m["source"] == "line_oa_open_handoffs" for m in miss_bf)


def test_dm_comments_openchat_reviews_and_open_md_real_schemas(tmp_path: Path):
    dm_db = _make_dm_db_real(tmp_path / "dm_state", "bl_dm.sqlite3")
    dm_out, dm_miss = cos._collect_tiktok_dm(
        datetime(2027, 1, 3).date(), datetime(2027, 1, 3).date(), dm_dbs=(("@black_liquidity", dm_db),)
    )
    assert dm_miss == [] and dm_out["total_in"] == 1 and dm_out["total_out"] == 1 and dm_out["total_escalated"] == 1

    cm_db = _make_comment_db_real(tmp_path / "cm.sqlite3")
    cm_out, cm_miss = cos._collect_tiktok_comments(
        datetime(2027, 1, 3).date(), datetime(2027, 1, 3).date(), comment_dbs=(("@black_liquidity", cm_db),)
    )
    # retry_ok means proved NOT sent -> excluded (only 1 sent).
    assert cm_miss == [] and cm_out["total_sent"] == 1

    oc_db = _make_openchat_db_real(tmp_path / "queue.sqlite3")
    oc_out, oc_miss = cos._collect_openchat_posts(
        datetime(2027, 1, 3).date(), datetime(2027, 1, 3).date(), queue_db=oc_db
    )
    assert oc_miss == [] and oc_out == {"posts_sent": 2, "groups_active": 2}

    # Exact keys from lunar_daily_audit_card.ingest_review().
    rev = tmp_path / "lunar_audit_reviews.jsonl"
    rev.write_text(json.dumps({
        "recorded_at": "2027-01-03T02:00:00Z",
        "card_id": "Q-00000000-0000-abcd",
        "item_kind": "message",
        "stars": 4,
        "confidence_score": 0.9,
        "confidence_tier": "high",
        "channels": ["black_liquidity"],
        "slots": ["slot1_turn1"],
        "voice_note": "synthetic note",
        "action": "healthy_baseline",
    }) + "\n", encoding="utf-8")
    open_md = tmp_path / "OPEN.md"
    open_md.write_text(
        "\n".join([
            "| 1 | Legacy open order | CTO | In progress | check |",
            "| 2 | Legacy done order | COS | DONE: verified | check |",
            "| 3 | Legacy parked order | CMO | PARKED by CEO | CEO |",
            "| 4 | 2027-01-03 10:00 TH | New open order | COS | Building | Pending review |",
            "| 5 | 2027-01-03 11:00 TH | New done order | COS | Completed | **CLOSED DONE 100%** |",
            "| 6 | 2027-01-03 12:00 TH | New parked order | CMO | On hold | → PARKED, reopen later |",
            "| 7 | 2027-01-03 13:00 TH | Not done yet | COS | Not done yet | Pending |",
        ]) + "\n",
        encoding="utf-8",
    )
    ql, ql_miss = cos._collect_audit_and_issues(
        datetime(2027, 1, 3).date(), datetime(2027, 1, 3).date(),
        snapshot_allowed=True, reviews_path=rev, open_md_path=open_md,
    )
    assert ql_miss == [] and ql["avg_stars"] == 4.0 and ql["review_count"] == 1
    assert (ql["issues_open"], ql["issues_done"], ql["issues_parked"]) == (3, 2, 2)

    ql_bf, ql_bf_miss = cos._collect_audit_and_issues(
        datetime(2027, 1, 3).date(), datetime(2027, 1, 3).date(),
        snapshot_allowed=False, reviews_path=rev, open_md_path=open_md,
    )
    assert ql_bf["issues_open"] is None and ql_bf["issues_done"] is None and ql_bf["issues_parked"] is None
    assert ql_bf["avg_stars"] == 4.0
    assert any(m["source"] == "open_md" and m["reason"] == "snapshot_unavailable_for_backfill" for m in ql_bf_miss)


def test_cos_report_all_5_cadences_labels_and_line_only_daily_weekly(tmp_path: Path):
    meta_path = _fake_meta(tmp_path)
    dm1 = _make_dm_db_real(tmp_path / "dm1", "bl_dm.sqlite3")
    dm2 = _make_dm_db_real(tmp_path / "dm2", "mpk_dm.sqlite3")
    cm1 = _make_comment_db_real(tmp_path / "bl_cm.sqlite3")
    cm2 = _make_comment_db_real(tmp_path / "mpk_cm.sqlite3")
    oc = _make_openchat_db_real(tmp_path / "queue.sqlite3")
    cr1 = _make_care_db_real(tmp_path / "care1.db")
    cr2 = _make_care_db_real(tmp_path / "care2.db")
    rev = tmp_path / "reviews.jsonl"
    rev.write_text(json.dumps({"recorded_at": "2027-01-03T02:00:00Z", "stars": 5}) + "\n", encoding="utf-8")
    open_md = tmp_path / "OPEN.md"
    open_md.write_text(
        "| 1 | 2027-01-03 10:00 TH | Task A | CTO | open | wait |\n"
        "| 2 | 2027-01-03 11:00 TH | Task B | COS | done | **CLOSED DONE 100%** |\n"
        "| 3 | 2027-01-03 12:00 TH | Task C | CMO | parked | PARKED |\n",
        encoding="utf-8",
    )
    ex_led = _make_exness_ledger(tmp_path / "exness-group-check.jsonl", [
        {"at": "2027-01-03T02:30:05+00:00", "moved": [], "said": [
            "3 port(s) of a known channel sit in the default group: move them in one batch",
        ]},
    ])
    env = {"SOMPONG_INTERNAL_KEY": "synth-key", "LUNAR_PARTNER_API_URL": "http://127.0.0.1:3011"}
    now = datetime(2027, 1, 4, 9, 5, tzinfo=TH)

    def _collector(cad, key, **kw):
        return cos.collect_cos_data(
            cad, key,
            is_backfill=kw.get("is_backfill", False),
            now_utc=now,
            partner_env=env,
            do_http=_make_partner_http(),
            exness_check_ledger=ex_led,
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
        # 2 care + 2 dm + 2 comment (retry_ok excluded!) + 2 openchat = 8
        assert out["totals"]["total_in"] == 4 and out["totals"]["total_out"] == 8
        html_txt = (tmp_path / cad / f"{Path(out['filename']).stem}.html").read_text(encoding="utf-8")
        assert "A4 portrait" in html_txt and "running total" in html_txt and "snapshot" in html_txt
        if cad == "daily":
            assert "[BACKFILL]" in html_txt
            assert layout.NO_DATA_LABEL in html_txt
            # Backfilled daily suppresses snapshots in LINE text too.
            assert "ติดตามสะสมค้าง LINE OA (running total): ไม่มีข้อมูล" in out["line_text"]
            assert "Handoff LINE OA รอคน: ไม่มีข้อมูล" in out["line_text"]
            assert "OPEN.md: ปิดจบ ไม่มีข้อมูล | ค้าง ไม่มีข้อมูล | พักไว้ ไม่มีข้อมูล" in out["line_text"]
        if cad == "weekly":
            assert "OPEN.md: ปิดจบ 1 | ค้าง 1 | พักไว้ 1" in out["line_text"]
            assert "ติดตามสะสมค้าง LINE OA (running total): 4" in out["line_text"]
        if cad in ("quarterly", "annual"):
            assert "XM None" not in html_txt
            assert f"XM {layout.NO_DATA_LABEL}" in html_txt
        if want_line:
            assert isinstance(out["line_text"], str) and "**" not in out["line_text"]
            assert "⚠️ แจ้งเตือนเพิ่มเติม" in out["line_text"]
        else:
            assert out["line_text"] is None


def test_cos_missing_sources_exit_2_and_allow_partial_prints_no_data_never_zero(tmp_path: Path):
    meta_path = _fake_meta(tmp_path)

    def _empty_collector(cad, key, **kw):
        return cos.collect_cos_data(
            cad, key,
            partner_env={},
            exness_check_ledger=tmp_path / "m0.jsonl",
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
