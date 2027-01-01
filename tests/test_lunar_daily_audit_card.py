"""Offline unit tests for #162 LuNar daily random chat audit card, node_token_api strip, and snapshot column sync."""
from __future__ import annotations

import configparser
from datetime import datetime, timedelta, timezone
import importlib.util
import json
import sqlite3
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools import lunar_daily_audit_card as audit, node_token_api, org_pipes  # noqa: E402


def _make_bl_dm_db(path: Path, now: datetime) -> Path:
    t1 = (now - timedelta(hours=1)).isoformat().replace("+00:00", "Z")
    t_old = (now - timedelta(hours=8)).isoformat().replace("+00:00", "Z")
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE conversations (
            id INTEGER PRIMARY KEY, user_handle TEXT, stage TEXT,
            needs_human INTEGER, needs_human_reason TEXT, updated_at TEXT
        );
        CREATE TABLE messages (
            id INTEGER PRIMARY KEY, conversation_id INTEGER, direction TEXT,
            text TEXT, ts TEXT, first_message INTEGER
        );
        CREATE TABLE escalations (id INTEGER PRIMARY KEY, user_handle TEXT);
        """
    )
    conn.executemany(
        "INSERT INTO conversations VALUES (?, ?, ?, ?, ?, ?)",
        [
            (1, "u1", "new", 0, None, t1),
            (2, "u2", "mid", 0, None, t1),
            (3, "u3", "closing", 0, None, t1),
            (4, "u4", "mid", 1, "low_conf", t_old),
        ],
    )
    conn.executemany(
        "INSERT INTO messages VALUES (?, ?, ?, ?, ?, ?)",
        [
            (1, 1, "in", "สนใจครับ โทร 081-234-5678", t1, 1),
            (2, 1, "out", "สวัสดีครับ ยินดีดูแลครับ", t1, 0),
            (3, 2, "in", "ย้ายพาร์ทเนอร์ยังไง", t1, 0),
            (4, 2, "out", "ทักแอดมินได้เลยครับ", t1, 0),
            (5, 2, "in", "มีค่าธรรมเนียมไหม", t1, 0),
            (6, 2, "out", "ฟรีครับไม่มีเพิ่ม", t1, 0),
            (7, 3, "in", "ส่งเลขพอร์ต MT5 123456 password=topsecret", t1, 0),
            (8, 3, "out", "เช็คเรียบร้อยครับ โค้ด MNVIP30", t1, 0),
            (9, 4, "in", "งงขั้นตอนครับ mail user@example.com", t_old, 0),
            (10, 4, "out", "รอสักครู่นะครับ", t_old, 0),
        ],
    )
    conn.commit()
    conn.close()
    return path


def test_stratified_sampling_redaction_png_and_dry_run_card(tmp_path: Path) -> None:
    now = datetime(2026, 12, 30, 8, 35, tzinfo=timezone.utc)
    db = _make_bl_dm_db(tmp_path / "bl_dm.sqlite3", now)
    sampled_path = tmp_path / "sampled.json"
    weights_path = tmp_path / "weights.json"
    cards_dir = tmp_path / "cards"
    out_dir = tmp_path / "pngs"

    seen_cards: list[tuple[list, list]] = []

    def fake_raiser(cases, pngs, *, date_str, dry_run=False):
        seen_cards.append((cases, pngs))
        return {"ok": True, "card_id": "Q-20261230-0835-a1b2"}

    res = audit.run_daily(
        date_str="2026-12-30",
        sources=[{"channel": "@black_liquidity", "kind": "bl_dm", "db": db}],
        out_dir=out_dir,
        sampled_path=sampled_path,
        weights_path=weights_path,
        cards_dir=cards_dir,
        max_cases=4,
        now=now,
        card_raiser=fake_raiser,
    )
    assert res["status"] == "ok" and res["count"] == 4
    slots = {c["slot"] for c in res["cases"]}
    assert slots == set(audit.SLOTS)

    # PII & secret redaction check across all sampled bubbles.
    dumped = json.dumps(res["cases"], ensure_ascii=False)
    assert "081-234-5678" not in dumped and "[PHONE]" in dumped
    assert "topsecret" not in dumped and "[REDACTED]" in dumped
    assert "user@example.com" not in dumped and "[EMAIL]" in dumped

    # Rendered PNG dimensions check (1080x1350).
    from PIL import Image

    for p in res["pngs"]:
        with Image.open(p) as im:
            assert im.size == (1080, 1350)

    # Second run skips already sampled threads (dedupe).
    res2 = audit.run_daily(
        date_str="2026-12-31",
        sources=[{"channel": "@black_liquidity", "kind": "bl_dm", "db": db}],
        out_dir=out_dir,
        sampled_path=sampled_path,
        weights_path=weights_path,
        cards_dir=cards_dir,
        max_cases=4,
        now=now,
        card_raiser=fake_raiser,
    )
    assert res2["status"] == "no_new_chats" and res2["count"] == 0

    # Dry-run CLI builder includes --template review --quiet --pick one.
    dry = audit.raise_audit_card(res["cases"][:2], [Path(x) for x in res["pngs"][:2]], date_str="2026-12-30", dry_run=True)
    assert dry["dry_run"] is True
    assert "--template" in dry["cmd"] and "review" in dry["cmd"]
    assert "--quiet" in dry["cmd"]
    assert "--pick" in dry["cmd"] and "one" in dry["cmd"]


def test_ingest_review_routes_by_stars_and_weekly_summary(tmp_path: Path) -> None:
    cards_dir = tmp_path / "cards"
    cards_dir.mkdir()
    reviews = tmp_path / "reviews.jsonl"
    gold = tmp_path / "gold.jsonl"
    weights = tmp_path / "weights.json"
    now = datetime(2026, 12, 30, 9, 0, tzinfo=timezone.utc)

    for cid, slot in (("Q-1", "slot1_turn1"), ("Q-2", "slot2_mid"), ("Q-3", "slot4_edge")):
        (cards_dir / f"{cid}.json").write_text(
            json.dumps({
                "card_id": cid,
                "cases": [{"channel": "@mooniex", "slot": slot, "messages": [{"role": "customer", "text": "hi 089-111-2222"}]}],
            }),
            encoding="utf-8",
        )

    sent: list[tuple[str, str, str]] = []
    sender = lambda role, subj, body, kind: sent.append((role, kind, body)) or True  # noqa: E731

    # 5 stars -> gold bank (sanitized), zero wakes.
    r5 = audit.ingest_review(card_id="Q-1", stars=5, comment="very natural", cards_dir=cards_dir, reviews_path=reviews, gold_bank_path=gold, weights_path=weights, sender_fn=sender, now=now)
    assert r5["action"] == "gold_voice_bank"
    assert sent == []
    gold_txt = gold.read_text(encoding="utf-8")
    assert "089-111-2222" not in gold_txt and "[PHONE]" in gold_txt

    # Duplicate card skipped.
    assert audit.ingest_review(card_id="Q-1", stars=5, cards_dir=cards_dir, reviews_path=reviews, gold_bank_path=gold, weights_path=weights, sender_fn=sender, now=now)["status"] == "skipped_duplicate"

    # 4 stars -> soft report to coo.
    r4 = audit.ingest_review(card_id="Q-2", stars=4, comment="shorter bubble", cards_dir=cards_dir, reviews_path=reviews, gold_bank_path=gold, weights_path=weights, sender_fn=sender, now=now)
    assert r4["action"] == "soft_voice_distillation"
    assert len(sent) == 1 and sent[0][0] == "coo" and sent[0][1] == "report"

    # 2 stars -> blocker wake to coo + cto with replay gate, bumps slot weight.
    r2 = audit.ingest_review(card_id="Q-3", stars=2, comment="too blunt", cards_dir=cards_dir, reviews_path=reviews, gold_bank_path=gold, weights_path=weights, sender_fn=sender, now=now)
    assert r2["action"] == "blocker_wake_coo_cto"
    assert {(x[0], x[1]) for x in sent[1:]} == {("coo", "blocker"), ("cto", "blocker")}
    assert "lunar_replay_ab.py" in sent[1][2]
    assert json.loads(weights.read_text(encoding="utf-8"))["slot4_edge"] > 1.0

    # Weekly summary.
    ws = audit.weekly_summary(reviews_path=reviews, now=now)
    assert ws["count"] == 3
    assert ws["avg_stars"] == pytest.approx((5 + 4 + 2) / 3, abs=0.01)
    assert ws["low_star_pct"] == pytest.approx(33.33, abs=0.05)
    assert ws["channels"]["@mooniex"]["meets_target"] is False


def test_process_ratings_and_systemd_and_org_pipes(tmp_path: Path) -> None:
    cards_dir = tmp_path / "cards"
    cards_dir.mkdir()
    (cards_dir / "Q-9.json").write_text(json.dumps({"card_id": "Q-9", "cases": [{"channel": "@mypasakon", "slot": "slot1_turn1", "messages": []}]}), encoding="utf-8")
    ratings = tmp_path / "outcomes-ratings.jsonl"
    ratings.write_text(json.dumps({"id": "Q-9", "rating_stars": 5, "note": "good"}) + "\n", encoding="utf-8")
    res = audit.process_ratings(
        ratings_path=ratings,
        cards_dir=cards_dir,
        reviews_path=tmp_path / "reviews.jsonl",
        gold_bank_path=tmp_path / "gold.jsonl",
        weights_path=tmp_path / "weights.json",
        sender_fn=lambda *a: True,
    )
    assert res["processed"] == 1 and res["skipped"] == 0

    timer_txt = (ROOT / "scripts" / "systemd" / "org-lunar-daily-audit-card.timer").read_text(encoding="utf-8")
    cp = configparser.ConfigParser(interpolation=None, strict=False)
    cp.optionxform = str  # type: ignore[assignment]
    cp.read_string(timer_txt)
    assert cp["Timer"]["OnCalendar"] == "*-*-* 01:35:00 UTC"
    assert cp["Timer"]["Persistent"] == "true"

    pipes = {p["id"]: p for p in org_pipes.load_registry(ROOT / "config" / "org-pipes.yaml")}
    assert pipes["coo-lunar-daily-audit"]["owner_lane"] == "coo"
    assert pipes["coo-lunar-daily-audit"]["status"] == "working"


def test_node_token_api_strips_bom_and_whitespace() -> None:
    tok_name = "CLAUDE_CODE_OAUTH_TOKEN"
    clean = "sk-ant-oat01-synthetic-valid-token"
    assert node_token_api.load_tokens({tok_name: f"\ufeff  {clean}\r\n"}) == {tok_name: clean}


def test_export_to_sqlite_adds_missing_completion_evidence_column() -> None:
    spec = importlib.util.spec_from_file_location("export_to_sqlite", ROOT / "scripts" / "hub" / "export_to_sqlite.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    class _FakeRow(dict):
        def keys(self):
            return super().keys()

    class _FakeCur:
        def __init__(self, rows):
            self._rows = rows

        def fetchall(self):
            return self._rows

    class _FakeSrc:
        def execute(self, sql, params=()):
            return _FakeCur([_FakeRow(id="t1", title="hello", completion_evidence='{"sha":"abc"}')])

    dst = sqlite3.connect(":memory:")
    dst.execute("CREATE TABLE tasks (id TEXT PRIMARY KEY, title TEXT)")
    n = mod._copy_table(_FakeSrc(), dst, "tasks")
    assert n == 1
    row = dst.execute("SELECT id, title, completion_evidence FROM tasks").fetchone()
    assert row == ("t1", "hello", '{"sha":"abc"}')


def _make_actions_db(path: Path, now: datetime) -> Path:
    t1 = (now - timedelta(hours=1)).isoformat().replace("+00:00", "Z")
    t_old = (now - timedelta(hours=36)).isoformat().replace("+00:00", "Z")
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE actions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            account TEXT NOT NULL,
            subject TEXT NOT NULL,
            kind TEXT NOT NULL,
            status TEXT NOT NULL,
            author TEXT NOT NULL DEFAULT '',
            context TEXT NOT NULL DEFAULT '',
            text TEXT NOT NULL DEFAULT '',
            comment_text TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        """
    )
    conn.executemany(
        "INSERT INTO actions (account, subject, kind, status, author, comment_text, text, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [
            ("bl", "cmt-101", "reply", "sent", "viewer01", "สนใจคืนสเปรดครับ โทร 089-999-1111", "ทักแชทได้เลยครับ", t1, t1),
            ("bl", "cmt-102", "reply", "failed", "viewer02", "ถามเพิ่ม", "fail reply", t1, t1),
            ("bl", "cmt-old", "reply", "sent", "viewer03", "old comment", "old reply", t_old, t_old),
        ],
    )
    conn.commit()
    conn.close()
    return path


def test_v2_discover_sources_plugs_and_globs(tmp_path: Path) -> None:
    plugs = tmp_path / "plugs"
    plugs.mkdir()
    hq = tmp_path / "hq"
    root = tmp_path / "core"
    dm_new = hq / "Work" / "alpha-dm" / "state" / "alpha_dm.sqlite3"
    dm_new.parent.mkdir(parents=True)
    dm_new.write_bytes(b"")
    care_new = hq / "Work" / "MoonieXCare" / "state" / "care_beta_runtime.db"
    care_new.parent.mkdir(parents=True)
    care_new.write_bytes(b"")
    cmt_new = root / "state" / "alpha-comment-reply" / "ledger.sqlite3"
    cmt_new.parent.mkdir(parents=True)
    cmt_new.write_bytes(b"")
    j_dir = tmp_path / "jsonl"
    j_dir.mkdir()
    (j_dir / "yt_main.jsonl").write_text("", encoding="utf-8")

    plug_dm = tmp_path / "gamma_dm.sqlite3"
    plug_dm.write_bytes(b"")
    plug_cmt = tmp_path / "gamma_cmt.sqlite3"
    plug_cmt.write_bytes(b"")
    (plugs / "gamma.yaml").write_text(
        f"channel: '@gamma'\nenabled: true\ndm_db: {plug_dm}\ncomment_ledger: {plug_cmt}\n",
        encoding="utf-8",
    )
    (plugs / "disabled.yaml").write_text(
        f"channel: '@off'\nenabled: false\ndm_db: {plug_dm}\n",
        encoding="utf-8",
    )

    msgs, cmts = audit.discover_audit_sources(
        plugs_dir=plugs,
        hq_dir=hq,
        root_dir=root,
        comment_jsonl_dir=j_dir,
        base_message_sources=(),
        base_comment_sources=(),
    )
    msg_chs = {m["channel"] for m in msgs}
    cmt_chs = {c["channel"] for c in cmts}
    assert msg_chs == {"@alpha", "@beta", "@gamma"}
    assert cmt_chs == {"@alpha", "@gamma", "@yt_main"}


def test_v2_per_channel_1msg_1comment_uncertain_and_qg_batch(tmp_path: Path) -> None:
    now = datetime(2026, 12, 30, 8, 35, tzinfo=timezone.utc)
    t1 = (now - timedelta(hours=1)).isoformat().replace("+00:00", "Z")

    bl_db = _make_bl_dm_db(tmp_path / "bl_dm.sqlite3", now)
    mpk_db = _make_bl_dm_db(tmp_path / "mpk_dm.sqlite3", now)
    bl_cmt_db = _make_actions_db(tmp_path / "bl_cmt.sqlite3", now)
    ext_jsonl = tmp_path / "ext.jsonl"
    ext_jsonl.write_text(
        json.dumps(
            {
                "channel": "@mooniex",
                "comment_id": "j1",
                "post_title": "Clip #1",
                "author": "userA",
                "comment_text": "ขอวิธีสมัครหน่อยครับ",
                "reply_text": "ส่งข้อมูลให้ทาง Inbox แล้วนะครับ",
                "ts": t1,
            },
            ensure_ascii=False,
        ) + "\n",
        encoding="utf-8",
    )

    # Mock QG-... group creation response matching 1 Q-... per item
    def fake_group_raiser(cases, pngs, *, date_str, dry_run=False):
        return {
            "ok": True,
            "group_id": "QG-20261230-0835-9999",
            "card_id": "QG-20261230-0835-9999",
            "questions": [
                {"id": f"Q-20261230-0835-00{i:02d}"} for i in range(1, len(cases) + 1)
            ],
        }

    cards_dir = tmp_path / "cards"
    res = audit.run_daily(
        date_str="2026-12-30",
        sources=[
            {"channel": "@black_liquidity", "kind": "bl_dm", "db": bl_db},
            {"channel": "@mypasakon", "kind": "bl_dm", "db": mpk_db},
        ],
        comment_sources=[
            {"channel": "@black_liquidity", "kind": "actions_db", "db": bl_cmt_db},
            {"channel": "@mooniex", "kind": "jsonl", "db": ext_jsonl},
        ],
        out_dir=tmp_path / "pngs",
        sampled_path=tmp_path / "sampled.json",
        weights_path=tmp_path / "weights.json",
        cards_dir=cards_dir,
        max_uncertain=2,
        now=now,
        card_raiser=fake_group_raiser,
    )
    assert res["status"] == "ok"
    assert res["mode"] == "per_channel"
    # Expected: BL(1 msg + 1 cmt), MPK(1 msg, 0 cmt clean skip), MOONIEX(0 msg, 1 cmt), + 2 uncertain (needs_human) = 6
    by_kind = {}
    for c in res["cases"]:
        by_kind.setdefault(c["item_kind"], []).append(c["channel"])
    assert sorted(by_kind["message"]) == ["@black_liquidity", "@mypasakon"]
    assert sorted(by_kind["comment"]) == ["@black_liquidity", "@mooniex"]
    assert len(by_kind["uncertain"]) == 2

    # PII redacted in comment ledger + rich confidence/turns fields populated
    bl_cmt = next(c for c in res["cases"] if c["item_kind"] == "comment" and c["channel"] == "@black_liquidity")
    assert "089-999-1111" not in bl_cmt["comment_text"] and "[PHONE]" in bl_cmt["comment_text"]
    assert bl_cmt["confidence_tier"] == "high" and bl_cmt["confidence_score"] == 88
    assert isinstance(bl_cmt["target_turn_indices"], list)

    # Comment PNG is valid 1080x1350
    from PIL import Image

    with Image.open(bl_cmt["png_path"]) as im:
        assert im.size == (1080, 1350)

    # Per-question metadata AND group manifest written cleanly
    assert (cards_dir / "QG-20261230-0835-9999.json").is_file()
    q_meta = json.loads((cards_dir / "Q-20261230-0835-0001.json").read_text(encoding="utf-8"))
    assert q_meta["group_id"] == "QG-20261230-0835-9999"
    assert q_meta["item_kind"] in ("message", "comment", "uncertain")

    # Dry-run group payload passes ask_run.prepare_question_group (1 media per item, quiet)
    from tools import ask_run

    dry = audit.raise_audit_group_card(res["cases"], [Path(p) for p in res["pngs"]], date_str="2026-12-30", dry_run=True)
    args = ask_run._parser().parse_args(
        ["ask", "--batch", "-", "--quiet", "--session", "coo-t", "--role", "coo", "--host", "contabo"]
    )
    payload = ask_run.prepare_question_group(dry["items"], args)
    assert payload["delivery"] == "quiet"
    assert len(payload["questions"]) == len(res["cases"])
    assert all(len(q["media"]) == 1 for q in payload["questions"])


def test_v2_2x2_confidence_matrix_and_weekly_breakdown(tmp_path: Path) -> None:
    cards_dir = tmp_path / "cards"
    cards_dir.mkdir()
    reviews = tmp_path / "reviews.jsonl"
    gold = tmp_path / "gold.jsonl"
    boost = tmp_path / "boost.jsonl"
    weights = tmp_path / "weights.json"
    now = datetime(2026, 12, 30, 10, 0, tzinfo=timezone.utc)

    fixtures = [
        ("Q-lc-5", "uncertain", 38, "low", "escalated: needs_human"),
        ("Q-lc-2", "uncertain", 45, "low", "silent_after_bot"),
        ("Q-hc-1", "comment", 88, "high", "verified_clean"),
        ("Q-hc-4", "message", 88, "high", "verified_clean"),
        ("Q-mc-2", "message", 65, "medium", "short_fallback"),
    ]
    for cid, kind, score, tier, reason in fixtures:
        (cards_dir / f"{cid}.json").write_text(
            json.dumps({
                "card_id": cid,
                "item_kind": kind,
                "confidence_score": score,
                "confidence_tier": tier,
                "confidence_reason": reason,
                "cases": [{"channel": "@black_liquidity", "item_kind": kind, "slot": "slot4_edge", "messages": [{"role": "lunar", "text": "ok"}]}],
            }),
            encoding="utf-8",
        )

    sent: list[tuple[str, str, str]] = []
    sender = lambda role, subj, body, kind: sent.append((role, kind, subj)) or True  # noqa: E731

    # Low Conf + 5★ -> confidence_boost AND gold_voice_bank
    r1 = audit.ingest_review(card_id="Q-lc-5", stars=5, comment="actually great", cards_dir=cards_dir, reviews_path=reviews, gold_bank_path=gold, boost_bank_path=boost, weights_path=weights, sender_fn=sender, now=now)
    assert r1["action"] == "confidence_boost"
    assert boost.is_file() and gold.is_file()

    # Low Conf + 2★ -> coach_and_calibrate (report to coo only)
    r2 = audit.ingest_review(card_id="Q-lc-2", stars=2, comment="needs coaching", cards_dir=cards_dir, reviews_path=reviews, gold_bank_path=gold, boost_bank_path=boost, weights_path=weights, sender_fn=sender, now=now)
    assert r2["action"] == "coach_and_calibrate"
    assert sent[-1][0] == "coo" and sent[-1][1] == "report"

    # High Conf + 1★ -> overconfident_critical (P0 blocker to coo + cto)
    sent.clear()
    r3 = audit.ingest_review(card_id="Q-hc-1", stars=1, comment="wrong claim", cards_dir=cards_dir, reviews_path=reviews, gold_bank_path=gold, boost_bank_path=boost, weights_path=weights, sender_fn=sender, now=now)
    assert r3["action"] == "overconfident_critical"
    assert {(x[0], x[1]) for x in sent} == {("coo", "blocker"), ("cto", "blocker")}
    assert all("[OVERCONFIDENT CRITICAL]" in x[2] for x in sent)

    # High Conf + 4★ (no comment) -> healthy_baseline, zero alerts
    sent.clear()
    r4 = audit.ingest_review(card_id="Q-hc-4", stars=4, comment="", cards_dir=cards_dir, reviews_path=reviews, gold_bank_path=gold, boost_bank_path=boost, weights_path=weights, sender_fn=sender, now=now)
    assert r4["action"] == "healthy_baseline"
    assert sent == []

    # Medium Conf + 2★ -> blocker_wake_coo_cto
    sent.clear()
    r5 = audit.ingest_review(card_id="Q-mc-2", stars=2, comment="missed context", cards_dir=cards_dir, reviews_path=reviews, gold_bank_path=gold, boost_bank_path=boost, weights_path=weights, sender_fn=sender, now=now)
    assert r5["action"] == "blocker_wake_coo_cto"
    assert {(x[0], x[1]) for x in sent} == {("coo", "blocker"), ("cto", "blocker")}

    ws = audit.weekly_summary(reviews_path=reviews, now=now)
    assert ws["by_item_kind"]["comment"]["count"] == 1
    assert ws["by_item_kind"]["message"]["count"] == 2
    assert ws["by_item_kind"]["uncertain"]["count"] == 2
    assert ws["matrix_counts"]["overconfident_critical"] == 1
    assert ws["matrix_counts"]["confidence_boost"] == 1


def test_style_a_payload_across_dm_uncertain_comment_and_prepare_group(tmp_path: Path) -> None:
    from tools import ask_run

    png = tmp_path / "card.png"
    png.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 64)
    cases = [
        {
            "channel": "@mooniex",
            "item_kind": "message",
            "confidence_score": 88,
            "confidence_tier": "high",
            "confidence_reason": "clean closing",
            "context_summary": "เปิดพอร์ตไว้แล้ว",
            "updated_at": "2026-12-30T12:42:00Z",
            "target_turn_indices": [1, 2],
            "messages": [
                {"role": "customer", "text": "ขอโค้ดหน่อย โทร 081-234-5678"},
                {"role": "assistant", "text": "ใช้โค้ดนี้ได้เลยครับ"},
                {"role": "lunar", "text": "QPHQ7"},
            ],
            "media_attachments": [],
        },
        {
            "channel": "@black_liquidity",
            "item_kind": "uncertain",
            "confidence_score": 42,
            "confidence_tier": "low",
            "confidence_reason": "ลูกค้าแชร์คลิปมาถาม",
            "context_summary": "บริบทก่อนหน้า",
            "updated_at": "2026-12-30T12:45:00Z",
            "target_turn_indices": [1],
            "messages": [
                {"role": "customer", "text": "สวัสดีครับ"},
                {"role": "customer", "text": "คลิปนี้จริงไหมครับ"},
                {"role": "lunar", "text": "ขอเช็คสักครู่นะครับ"},
            ],
            "media_attachments": [{"kind": "video", "label": "คลิป TikTok", "summary": "เทรดทองแม่นขึ้น 70%"}],
        },
        {
            "channel": "@mypasakon",
            "item_kind": "comment",
            "confidence_score": 86,
            "confidence_tier": "high",
            "confidence_reason": "comment reply sent",
            "post_title": "เทรดทองแม่นขึ้นตั้ง 70% แต่พอร์ตโตช้ากว่าเดิม",
            "author": "@user_123491",
            "comment_text": "มือใหม่อยากได้ชีททอง1 ติดต่อ 089-111-2222",
            "reply_text": "ทักแชทช่องได้เลยครับ",
            "updated_at": "2026-12-30T13:00:00Z",
            "messages": [
                {"role": "customer", "text": "มือใหม่อยากได้ชีททอง1 ติดต่อ 089-111-2222"},
                {"role": "lunar", "text": "ทักแชทช่องได้เลยครับ"},
            ],
            "media_attachments": [],
        },
    ]

    items = audit.build_audit_group_items(cases, [png, png, png], date_str="2026-12-30")
    assert len(items) == 3

    args = ask_run._parser().parse_args(
        ["ask", "--batch", "-", "--quiet", "--session", "coo-t", "--role", "coo", "--host", "contabo"]
    )
    payload = ask_run.prepare_question_group(items, args)
    assert payload["delivery"] == "quiet"
    assert len(payload["questions"]) == 3

    # 1. LINE OA DM message with standalone code bubble + PII redaction
    la0 = payload["questions"][0]["fields"]["lunar_audit"]
    assert la0["v"] == 2 and la0["style"] == "A"
    assert la0["index"] == 1 and la0["total"] == 3
    assert la0["tab_label"] == "MX LINE"
    assert la0["surface_label"] == "LINE OA"
    assert la0["bucket_label"] == "สุ่มประจำวัน"
    assert la0["confidence_tier_th"] == "สูง"
    assert la0["action_hint"] == "ถ้าตอบผิด 1-2★ = แก้ด่วน CRITICAL"
    assert la0["spotlight_time"] == "19:42"
    assert "081-234-5678" not in la0["turns"][0]["text"] and "[PHONE]" in la0["turns"][0]["text"]
    assert la0["turns"][2]["is_code"] is True and la0["turns"][2]["target"] is True

    # 2. Uncertain TikTok DM with media attachment on first target customer turn
    la1 = payload["questions"][1]["fields"]["lunar_audit"]
    assert la1["tab_label"] == "น่าสงสัย 42%"
    assert la1["surface_label"] == "TikTok DM"
    assert la1["bucket_label"] == "เคสน่าสงสัย"
    assert la1["confidence_tier_th"] == "ต่ำ"
    assert la1["action_hint"] == "4-5★ เสริมมั่นใจ / 1-3★ ปรับสอน"
    assert len(la1["turns"][1]["attachments"]) == 1
    assert la1["turns"][1]["attachments"][0]["kind"] == "video"

    # 3. Public comment reply with masked author, source_video, auto_gate_summary, PII redaction
    la2 = payload["questions"][2]["fields"]["lunar_audit"]
    assert la2["tab_label"] == "MPK เมนต์"
    assert la2["surface_label"] == "คอมเมนต์สาธารณะ"
    assert la2["source_video"]["title"].startswith("เทรดทองแม่นขึ้น")
    assert "***" in la2["comment_author"] and "123491" not in la2["comment_author"]
    assert "089-111-2222" not in la2["comment_text"] and "[PHONE]" in la2["comment_text"]
    assert la2["reply_author"] == "LuNar ตอบกลับในนาม @mypasakon"
    assert la2["auto_gate_summary"] == "ตรวจอัตโนมัติผ่าน: ปลอดลิงก์ดิบ, ปลอด % รีเบต"
    for q in payload["questions"]:
        raw_bytes = len(json.dumps(q["fields"]["lunar_audit"], ensure_ascii=False).encode("utf-8"))
        assert raw_bytes <= 12288


def test_raise_passes_coo_identity_loud_fails_and_preserves_sampled_ids(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import types

    now = datetime(2026, 12, 31, 1, 35, tzinfo=timezone.utc)
    db = _make_bl_dm_db(tmp_path / "bl_dm.sqlite3", now)
    sampled_path = tmp_path / "sampled.json"
    out_dir = tmp_path / "pngs"
    cards_dir = tmp_path / "cards"

    monkeypatch.setattr("lib.roles.current_lane_clevel", lambda lane: "4da7cfa6" if lane == "coo" else None)

    seen_cmds: list[list[str]] = []

    def failing_runner(cmd, **kwargs):
        seen_cmds.append(list(cmd))
        return types.SimpleNamespace(returncode=2, stdout="", stderr="question_needs_c_level")

    # 1. raise_audit_group_card passes --role coo --lane coo --session coo-4da7cfa6
    png = tmp_path / "p.png"
    png.write_bytes(b"PNG")
    res_g = audit.raise_audit_group_card(
        [{"channel": "@mooniex", "item_kind": "message", "messages": [{"role": "lunar", "text": "ok"}]}],
        [png],
        date_str="2026-12-31",
        runner=failing_runner,
    )
    assert res_g["ok"] is False
    cmd_g = seen_cmds[-1]
    assert cmd_g[cmd_g.index("--role") + 1] == "coo"
    assert cmd_g[cmd_g.index("--lane") + 1] == "coo"
    assert cmd_g[cmd_g.index("--session") + 1] == "coo-4da7cfa6"

    # 2. raise_audit_card also passes --role coo --lane coo --session coo-4da7cfa6
    res_s = audit.raise_audit_card(
        [{"channel": "@mooniex", "slot": "slot1_turn1"}],
        [png],
        date_str="2026-12-31",
        runner=failing_runner,
    )
    assert res_s["ok"] is False
    cmd_s = seen_cmds[-1]
    assert cmd_s[cmd_s.index("--role") + 1] == "coo"
    assert cmd_s[cmd_s.index("--lane") + 1] == "coo"
    assert cmd_s[cmd_s.index("--session") + 1] == "coo-4da7cfa6"

    # 3. run_daily preserves sampled_ids.json when raise fails and main() returns 1
    def fake_fail_run(**kwargs):
        return {
            "status": "raise_failed",
            "ok": False,
            "date": "2026-12-31",
            "count": 1,
            "card": {"ok": False, "error": "boom"},
        }

    run_res = audit.run_daily(
        date_str="2026-12-31",
        sources=[{"channel": "@black_liquidity", "kind": "bl_dm", "db": db}],
        out_dir=out_dir,
        sampled_path=sampled_path,
        weights_path=tmp_path / "weights.json",
        cards_dir=cards_dir,
        max_cases=2,
        now=now,
        card_raiser=lambda *a, **k: {"ok": False, "group_id": None, "card_id": None, "error": "exit 2"},
    )
    assert run_res["status"] == "raise_failed"
    assert run_res["ok"] is False
    assert not sampled_path.exists()

    monkeypatch.setattr(audit, "run_daily", fake_fail_run)
    assert audit.main(["run", "--json"]) == 1

    # 4. Systemd unit copies stay identical with Group=sompong and Environment=CXO_ROLE=coo.
    svc_scripts = (ROOT / "scripts" / "systemd" / "org-lunar-daily-audit-card.service").read_text(encoding="utf-8")
    svc_deploy = (ROOT / "deploy" / "systemd" / "org-lunar-daily-audit-card.service").read_text(encoding="utf-8")
    tmr_scripts = (ROOT / "scripts" / "systemd" / "org-lunar-daily-audit-card.timer").read_text(encoding="utf-8")
    tmr_deploy = (ROOT / "deploy" / "systemd" / "org-lunar-daily-audit-card.timer").read_text(encoding="utf-8")
    assert svc_scripts == svc_deploy
    assert tmr_scripts == tmr_deploy
    assert "Group=sompong" in svc_scripts
    assert "Environment=CXO_ROLE=coo" in svc_scripts


def test_thai_font_guard_bkk_timestamp_and_header_clipping(tmp_path: Path) -> None:
    from PIL import Image

    # 1. Bundled IBM Plex Sans Thai loads and passes Thai glyph guard.
    reg = audit._load_font(32)
    bold = audit._load_font(36, bold=True)
    assert "IBMPlexSansThai" in str(getattr(reg, "path", ""))
    assert "IBMPlexSansThai" in str(getattr(bold, "path", ""))
    audit._assert_font_has_thai(reg)

    # 2. Latin-only font or missing .notdef glyph fails closed with RuntimeError.
    class _FakeMask:
        def __init__(self, data: bytes, w: int = 8) -> None:
            self._data = data
            self.size = (w, 12)

        def __bytes__(self) -> bytes:
            return self._data

    class _FakeNotdefFont:
        def getmask(self, _ch: str):
            return _FakeMask(b"\x01\x02\x03")

    with pytest.raises(RuntimeError, match="No Thai-capable font"):
        audit._assert_font_has_thai(_FakeNotdefFont())
    dejavu = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"
    if Path(dejavu).is_file():
        with pytest.raises(RuntimeError, match="No Thai-capable font"):
            audit._load_font(28, candidates=[dejavu])

    # 3. Asia/Bangkok timestamp formatting.
    assert audit._format_ts_th("2026-12-31T01:15:00Z") == "2026-12-31 08:15 TH"
    assert audit._format_ts_th(None) == "unknown TH"

    # 4. Very long Thai DM & Public Comment cards never clip past CARD_WIDTH - 44 in header band.
    long_txt = "ทดสอบข้อความหัวเรื่องภาษาไทยยาวมากๆเพื่อป้องกันข้อความล้นขอบขวาของรูปภาพ " * 4
    dm_png = tmp_path / "dm_long.png"
    audit.render_chat_card_png(
        {
            "item_kind": "message",
            "channel": "@black_liquidity",
            "slot": "slot2_mid_very_long_slot_name_check",
            "confidence_score": 88,
            "confidence_tier": "high",
            "updated_at": "2026-12-31T01:15:00Z",
            "context_summary": long_txt,
            "messages": [
                {"role": "customer", "text": "สวัสดีครับ ขอสอบถามวิธีตั้งค่าหน่อยครับ"},
                {"role": "lunar", "text": "ยินดีดูแลครับ ทักขั้นตอนได้เลย"},
            ],
        },
        dm_png,
    )
    cmt_png = tmp_path / "cmt_long.png"
    audit.render_comment_card_png(
        {
            "item_kind": "comment",
            "channel": "@mypasakon_super_long_handle",
            "confidence_score": 42,
            "confidence_tier": "low",
            "updated_at": "2026-12-31T01:15:00Z",
            "post_title": long_txt,
            "author": "@viewer01",
            "comment_text": "ขอรายละเอียดเพิ่มเติมครับ",
            "reply_text": "ส่งข้อมูลให้ทางแชทเรียบร้อยแล้วครับ",
        },
        cmt_png,
    )

    header_bg = (23, 28, 36)
    for png_path, y_end in ((dm_png, 151), (cmt_png, 167)):
        with Image.open(png_path) as im:
            px = im.load()
            for y in range(60, y_end):
                for x in range(audit.CARD_WIDTH - 44, audit.CARD_WIDTH):
                    assert px[x, y] == header_bg, f"clipped header pixel in {png_path.name} at ({x},{y})={px[x, y]}"
            # Confirm non-background glyph pixels rendered inside the chat/comment bubble area.
            found_ink = False
            for y in range(250, 520, 4):
                for x in range(80, 420, 4):
                    r, g, b = px[x, y]
                    if r > 180 and g > 180 and b > 180:
                        found_ink = True
                        break
                if found_ink:
                    break
            assert found_ink, f"expected bright Thai glyph pixels in {png_path.name}"

    # 5. Customer emojis (.notdef in IBM Plex Sans Thai) are stripped cleanly without tofu boxes,
    #    and Thai leading vowels (เ แ โ ไ ใ) never wrap orphaned at line end.
    from PIL import ImageDraw

    emoji_txt = "ได้ครับผม" + chr(0x1F64F) * 3 + chr(0xFE0F)
    assert audit._sanitize_render_text(emoji_txt, reg) == "ได้ครับผม"
    probe_im = Image.new("RGB", (audit.CARD_WIDTH, 200), (14, 17, 22))
    probe_draw = ImageDraw.Draw(probe_im)
    wrapped = audit._wrap_lines(
        probe_draw,
        "เข้า ประวัติธุรกรรม ดูรายการเงินเข้าพอร์ต 452097599 ได้เลยครับ",
        reg,
        708,
    )
    assert all(not (ln and 0x0E40 <= ord(ln[-1]) <= 0x0E44) for ln in wrapped), f"orphaned leading vowel: {wrapped}"


def test_a_clip_id_is_never_shown_as_the_customers_comment(tmp_path: Path) -> None:
    """1 Jan 2027: the CEO judged a card whose "comment" was the clip's own id. Uses the real ledger, old schema first."""
    from tools.desktop_ops.ledger import STATUS_SENT, Ledger

    now = datetime.now(timezone.utc)
    db = tmp_path / "ledger.sqlite3"
    Ledger(db)
    with sqlite3.connect(db) as c:                                # a ledger from before the two columns existed
        c.execute("ALTER TABLE actions DROP COLUMN comment_text")
        c.execute("ALTER TABLE actions DROP COLUMN post_title")
    led = Ledger(db)
    led.begin("bl", "old", "reply", text="ทักมาได้เลยครับ", context="7000000000000000001")
    led.mark("bl", "old", "reply", STATUS_SENT)
    led.begin("bl", "new", "reply", text="ทำได้ครับ", context="7000000000000000001",
              comment_text="พอร์ตเซนทำได้ไหม", post_title="สอนตั้งค่า")
    led.mark("bl", "new", "reply", STATUS_SENT)

    rows = audit.load_comment_ledger_replies("@black_liquidity", db, since=now - timedelta(hours=1), now=now)
    assert [(r["comment_text"], r["post_title"]) for r in rows] == [("พอร์ตเซนทำได้ไหม", "สอนตั้งค่า")]


def test_a_long_dm_shows_its_newest_turns_with_our_reply(tmp_path: Path) -> None:
    """A 36-message thread was cut at message 24, so the card hid the answer the customer had got."""
    now = datetime(2026, 12, 30, 8, 35, tzinfo=timezone.utc)
    db = _make_bl_dm_db(tmp_path / "bl_dm.sqlite3", now)
    base = now - timedelta(hours=3)
    with sqlite3.connect(db) as c:
        c.execute("DELETE FROM messages WHERE conversation_id = 3")
        for i in range(36):
            c.execute("INSERT INTO messages VALUES (?,?,?,?,?,?)",
                      (100 + i, 3, "out" if i % 2 else "in", f"ข้อความที่ {i}",
                       (base + timedelta(minutes=i)).isoformat().replace("+00:00", "Z"), 0))
    row = next(t for t in audit.load_bl_dm_threads("@black_liquidity", db, since=now - timedelta(hours=24), now=now)
               if t["thread_id"] == "conv-3")
    assert [m["text"] for m in row["messages"]] == [f"ข้อความที่ {i}" for i in range(30, 36)]
    assert row["messages"][-1]["role"] == "lunar"


def test_a_three_bubble_line_reply_is_shown_as_three_bubbles(tmp_path: Path) -> None:
    now = datetime(2026, 12, 30, 8, 35, tzinfo=timezone.utc)
    ts = (now - timedelta(hours=1)).isoformat()
    db = tmp_path / "care_x_runtime.db"
    with sqlite3.connect(db) as c:
        c.execute("CREATE TABLE care_queue (customer_id TEXT, text TEXT, received_at TEXT)")
        c.execute("CREATE TABLE care_outbox (recipient_id TEXT, payload_json TEXT, sent_at TEXT, created_at TEXT)")
        c.execute("INSERT INTO care_queue VALUES ('U1', 'พอร์ตผูกแล้วไหม', ?)", ((now - timedelta(hours=2)).isoformat(),))
        c.execute("INSERT INTO care_outbox VALUES ('U1', ?, ?, ?)",
                  ('[{"type":"text","text":"หนึ่ง"},{"type":"text","text":"สอง"},{"type":"text","text":"สาม"}]', ts, ts))
    row, = audit.load_care_threads("@x", db, since=now - timedelta(hours=24), now=now)
    assert [m["text"] for m in row["messages"]] == ["พอร์ตผูกแล้วไหม", "หนึ่ง", "สอง", "สาม"]
    assert row["target_turn_indices"] == [1, 2, 3]
