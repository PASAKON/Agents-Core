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
