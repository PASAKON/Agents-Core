"""Tests for T003 Phase 1 measurement (`lib/cgo_funnel_events.py`, DDL, hooks, exporter)."""
from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from lib import cgo_funnel_events as cfe  # noqa: E402
from tools import care_runner, rebate_leads_export as rle  # noqa: E402
from tools.bl_dm import lunar as bl_lunar  # noqa: E402
from tools.bl_line_oa import engine as bl_line_engine  # noqa: E402

TEST_KEY = b"unit-test-hmac-key-0123456789abcdef"  # synthetic test-only bytes, never a real secret
TEST_LINE_UID = "U" + "a1b2c3d4" * 4
DDL_STAGED = Path("/opt/MoonieXHQ/Agents/Core/docs/plans/cgo_funnel_events_t003.sql")
DDL_REPO = ROOT / "schemas" / "cgo_funnel_events_t003.sql"
PG_BIN = Path("/usr/lib/postgresql/16/bin")


def _ddl_path() -> Path:
    return DDL_REPO if DDL_REPO.is_file() else DDL_STAGED


def _read_jsonl(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def test_hmac_normalization_aliases_and_domain_isolation() -> None:
    # Comment author and DM peer hash identically despite @ and casing.
    h_cmt = cfe.compute_lead_hash("tiktok", "@484hmkqs", "@Alice_Trader", key=TEST_KEY)
    h_dm = cfe.compute_lead_hash("tiktok", "black_liquidity", "alice_trader", key=TEST_KEY)
    assert h_cmt == h_dm
    assert h_cmt.startswith("lh_") and len(h_cmt) == 27

    # Channel alias rule (CTO confirmed): unattributed @mooniex stays mooniex; explicit MPK tag -> mypasakon.
    assert cfe.canonicalize_channel("@mooniex") == "mooniex"
    assert cfe.canonicalize_channel("@587kfqpt") == "mooniex"
    assert cfe.canonicalize_channel("@mooniex", tags_text="สนใจ QPHQ7 ครับ") == "mypasakon"
    assert cfe.canonicalize_channel("@mooniex", tags_text="ทองตรุษจีน") == "mypasakon"
    assert cfe.canonicalize_channel("@mooniex", tags_text="ชีททอง1") == "mypasakon"
    assert cfe.canonicalize_channel("@484hmkqs") == "black_liquidity"
    assert cfe.canonicalize_channel("bl") == "black_liquidity"

    # Web cookie identity hash domain stays distinct from TikTok/LINE chat domain.
    h_web = cfe.compute_lead_hash("web", "black_liquidity", "alice_trader", key=TEST_KEY)
    assert h_web != h_dm

    # Trader hash strips non-digits and requires xm/exness.
    t1 = cfe.compute_trader_hash("XM", "123-456-78", key=TEST_KEY)
    t2 = cfe.compute_trader_hash("xm", "12345678", key=TEST_KEY)
    assert t1 == t2 and t1.startswith("th_") and len(t1) == 27
    assert cfe.compute_sub_ib_hash("Partner-Alpha", key=TEST_KEY).startswith("sh_")

    # Missing or short HMAC key fails closed.
    with pytest.raises(cfe.MissingHmacKeyError):
        cfe.load_hmac_key({})
    with pytest.raises(cfe.MissingHmacKeyError):
        cfe.load_hmac_key({cfe.HMAC_ENV_VAR: "short"})


def test_validate_event_accepts_all_11_and_rejects_pii_and_bad_joins() -> None:
    lh = cfe.compute_lead_hash("line", "mooniex", TEST_LINE_UID, key=TEST_KEY)
    th = cfe.compute_trader_hash("exness", "98765432", key=TEST_KEY)
    samples = [
        ("cta_comment_matched", "tiktok", lh, None, "7721748192206834965", "comment_context_exact", {"attribution_tier": "unique_kw"}),
        ("chat_opened", "tiktok", lh, None, None, "unattributed_generic", {"entry_surface": "direct_dm"}),
        ("linkhub_outbound_clicked", "web", lh, None, None, "webapp_direct", {"block_id": "b1", "position_rank": 1, "is_unique_24h": True}),
        ("value_magnet_delivered", "line", lh, None, None, "shared_magnet_keyword", {"asset_id": "ebook_sheetgold1"}),
        ("broker_bind_step_sent", "line", lh, None, None, "unattributed_generic", {"route": "new_signup_link"}),
        ("account_number_submitted", "line", lh, th, None, "chat_account_submitted", {"submit_surface": "line_chat"}),
        ("broker_verified_0_lot", "partner_api", None, th, None, "campaign_code_only", {"account_type": "Standard"}),
        ("first_lot_traded", "partner_api", None, th, None, "campaign_code_only", {"days_since_bind": 2, "first_lot_bucket": "0.01-0.09"}),
        ("active_30d_heartbeat", "partner_api", None, th, None, "campaign_code_only", {"lots_30d_bucket": "1.0-4.99"}),
        ("dormant_14d_flagged", "partner_api", None, th, None, "campaign_code_only", {"days_silent": 14}),
        ("chat_unfollowed", "line", lh, None, None, "line_webhook_unfollow", {"hours_since_last_bot_msg": 3.5, "outbound_msgs_24h": 2}),
    ]
    assert len(samples) == len(cfe.EVENT_TYPES) == 11
    for et, plat, l_h, t_h, vid, lm, props in samples:
        clean = cfe.validate_event({
            "idempotency_key": f"k:{et}",
            "occurred_at_utc": "2026-12-30T10:00:00Z",
            "event_type": et,
            "channel_id": "black_liquidity",
            "platform": plat,
            "lead_hash": l_h,
            "trader_hash": t_h,
            "video_id": vid,
            "link_method": lm,
            "props_json": props,
        })
        assert clean["event_type"] == et

    # Rejects PII patterns, forbidden keys, missing bridge actor, and time-proximity link_method.
    with pytest.raises(cfe.FunnelValidationError):
        cfe.validate_event({
            "idempotency_key": "k:bad1", "occurred_at_utc": "2026-12-30T10:00:00Z",
            "event_type": "chat_opened", "channel_id": "mooniex", "platform": "line",
            "lead_hash": lh, "link_method": "time_proximity_guess", "props_json": {},
        })
    with pytest.raises(cfe.FunnelValidationError):
        cfe.validate_event({
            "idempotency_key": "k:bad2", "occurred_at_utc": "2026-12-30T10:00:00Z",
            "event_type": "account_number_submitted", "channel_id": "mooniex", "platform": "line",
            "lead_hash": lh, "trader_hash": None, "link_method": "chat_account_submitted", "props_json": {},
        })
    with pytest.raises(cfe.FunnelValidationError):
        cfe.validate_event({
            "idempotency_key": "k:bad3", "occurred_at_utc": "2026-12-30T10:00:00Z",
            "event_type": "chat_opened", "channel_id": "mooniex", "platform": "line",
            "lead_hash": lh, "link_method": "unattributed_generic", "props_json": {"entry_surface": "user@example.com"},
        })
    with pytest.raises(cfe.FunnelValidationError):
        cfe.validate_event({
            "idempotency_key": "k:bad4", "occurred_at_utc": "2026-12-30T10:00:00Z",
            "event_type": "active_30d_heartbeat", "channel_id": "mooniex", "platform": "partner_api",
            "trader_hash": th, "link_method": "campaign_code_only", "props_json": {"commission_usd": 12.5},
        })


def test_deterministic_chat_clip_linking_and_no_web_cross_join() -> None:
    lh = cfe.compute_lead_hash("tiktok", "black_liquidity", "viewer1", key=TEST_KEY)
    prior_cmt = [{
        "event_type": "cta_comment_matched", "platform": "tiktok", "channel_id": "black_liquidity",
        "lead_hash": lh, "video_id": "7721748192206834965", "keyword_cta": "ตรุษจีน88",
        "occurred_at_utc": "2026-12-28T10:00:00Z",
    }]
    # Direct FK wins
    assert cfe.resolve_chat_clip_link(
        platform="tiktok", channel_id="black_liquidity", occurred_at_utc="2026-12-30T10:00:00Z",
        lead_hash=lh, source_comment_video_id="7721010800562851078", prior_events=prior_cmt,
    )["link_method"] == "comment_bridge_exact"
    # Same-handle 7d bridge
    r7 = cfe.resolve_chat_clip_link(
        platform="tiktok", channel_id="black_liquidity", occurred_at_utc="2026-12-30T10:00:00Z",
        lead_hash=lh, prior_events=prior_cmt,
    )
    assert r7["link_method"] == "comment_handle_7d" and r7["video_id"] == "7721748192206834965"
    # Shared magnet keyword without single video_id -> honest NULL
    rmag = cfe.resolve_chat_clip_link(
        platform="line", channel_id="mooniex", occurred_at_utc="2026-12-30T10:00:00Z",
        inbound_text="ทองตรุษจีน",
        unique_clip_keywords=[{"channel": "mypasakon", "keyword": "ทองตรุษจีน", "video_id": None, "enabled": True}],
    )
    assert rmag["link_method"] == "shared_magnet_keyword" and rmag["video_id"] is None
    # Web cookie event within 28d must NOT leak into LINE chat attribution
    web_lh = cfe.compute_lead_hash("web", "black_liquidity", "cookie-1", key=TEST_KEY)
    r_none = cfe.resolve_chat_clip_link(
        platform="line", channel_id="black_liquidity", occurred_at_utc="2026-12-30T10:00:00Z",
        lead_hash=web_lh, prior_events=prior_cmt,
    )
    assert r_none["link_method"] == "unattributed_generic" and r_none["video_id"] is None


def test_line_unfollow_and_account_submission_hooks_fail_closed_and_replay_safe(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    out_jsonl = tmp_path / "events.jsonl"
    sink = cfe.JsonlFunnelSink(out_jsonl)
    env_ok = {cfe.HMAC_ENV_VAR: TEST_KEY.decode("utf-8")}

    ev = {"type": "unfollow", "timestamp": 1767090000000, "source": {"type": "user", "userId": TEST_LINE_UID}}
    # Missing HMAC key fails closed without raising.
    res_no_key = cfe.ingest_line_unfollow_event(ev, channel_id="@mooniex", sink=sink, env={})
    assert res_no_key["emitted"] is False and "hmac_unavailable" in res_no_key["reason"]
    assert _read_jsonl(out_jsonl) == []

    # Non-unfollow ignored.
    assert cfe.ingest_line_unfollow_event({"type": "message"}, channel_id="@mooniex", sink=sink, env=env_ok)["reason"] == "not_unfollow"

    # First unfollow writes 1 row; replay inserts 0 duplicates; raw LINE userId absent.
    r1 = cfe.ingest_line_unfollow_event(ev, channel_id="@mooniex", sink=sink, env=env_ok)
    r2 = cfe.ingest_line_unfollow_event(ev, channel_id="@mooniex", sink=sink, env=env_ok)
    assert r1["emitted"] is True and r1["inserted"] is True
    assert r2["emitted"] is True and r2["inserted"] is False
    raw = out_jsonl.read_text(encoding="utf-8")
    assert TEST_LINE_UID not in raw
    rows = _read_jsonl(out_jsonl)
    assert len(rows) == 1 and rows[0]["event_type"] == "chat_unfollowed" and rows[0]["channel_id"] == "mooniex"

    # Account-submission hooks preserve exact outgoing replies and fail closed without key.
    monkeypatch.delenv(cfe.HMAC_ENV_VAR, raising=False)
    msgs_line = [
        {"direction": "in", "text": "ใช้ XM ครับ"},
        {"direction": "out", "text": "ส่งเลข MT5 มาได้เลยครับ"},
        {"direction": "in", "text": "12345678"},
    ]
    d_no_key = bl_line_engine.plan_bl_line_oa_turn(msgs_line, funnel_sink=sink, peer_id=TEST_LINE_UID)
    d_plain = bl_line_engine.plan_bl_line_oa_turn(msgs_line)
    assert d_no_key == d_plain
    assert len(_read_jsonl(out_jsonl)) == 1

    monkeypatch.setenv(cfe.HMAC_ENV_VAR, TEST_KEY.decode("utf-8"))
    d_with_key = bl_line_engine.plan_bl_line_oa_turn(
        msgs_line, funnel_sink=sink, peer_id=TEST_LINE_UID, occurred_at_utc="2026-12-30T10:15:00Z"
    )
    assert d_with_key == d_plain
    assert "12345678" not in out_jsonl.read_text(encoding="utf-8")
    rows = _read_jsonl(out_jsonl)
    assert len(rows) == 2 and rows[-1]["event_type"] == "account_number_submitted"
    assert rows[-1]["lead_hash"] and rows[-1]["trader_hash"] and rows[-1]["broker"] == "xm"

    # TikTok DM hook preserves exact decision + replay dedup.
    msgs_dm = [
        {"direction": "in", "text": "สนใจรีเบต XM"},
        {"direction": "out", "text": "ส่งเลข MT5 มาได้เลยครับ"},
        {"direction": "in", "text": "87654321"},
    ]
    td_plain = bl_lunar.plan_lunar_turn(msgs_dm, mt5_verifier=lambda _b, _id: False)
    td_hook = bl_lunar.plan_lunar_turn(
        msgs_dm, mt5_verifier=lambda _b, _id: False,
        funnel_sink=sink, peer_id="@Alice_Trader", occurred_at_utc="2026-12-30T10:20:00Z",
    )
    assert td_hook == td_plain
    assert "87654321" not in out_jsonl.read_text(encoding="utf-8")
    assert "Alice_Trader" not in out_jsonl.read_text(encoding="utf-8")

    # Care ชีททอง1 hook resolves channel_id -> mypasakon and preserves exact reply.
    care_hist = {
        "untrusted_inbound": [
            ["ชีททอง1", "[]", "2026-12-30T01:00:00Z"],
            ["เทรด XM อยู่ครับ", "[]", "2026-12-30T01:01:00Z"],
        ],
        "outbound_timed": [
            [json.dumps([{"type": "text", "text": "ส่งไฟล์ E-Book 5 อันดับจุดพลาดเทรดทอง"}], ensure_ascii=False), "sent", "2026-12-30T01:00:05Z"],
            [json.dumps([{"type": "text", "text": "เปิดพอร์ตเสร็จแล้ว ส่งเลข MT5"}], ensure_ascii=False), "sent", "2026-12-30T01:01:05Z"],
        ],
    }
    care_events = [{"type": "text", "text": "55667788"}]
    care_plain = care_runner.invoke_care_llm_turn(
        customer_id=TEST_LINE_UID,
        display_name="Test",
        history_data=care_hist,
        events_data=care_events,
        media_dir=tmp_path,
        media_files=[],
        account_slug="mooniex",
        env={**env_ok, "LUNAR_AGNO_URL": ""},
    )
    care_hook = care_runner.invoke_care_llm_turn(
        customer_id=TEST_LINE_UID,
        display_name="Test",
        history_data=care_hist,
        events_data=care_events,
        media_dir=tmp_path,
        media_files=[],
        account_slug="mooniex",
        env={**env_ok, "LUNAR_AGNO_URL": ""},
        funnel_sink=sink,
    )
    assert care_hook == care_plain
    care_rows = [r for r in _read_jsonl(out_jsonl) if r["channel_id"] == "mypasakon"]
    assert len(care_rows) == 1 and care_rows[0]["event_type"] == "account_number_submitted"
    assert "55667788" not in out_jsonl.read_text(encoding="utf-8")


def test_rebate_leads_export_preserves_actions_context_and_emits_idempotently(tmp_path: Path) -> None:
    db = tmp_path / "ledger.sqlite3"
    con = sqlite3.connect(db)
    con.execute(
        "CREATE TABLE actions (id INTEGER PRIMARY KEY, account TEXT, subject TEXT, kind TEXT, status TEXT, "
        "reason TEXT, author TEXT, context TEXT, text TEXT, text_norm TEXT, created_at TEXT, updated_at TEXT)"
    )
    con.executemany(
        "INSERT INTO actions VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        [
            # Real production shape: bot reply says "ทัก inbox" only, video_id sits in actions.context.
            (1, "black_liquidity", "cmt_1", "reply", "sent", "", "@Bob_FX", "7721748192206834965",
             "ทักมาทาง inbox ได้เลยครับ", "ทักมาทาง inbox ได้เลยครับ", "2026-12-28T20:00:00Z", "2026-12-28T20:00:00Z"),
            # No context video_id -> honest NULL (unattributed_generic).
            (2, "black_liquidity", "cmt_2", "reply", "sent", "", "@Carol_FX", "",
             "ทักมาทาง inbox ได้เลยครับ", "ทักมาทาง inbox ได้เลยครับ", "2026-12-28T20:05:00Z", "2026-12-28T20:05:00Z"),
        ],
    )
    con.execute("CREATE TABLE clip_watermarks (account TEXT, item_id TEXT, last_comment_count INTEGER, updated_at TEXT)")
    con.commit()
    con.close()

    cfg = rle.load_keywords_config(ROOT / "config" / "tiktok-keywords.yaml")
    payload = rle.build_rebate_leads(
        date_str="2026-12-29", cfg=cfg, comments_db=db,
        dm_db=tmp_path / "no_dm.sqlite3", care_db=tmp_path / "no_care.db", line_counts_json=tmp_path / "no_lc.json",
    )
    by_vid = {c["clip_id"]: c for c in payload["by_channel_clip"]}
    assert by_vid["vid:7721748192206834965"]["video_id"] == "7721748192206834965"
    assert by_vid["vid:7721748192206834965"]["attribution_type"] == "comment_context_exact"
    assert by_vid["unattributed_generic"]["video_id"] is None

    out_jsonl = tmp_path / "cta.jsonl"
    assert rle.export_cta_comment_funnel_events(comments_db=db, out_jsonl=out_jsonl, cfg=cfg, env={})["ok"] is False
    env_ok = {cfe.HMAC_ENV_VAR: TEST_KEY.decode("utf-8")}
    r1 = rle.export_cta_comment_funnel_events(comments_db=db, out_jsonl=out_jsonl, cfg=cfg, env=env_ok)
    r2 = rle.export_cta_comment_funnel_events(comments_db=db, out_jsonl=out_jsonl, cfg=cfg, env=env_ok)
    assert r1 == {"ok": True, "emitted": 2, "inserted": 2, "skipped": 0}
    assert r2 == {"ok": True, "emitted": 2, "inserted": 0, "skipped": 0}
    raw = out_jsonl.read_text(encoding="utf-8")
    assert "Bob_FX" not in raw and "Carol_FX" not in raw


def test_ddl_structure_and_disposable_sqlite_constraint_mirror(tmp_path: Path) -> None:
    ddl = _ddl_path()
    if ddl.is_file():
        ddl_text = ddl.read_text(encoding="utf-8")
        assert "CREATE TABLE IF NOT EXISTS public.cgo_funnel_events" in ddl_text
        assert "idempotency_key    TEXT NOT NULL UNIQUE" in ddl_text
        for et in cfe.EVENT_TYPES:
            assert f"'{et}'" in ddl_text
        for idx_name in ("idx_cgo_funnel_event_time", "idx_cgo_funnel_lead_hash", "idx_cgo_funnel_trader_hash", "idx_cgo_funnel_video_id"):
            assert idx_name in ddl_text
        for cname in ("chk_cgo_funnel_has_actor", "chk_cgo_funnel_bridge_both", "chk_cgo_funnel_unfollow_line"):
            assert cname in ddl_text
        assert "REVOKE UPDATE, DELETE, TRUNCATE" in ddl_text
        assert "DROP TABLE IF EXISTS public.cgo_funnel_events;" in ddl_text

    # Disposable SQLite mirror enforces the exact logical constraints & replay idempotency.
    db = tmp_path / "disposable_funnel.sqlite3"
    con = sqlite3.connect(db)
    con.execute(
        f"""
        CREATE TABLE cgo_funnel_events (
            event_id INTEGER PRIMARY KEY AUTOINCREMENT,
            idempotency_key TEXT NOT NULL UNIQUE,
            occurred_at_utc TEXT NOT NULL,
            event_type TEXT NOT NULL CHECK (event_type IN ({','.join(repr(e) for e in cfe.EVENT_TYPES)})),
            channel_id TEXT NOT NULL,
            platform TEXT NOT NULL CHECK (platform IN ('tiktok','line','web','partner_api')),
            lead_hash TEXT,
            trader_hash TEXT,
            broker TEXT CHECK (broker IS NULL OR broker IN ('xm','exness')),
            link_method TEXT NOT NULL,
            props_json TEXT NOT NULL DEFAULT '{{}}',
            CHECK (lead_hash IS NOT NULL OR trader_hash IS NOT NULL),
            CHECK (event_type <> 'account_number_submitted' OR (lead_hash IS NOT NULL AND trader_hash IS NOT NULL)),
            CHECK (event_type <> 'chat_unfollowed' OR (platform = 'line' AND lead_hash IS NOT NULL))
        )
        """
    )
    lh = cfe.compute_lead_hash("line", "mooniex", TEST_LINE_UID, key=TEST_KEY)
    th = cfe.compute_trader_hash("xm", "12345678", key=TEST_KEY)
    sql_ins = (
        "INSERT INTO cgo_funnel_events (idempotency_key, occurred_at_utc, event_type, channel_id, platform, "
        "lead_hash, trader_hash, broker, link_method) VALUES (?,?,?,?,?,?,?,?,?) "
        "ON CONFLICT(idempotency_key) DO NOTHING"
    )
    con.execute(sql_ins, (f"uidsub:{lh}:{th}", "2026-12-30T10:00:00Z", "account_number_submitted", "mypasakon", "line", lh, th, "xm", "chat_account_submitted"))
    con.execute(sql_ins, (f"uidsub:{lh}:{th}", "2026-12-30T10:00:00Z", "account_number_submitted", "mypasakon", "line", lh, th, "xm", "chat_account_submitted"))
    assert con.execute("SELECT COUNT(*) FROM cgo_funnel_events").fetchone()[0] == 1
    with pytest.raises(sqlite3.IntegrityError):
        con.execute(sql_ins, ("bad:bridge", "2026-12-30T10:00:00Z", "account_number_submitted", "mypasakon", "line", lh, None, "xm", "chat_account_submitted"))
    with pytest.raises(sqlite3.IntegrityError):
        con.execute(sql_ins, ("bad:unfol", "2026-12-30T10:00:00Z", "chat_unfollowed", "black_liquidity", "tiktok", lh, None, None, "line_webhook_unfollow"))
    with pytest.raises(sqlite3.IntegrityError):
        con.execute(sql_ins, ("bad:actor", "2026-12-30T10:00:00Z", "chat_opened", "mooniex", "line", None, None, None, "unattributed_generic"))
    con.close()


def test_disposable_postgres16_migration_and_constraints(tmp_path: Path) -> None:
    ddl = _ddl_path()
    if not ddl.is_file():
        pytest.skip("migration SQL not yet placed in schemas/cgo_funnel_events_t003.sql")
    initdb = PG_BIN / "initdb"
    pg_ctl = PG_BIN / "pg_ctl"
    psql = PG_BIN / "psql"
    if not (initdb.is_file() and pg_ctl.is_file() and psql.is_file()):
        pytest.skip("local PostgreSQL 16 binaries not installed")

    data_dir = tmp_path / "pgdata"
    sock_dir = tmp_path / "pgsock"
    sock_dir.mkdir()
    log_file = tmp_path / "pg.log"
    # initdb refuses root; run only in unprivileged namespace (box.sh maps UID or skip cleanly).
    if hasattr(os, "geteuid") and os.geteuid() == 0 and shutil.which("su") is None:
        pytest.skip("initdb cannot run as uid 0 without unprivileged user")
    res_init = subprocess.run(
        [str(initdb), "-D", str(data_dir), "-U", "pgtest", "--auth=trust", "--no-locale", "--encoding=UTF8"],
        capture_output=True, text=True, check=False,
    )
    if res_init.returncode != 0:
        pytest.skip(f"disposable initdb unavailable in this environment: {res_init.stderr[:200]}")

    subprocess.run(
        [str(pg_ctl), "-D", str(data_dir), "-l", str(log_file), "-o", f"-k {sock_dir} -h ''", "start"],
        check=True, capture_output=True, text=True,
    )
    try:
        def run_sql(sql: str) -> subprocess.CompletedProcess[str]:
            return subprocess.run(
                [str(psql), "-h", str(sock_dir), "-U", "pgtest", "-d", "postgres", "-v", "ON_ERROR_STOP=1", "-c", sql],
                capture_output=True, text=True, check=False,
            )

        # Apply DDL twice to confirm idempotency.
        for _ in range(2):
            ap = subprocess.run(
                [str(psql), "-h", str(sock_dir), "-U", "pgtest", "-d", "postgres", "-v", "ON_ERROR_STOP=1", "-f", str(ddl)],
                capture_output=True, text=True, check=False,
            )
            assert ap.returncode == 0, ap.stderr

        lh = cfe.compute_lead_hash("line", "mooniex", TEST_LINE_UID, key=TEST_KEY)
        th = cfe.compute_trader_hash("xm", "12345678", key=TEST_KEY)
        ok_ins = (
            f"INSERT INTO public.cgo_funnel_events "
            f"(idempotency_key, occurred_at_utc, event_type, channel_id, platform, lead_hash, trader_hash, broker, link_method, props_json) "
            f"VALUES ('uidsub:{lh}:{th}', '2026-12-30T10:00:00Z', 'account_number_submitted', 'mypasakon', 'line', '{lh}', '{th}', 'xm', 'chat_account_submitted', '{{\"submit_surface\":\"line_chat\"}}'::jsonb) "
            f"ON CONFLICT (idempotency_key) DO NOTHING;"
        )
        assert run_sql(ok_ins).returncode == 0
        # Replay inserts 0 rows
        dup = run_sql(ok_ins)
        assert dup.returncode == 0 and "INSERT 0 0" in dup.stdout
        # Bridge check rejects missing trader_hash on account_number_submitted
        bad_bridge = run_sql(
            f"INSERT INTO public.cgo_funnel_events (idempotency_key, occurred_at_utc, event_type, channel_id, platform, lead_hash, link_method) "
            f"VALUES ('bad:1', '2026-12-30T10:00:00Z', 'account_number_submitted', 'mypasakon', 'line', '{lh}', 'chat_account_submitted');"
        )
        assert bad_bridge.returncode != 0
        # Unfollow check rejects tiktok platform
        bad_unfol = run_sql(
            f"INSERT INTO public.cgo_funnel_events (idempotency_key, occurred_at_utc, event_type, channel_id, platform, lead_hash, link_method) "
            f"VALUES ('bad:2', '2026-12-30T10:00:00Z', 'chat_unfollowed', 'black_liquidity', 'tiktok', '{lh}', 'line_webhook_unfollow');"
        )
        assert bad_unfol.returncode != 0
        # Verify all 4 indexes exist
        idx = run_sql("SELECT indexname FROM pg_indexes WHERE tablename='cgo_funnel_events' ORDER BY indexname;")
        assert idx.returncode == 0
        for name in ("idx_cgo_funnel_event_time", "idx_cgo_funnel_lead_hash", "idx_cgo_funnel_trader_hash", "idx_cgo_funnel_video_id"):
            assert name in idx.stdout
    finally:
        subprocess.run([str(pg_ctl), "-D", str(data_dir), "stop", "-m", "immediate"], capture_output=True, check=False)
