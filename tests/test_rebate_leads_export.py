"""Offline unit tests for #107 tools/rebate_leads_export.py + cgo_daily.py wiring."""
from __future__ import annotations

import json
from pathlib import Path
import sqlite3
import sys
from types import SimpleNamespace
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools import cgo_daily  # noqa: E402
from tools import rebate_leads_export as rle  # noqa: E402

PII_SENTINELS = (
    "secret_handle_99",
    "secret_author_88",
    "Udeadbeef1234567890",
    "Somchai SecretName",
    "MT5_99887766",
    "somchai@example.invalid",
    "0891234567",
    "raw private body xyz",
)


def _init_comments_db(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path)
    con.execute(
        "CREATE TABLE actions (id INTEGER PRIMARY KEY, account TEXT, subject TEXT, kind TEXT, status TEXT, "
        "reason TEXT, author TEXT, context TEXT, text TEXT, text_norm TEXT, created_at TEXT, updated_at TEXT)"
    )
    rows = [
        # Inside h24 (anchor 2026-12-29T06:30:00+07:00 == 2026-12-28T23:30:00Z): exact unique wins over generic
        (1, "black_liquidity", "s1", "reply", "sent", "", "secret_author_88", "", "ขอ คืนสเปรด86 XM raw private body xyz", "ขอ คืนสเปรด86 xm raw private body xyz", "2026-12-28T20:00:00Z", "2026-12-28T20:00:00Z"),
        # Duplicate same author + same clip inside h24 -> deduped to 1
        (2, "black_liquidity", "s1", "reply", "sent", "", "secret_author_88", "", "คืนสเปรด86 อีกรอบ", "คืนสเปรด86 อีกรอบ", "2026-12-28T21:00:00Z", "2026-12-28T21:00:00Z"),
        # Inside h72 only (not h24): fuzzy alias BL86
        (3, "black_liquidity", "s2", "reply", "sent", "", "author_fuzzy", "", "BL86 exness", "bl86 exness", "2026-12-27T10:00:00Z", "2026-12-27T10:00:00Z"),
        # Inside d7 only: generic keyword
        (4, "black_liquidity", "s3", "reply", "sent", "", "author_gen", "", "สนใจ รีเบต", "สนใจ รีเบต", "2026-12-24T10:00:00Z", "2026-12-24T10:00:00Z"),
        # At exact anchor T (exclusive bound [T-W, T)) -> MUST NOT count
        (5, "black_liquidity", "s4", "reply", "sent", "", "author_edge", "", "คืนสเปรด86", "คืนสเปรด86", "2026-12-28T23:30:00Z", "2026-12-28T23:30:00Z"),
        # kind='like' MUST be ignored even with matching keyword
        (6, "black_liquidity", "s5", "like", "sent", "", "author_like", "", "คืนสเปรด86", "คืนสเปรด86", "2026-12-28T20:30:00Z", "2026-12-28T20:30:00Z"),
        # Real production legacy row: kind='reply', bot public reply only invites to Inbox (NO keyword in text/reason/context)
        (7, "black_liquidity", "s6", "reply", "sent", "", "author_inbox_invite", "", "ทักมาทาง Inbox ได้เลยครับ เดี๋ยวทีมดูแลให้", "ทักมาทาง inbox ได้เลยครับ เดี๋ยวทีมดูแลให้", "2026-12-28T19:00:00Z", "2026-12-28T19:00:00Z"),
        # Argumentative debate reply MUST NOT count
        (8, "black_liquidity", "s7", "reply", "sent", "argues:doubt", "author_debate", "", "เข้าใจในมุมมองครับ ทัก inbox ได้", "เข้าใจในมุมมองครับ ทัก inbox ได้", "2026-12-28T19:10:00Z", "2026-12-28T19:10:00Z"),
        # Inside d30 only (not d7): generic keyword
        (9, "black_liquidity", "s8", "reply", "sent", "", "author_d30", "", "สนใจ คืนสเปรด", "สนใจ คืนสเปรด", "2026-12-10T10:00:00Z", "2026-12-10T10:00:00Z"),
    ]
    con.executemany("INSERT INTO actions VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", rows)
    con.execute("CREATE TABLE clip_watermarks (account TEXT, item_id TEXT, last_comment_count INTEGER, updated_at TEXT)")
    con.execute("INSERT INTO clip_watermarks VALUES ('black_liquidity', '7721748192206834965', 10, '2026-12-28T20:00:00Z')")
    con.commit()
    con.close()


def _init_dm_db(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path)
    con.execute(
        "CREATE TABLE conversations (id INTEGER PRIMARY KEY, user_handle TEXT, source_comment_id TEXT, "
        "intent TEXT, broker TEXT, stage TEXT, needs_human INTEGER, last_user_msg_at TEXT, created_at TEXT, updated_at TEXT)"
    )
    con.execute(
        "CREATE TABLE messages (id INTEGER PRIMARY KEY, conversation_id INTEGER, direction TEXT, mode TEXT, "
        "first_message INTEGER, intent TEXT, text TEXT, ts TEXT, status TEXT)"
    )
    con.execute(
        "CREATE TABLE escalations (conv_key TEXT, stage TEXT, reason TEXT, mode TEXT, created_at TEXT)"
    )
    con.executemany(
        "INSERT INTO conversations VALUES (?,?,?,?,?,?,?,?,?,?)",
        [
            (10, "secret_handle_99", "1", "rebate", "xm", "closing_sent", 1, "2026-12-28T22:00:00Z", "2026-12-28T21:00:00Z", "2026-12-28T22:05:00Z"),
            (11, "handle_generic", "2", "rebate", None, "replied", 0, "2026-12-27T12:00:00Z", "2026-12-27T12:00:00Z", "2026-12-27T12:05:00Z"),
        ],
    )
    con.executemany(
        "INSERT INTO messages VALUES (?,?,?,?,?,?,?,?,?)",
        [
            # 3 inbound msgs in same conv 10 inside h24 -> deduped to 1 DM inquiry; exact unique beats generic
            (1, 10, "in", "defense", 1, "rebate", "คืนสเปรด MT5_99887766", "2026-12-28T21:00:00Z", "received"),
            (2, 10, "in", "defense", 0, "rebate", "พิมพ์ คืนสเปรด86 somchai@example.invalid 0891234567", "2026-12-28T21:30:00Z", "received"),
            (3, 10, "in", "defense", 0, "rebate", "ok ครับ", "2026-12-28T22:00:00Z", "received"),
            # dry_run message must be ignored
            (4, 11, "in", "defense", 0, "rebate", "คืนสเปรด86", "2026-12-27T12:00:00Z", "dry_run"),
            # Real generic DM for conv 11 inside h72
            (5, 11, "in", "defense", 1, "rebate", "สนใจ exness คืนสเปรด", "2026-12-27T12:00:00Z", "received"),
        ],
    )
    con.commit()
    con.close()


def _init_care_db(path: Path, *, latest_ts: str = "2026-12-28T19:00:00.123456+00:00") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path)
    con.execute(
        "CREATE TABLE care_queue (event_id TEXT, customer_id TEXT, display_name TEXT, text TEXT, received_at TEXT, round_id TEXT)"
    )
    con.execute("CREATE TABLE care_threads (customer_id TEXT, last_received TEXT)")
    con.execute("CREATE TABLE care_turns (round_id TEXT, customer_id TEXT, action TEXT)")
    con.execute("CREATE TABLE care_escalations (round_id TEXT, customer_id TEXT, reason TEXT, state TEXT)")
    con.executemany(
        "INSERT INTO care_queue VALUES (?,?,?,?,?,?)",
        [
            # 2 messages from same customer in h24 -> deduped to 1 LINE inquiry
            ("e1", "Udeadbeef1234567890", "Somchai SecretName", "มาจากคลิป BL86 ครับ", latest_ts, "r1"),
            ("e2", "Udeadbeef1234567890", "Somchai SecretName", "ใช้ XM raw private body xyz", latest_ts, "r2"),
        ],
    )
    con.execute("INSERT INTO care_threads VALUES (?,?)", ("Udeadbeef1234567890", latest_ts))
    con.executemany(
        "INSERT INTO care_escalations VALUES (?,?,?,?)",
        [
            ("r1", "Udeadbeef1234567890", "check", "pending"),
            ("r2", "Uresolved0000", "done", "resolved"),
        ],
    )
    con.commit()
    con.close()


def _cfg_with_unique() -> dict[str, Any]:
    cfg = rle.load_keywords_config(ROOT / "config" / "tiktok-keywords.yaml")
    cfg["unique_clip_keywords"] = [
        {
            "channel": "black_liquidity",
            "clip_id": "EP86",
            "video_id": "7721748192206834965",
            "arm": "S1_utility_howto",
            "keyword": "คืนสเปรด86",
            "intent": "rebate",
            "fuzzy_aliases": ["BL86", "คืนเสปรด86"],
        }
    ]
    return cfg


def test_windows_dedup_precedence_and_zero_pii(tmp_path: Path) -> None:
    c_db = tmp_path / "ledger.sqlite3"
    d_db = tmp_path / "bl_dm.sqlite3"
    l_db = tmp_path / "care_runtime.db"
    lc_json = tmp_path / "line-counts.json"
    _init_comments_db(c_db)
    _init_dm_db(d_db)
    _init_care_db(l_db)
    lc_json.write_text(
        json.dumps({
            "generated": "2026-12-29T06:25:00+07:00",
            "days_covered": 7,
            "accounts": {"mooniex": {"customers": {"wrote_in": 1, "sent_to": 1}, "open_handoffs": [{"opened": "x", "age_hours": 1.0}]}},
        }),
        encoding="utf-8",
    )

    payload, out_path = rle.export_rebate_leads(
        date_str="2026-12-29",
        out_path=tmp_path / "out" / "rebate_leads.json",
        cfg=_cfg_with_unique(),
        comments_db=c_db,
        dm_db=d_db,
        care_db=l_db,
        line_counts_json=lc_json,
    )
    assert out_path.is_file()
    raw_json = out_path.read_text(encoding="utf-8")

    # 1. Schema v1.1 anchor & 06:30 TH rolling windows (incl. d30)
    assert payload["schema_version"] == "1.1"
    assert payload["generated_at_th"] == "2026-12-29T06:30:00+07:00"
    assert payload["generated_at_utc"] == "2026-12-28T23:30:00Z"
    assert payload["windows_th"]["h24_start"] == "2026-12-28T06:30:00+07:00"
    assert payload["windows_th"]["h72_start"] == "2026-12-26T06:30:00+07:00"
    assert payload["windows_th"]["d7_start"] == "2026-12-22T06:30:00+07:00"
    assert payload["windows_th"]["d30_start"] == "2026-11-29T06:30:00+07:00"

    # 2. All three wired sources ok; unwired honestly flagged; signup_verified is null (never 0)
    assert payload["sources"]["tiktok_comments"]["status"] == "ok"
    assert payload["sources"]["tiktok_dm"]["status"] == "ok"
    assert payload["sources"]["line_mooniex"]["status"] == "ok"
    assert payload["sources"]["line_mooniex"]["counts_sanity"]["open_handoffs_count"] == 1
    assert payload["sources"]["mypasakon_dm"]["status"] == "not_wired"
    assert payload["sources"]["partner_verify"]["status"] == "manual_or_not_wired"
    assert payload["totals"]["h24"]["signup_verified"] is None
    assert payload["totals"]["d30"]["signup_verified"] is None

    # 3. Dedup & window counts (includes legacy inbox-invite row 7; excludes kind='like' row 6 & debate row 8; includes d30 row 9)
    assert payload["totals"]["h24"]["comment_matches"] == 2
    assert payload["totals"]["h72"]["comment_matches"] == 3
    assert payload["totals"]["d7"]["comment_matches"] == 4
    assert payload["totals"]["d30"]["comment_matches"] == 5
    assert payload["totals"]["h24"]["dm_inquiries"] == 1
    assert payload["totals"]["h72"]["dm_inquiries"] == 2
    assert payload["totals"]["h24"]["line_inquiries"] == 1
    assert payload["totals"]["h24"]["human_handoffs_open"] == 2  # 1 TikTok DM + 1 LINE pending
    assert payload["totals"]["h24"]["broker_split"] == {"xm": 3, "exness": 0, "unknown": 1}
    assert payload["totals"]["h72"]["broker_split"]["exness"] == 2

    # 4. Unique clip precedence (exact > fuzzy > generic) + direct video_id join key + numeric unattributed_generic_share_pct
    ep86 = next(c for c in payload["by_channel_clip"] if c["clip_id"] == "EP86")
    assert ep86["video_id"] == "7721748192206834965"
    assert ep86["attribution_type"] == "exact_unique_clip_keyword"
    assert ep86["h24"]["comment_matches"] == 1
    assert ep86["h24"]["dm_inquiries"] == 1
    assert ep86["h24"]["line_inquiries"] == 1
    assert ep86["h24"]["signup_verified"] is None
    gen = next(c for c in payload["by_channel_clip"] if c["clip_id"] == "unattributed_generic")
    assert gen["video_id"] is None
    assert gen["h24"]["comment_matches"] == 1  # legacy inbox-invite row 7
    assert gen["d7"]["comment_matches"] == 2
    assert gen["d30"]["comment_matches"] == 3
    assert gen["d7"]["dm_inquiries"] == 1
    assert payload["unattributed_generic_share_pct"]["h24"] == 25.0   # 1 / 4
    assert payload["unattributed_generic_share_pct"]["d7"] == 42.9    # 3 / 7
    assert payload["unattributed_generic_share_pct"]["d30"] == 50.0   # 4 / 8

    # 5. STRICT ZERO-PII assertion
    for sentinel in PII_SENTINELS:
        assert sentinel not in raw_json, f"PII leaked: {sentinel}"


def test_fail_loud_missing_locked_and_stale_sources(tmp_path: Path) -> None:
    stale_care = tmp_path / "stale_care.db"
    _init_care_db(stale_care, latest_ts="2026-12-25T08:55:01+00:00")
    bad_dm = tmp_path / "bad_dm.sqlite3"
    bad_dm.write_text("not a sqlite database", encoding="utf-8")

    payload = rle.build_rebate_leads(
        date_str="2026-12-29",
        cfg=_cfg_with_unique(),
        comments_db=tmp_path / "does_not_exist.sqlite3",
        dm_db=bad_dm,
        care_db=stale_care,
        line_counts_json=tmp_path / "missing_line_counts.json",
    )
    assert payload["sources"]["tiktok_comments"]["status"] == "error"
    assert payload["sources"]["tiktok_dm"]["status"] == "error"
    assert payload["sources"]["line_mooniex"]["status"] == "stale"
    # Fail-loud v1.1: metrics from error/stale/unwired sources MUST be null (never 0)
    assert payload["totals"]["h24"]["comment_matches"] is None
    assert payload["totals"]["h24"]["dm_inquiries"] is None
    assert payload["totals"]["h24"]["line_inquiries"] is None
    assert payload["totals"]["h24"]["signup_submitted"] is None
    assert payload["totals"]["h24"]["signup_verified"] is None
    assert payload["totals"]["h24"]["human_handoffs_open"] is None
    assert payload["totals"]["h24"]["broker_split"] == {"xm": None, "exness": None, "unknown": None}
    assert payload["unattributed_generic_share_pct"] == {"h24": None, "h72": None, "d7": None, "d30": None}
    assert any(f.startswith("missing_sources_list:") and "tiktok_comments" in f and "tiktok_dm" in f for f in payload["data_quality_flags"])
    assert any(f == "stale_source_gt_24h:line_mooniex" for f in payload["data_quality_flags"])


def test_word_boundary_prevents_xm_false_positive() -> None:
    cfg = rle.load_keywords_config(ROOT / "config" / "tiktok-keywords.yaml")
    assert rle.match_keyword("this is maximum example", cfg) is None
    hit = rle.match_keyword("สนใจ XM ครับ", cfg)
    assert hit is not None and hit["clip_id"] == "unattributed_generic"


def test_open_sqlite_ro_falls_back_to_immutable(monkeypatch, tmp_path: Path) -> None:
    db = tmp_path / "ro_fallback.sqlite3"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE t (x INTEGER)")
    con.execute("INSERT INTO t VALUES (42)")
    con.commit()
    con.close()

    real_connect = sqlite3.connect
    seen_uris: list[str] = []

    def fake_connect(database, *a, **kw):
        seen_uris.append(str(database))
        if "immutable=1" not in str(database):
            raise sqlite3.OperationalError("unable to open database file")
        return real_connect(database, *a, **kw)

    monkeypatch.setattr(rle.sqlite3, "connect", fake_connect)
    opened, err = rle._open_sqlite_ro(db)
    assert err is None and opened is not None
    try:
        assert opened.execute("SELECT x FROM t").fetchone()[0] == 42
    finally:
        opened.close()
    assert len(seen_uris) == 2 and "immutable=1" in seen_uris[1]


def test_cgo_daily_wiring_exports_rebate_leads(tmp_path: Path) -> None:
    cfg = cgo_daily.load_config(ROOT / "config" / "cgo-daily.yaml")
    cfg["rebate_leads"] = {
        "enabled": True,
        "keywords_config": str(ROOT / "config" / "tiktok-keywords.yaml"),
        "output_filename": "rebate_leads.json",
    }

    def fake_run(cmd: list[str], *, timeout: float) -> Any:
        return SimpleNamespace(returncode=0, stdout=json.dumps({"summary": {}}), stderr="")

    digest = cgo_daily.run_pull_pipeline(
        date_str="2026-12-29",
        cfg=cfg,
        root=tmp_path,
        run_cmd=fake_run,
        alert_sender=lambda _s, _b: True,
    )
    rl_file = tmp_path / "state" / "cgo" / "daily" / "2026-12-29" / "rebate_leads.json"
    assert rl_file.is_file()
    assert "rebate_leads" in digest["step_statuses"]
    assert digest["rebate_leads"]["available"] is True
    assert "rebate_leads" not in digest["out_of_scope"]
