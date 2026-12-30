"""Tests for fail-closed `--keyword-only` + `--keyword-allowlist` and `org-mpk-comment-delta.service`."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools import bl_comment_reply as bcr  # noqa: E402

ALLOW = frozenset({bcr.normalize_th("ทองตรุษจีน"), bcr.normalize_th("ชีททอง1")})


def _comment(cid: str, text: str, author: str = "viewer1") -> bcr.Comment:
    return bcr.Comment(
        comment_id=cid,
        item_id="7721010800562851078",
        item_desc="คลิปเทรดทอง",
        author=author,
        text=text,
        created_at=1767139200,
    )


def _mpk_registry() -> bcr.Registry:
    base = bcr.Registry(
        intents=[
            bcr.Intent("rebate", ("คืนสเปรด", "รีเบต"), "live rule"),
            bcr.Intent("open_account", ("เปิดพอร์ต", "XM", "EXNESS"), "live rule"),
        ],
        clips=[],
    )
    return bcr.apply_channel_extra_keywords(base, bcr.resolve_comment_channel("mypasakon"))


def test_personal_voice_pool_has_no_admin_team_links_or_codes() -> None:
    forbidden = ("แอดมิน", "ทีมงาน", "http", "www.", ".com", "%", "$", "QPHQ7", "898DY", "111153708", "111155019", "484hmkqs", "black liquidity")
    for opener in bcr._PERSONAL_OPEN:
        for body in bcr._PERSONAL_BODY_DEFAULT:
            txt = f"{opener} {body}".strip()
            low = txt.lower()
            for bad in forbidden:
                assert bad not in low, f"{bad!r} found in {txt!r}"
            assert bcr.public_text_problems(txt, needs_inbox=True) == [], txt


def test_classify_keyword_only_allowlist_fails_closed() -> None:
    reg = _mpk_registry()

    # Empty allowlist fails closed even on ทองตรุษจีน / ชีททอง1.
    for kw in ("ทองตรุษจีน", "ชีททอง1"):
        d = bcr.classify(_comment("e", kw), reg=reg, clip=None, account="mypasakon", live=True,
                         keyword_only=True, keyword_allowlist=frozenset())
        assert d.category == "skipped" and d.reason == "keyword_allowlist_empty" and d.would_dm is False

    # Allowlisted exact terms match with would_dm=False (comments-only).
    d_cny = bcr.classify(_comment("p1", "ทองตรุษจีน"), reg=reg, clip=None, account="mypasakon", live=True,
                         keyword_only=True, keyword_allowlist=ALLOW)
    assert d_cny.category == "keyword" and d_cny.intent == "clip/K-20261230-008" and d_cny.would_dm is False

    d_sg1 = bcr.classify(_comment("p2", "ชีททอง1"), reg=reg, clip=None, account="mypasakon", live=True,
                         keyword_only=True, keyword_allowlist=ALLOW)
    assert d_sg1.category == "keyword" and d_sg1.intent == "channel/mypasakon_extra" and d_sg1.would_dm is False

    # Non-allowlisted terms, rebate, open_account, interest, fuzzy typo, and general comments ALL skipped.
    negatives = (
        ("n1", "ขอบคุณสำหรับความรู้ดีๆ ครับ"),
        ("n2", "สนใจ1"),
        ("n3", "คืนสเปรด"),
        ("n4", "รีเบต"),
        ("n5", "เปิดพอร์ต XM"),
        ("n6", "EXNESS"),
        ("n7", "อินดิเคเตอร์"),
        ("n8", "อีบุ๊ก"),
        ("n9", "คอร์สฟรี"),
        ("n10", "mypasakoncta"),
        ("n11", "ชีททอง2"),
    )
    for cid, text in negatives:
        d = bcr.classify(_comment(cid, text), reg=reg, clip=None, account="mypasakon", live=True,
                         keyword_only=True, keyword_allowlist=ALLOW)
        assert d.category == "skipped", f"{text!r} was not skipped: {d}"
        assert d.would_dm is False
        assert d.unsure is False

    # Default mode remains backwards compatible.
    d_int_default = bcr.classify(_comment("d1", "สนใจ1"), reg=reg, clip=None, account="mypasakon", live=True)
    assert d_int_default.category == "general" and d_int_default.would_dm is True


def test_actual_cli_keyword_only_allowlist_and_refusals(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    kw_md = tmp_path / "keywords.md"
    kw_md.write_text(
        "# Keywords\n\n"
        "| Intent | Keyword | Status |\n|---|---|---|\n"
        "| rebate | คืนสเปรด, รีเบต | live rule |\n"
        "| open_account | เปิดพอร์ต, XM, EXNESS | live rule |\n"
        "| value_magnet (`@mypasakon` + `@mooniex`) | **ชีททอง1** | **CEO APPROVED Q-20261230-0351-2247** |\n",
        encoding="utf-8",
    )
    in_json = tmp_path / "comments.json"
    in_json.write_text(
        json.dumps([
            {"comment_id": "c1", "item_id": "1001", "item_desc": "clip", "author": "u1", "text": "ขอบคุณมากครับ"},
            {"comment_id": "c2", "item_id": "1001", "item_desc": "clip", "author": "u2", "text": "สนใจ1"},
            {"comment_id": "c3", "item_id": "1001", "item_desc": "clip", "author": "u3", "text": "คืนสเปรด"},
            {"comment_id": "c4", "item_id": "1001", "item_desc": "clip", "author": "u4", "text": "เปิดพอร์ต XM"},
            {"comment_id": "c5", "item_id": "1001", "item_desc": "clip", "author": "u5", "text": "รีเบต"},
            {"comment_id": "c6", "item_id": "1001", "item_desc": "clip", "author": "u6", "text": "ทองตรุษจีน"},
            {"comment_id": "c7", "item_id": "1001", "item_desc": "clip", "author": "u7", "text": "ชีททอง1"},
        ], ensure_ascii=False),
        encoding="utf-8",
    )
    out_json = tmp_path / "out.json"
    out_md = tmp_path / "out.md"

    env = {"PATH": "/usr/local/bin:/usr/bin:/bin", "PYTHONDONTWRITEBYTECODE": "1", "PYTEST_CURRENT_TEST": "1"}
    proc = subprocess.run(
        [
            sys.executable, str(ROOT / "tools" / "bl_comment_reply.py"),
            "--channel", "mypasakon",
            "--keyword-only",
            "--keyword-allowlist", "ทองตรุษจีน,ชีททอง1",
            "--no-dm-probe",
            "--from-json", str(in_json),
            "--keywords", str(kw_md),
            "--state-dir", str(tmp_path / "state"),
            "--out", str(out_md),
            "--json-out", str(out_json),
        ],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == bcr.EXIT_OK, proc.stderr
    rows = {r["comment_id"]: r for r in json.loads(out_json.read_text(encoding="utf-8"))}
    for skipped_id in ("c1", "c2", "c3", "c4", "c5"):
        assert rows[skipped_id]["category"] == "skipped", rows[skipped_id]
        assert rows[skipped_id]["would_dm"] is False
        assert not rows[skipped_id].get("reply")
    for ok_id in ("c6", "c7"):
        r = rows[ok_id]
        assert r["category"] == "keyword" and r["would_dm"] is False and r["reply"]
        assert "แอดมิน" not in r["reply"] and "ทีมงาน" not in r["reply"]
        assert "http" not in r["reply"].lower() and "www." not in r["reply"].lower()
    md = out_md.read_text(encoding="utf-8")
    assert "template (--keyword-only" in md
    assert "model spend this run: $0.00000" in md

    # Empty allowlist via CLI fails closed on every comment.
    out_empty = tmp_path / "out_empty.json"
    proc_empty = subprocess.run(
        [
            sys.executable, str(ROOT / "tools" / "bl_comment_reply.py"),
            "--channel", "mypasakon",
            "--keyword-only",
            "--no-dm-probe",
            "--from-json", str(in_json),
            "--keywords", str(kw_md),
            "--state-dir", str(tmp_path / "state_empty"),
            "--json-out", str(out_empty),
        ],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc_empty.returncode == bcr.EXIT_OK, proc_empty.stderr
    for row in json.loads(out_empty.read_text(encoding="utf-8")):
        assert row["category"] == "skipped" and row["would_dm"] is False and not row.get("reply")

    # Refuses combining --keyword-only with --offense-dm-first or --live-dm.
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    for bad_flag in ("--offense-dm-first", "--live-dm"):
        rc = bcr.main([
            "--channel", "mypasakon", "--live", "--keyword-only", bad_flag,
            "--keyword-allowlist", "ทองตรุษจีน,ชีททอง1",
            "--state-dir", str(tmp_path / "state_refuse"),
        ])
        assert rc == bcr.EXIT_LIVE_REFUSED


def test_30_day_clip_cutoff_drops_old_clips() -> None:
    now = datetime(2026, 12, 31, 0, 0, tzinfo=timezone.utc)
    clips = [
        bcr.StudioClip(item_id="fresh10", title="fresh", posted_at=now - timedelta(days=10)),
        bcr.StudioClip(item_id="edge30", title="edge", posted_at=now - timedelta(days=30)),
        bcr.StudioClip(item_id="old31", title="old31", posted_at=now - timedelta(days=31)),
        bcr.StudioClip(item_id="y2024", title="y2024", posted_at=datetime(2024, 11, 1, tzinfo=timezone.utc)),
        bcr.StudioClip(item_id="y2021", title="y2021", posted_at=datetime(2021, 9, 1, tzinfo=timezone.utc)),
    ]
    picked = [c.item_id for c in bcr.select_clips_to_walk(clips, max_clips=20, max_age_days=30, now=now)]
    assert picked == ["fresh10", "edge30"]


def test_org_mpk_comment_delta_service_comments_only_allowlisted_30d() -> None:
    unit = (ROOT / "deploy" / "systemd" / "org-mpk-comment-delta.service").read_text(encoding="utf-8")
    assert "--keyword-only" in unit
    assert "--keyword-allowlist ทองตรุษจีน,ชีททอง1" in unit
    assert "--max-age-days 30" in unit
    assert "--max-age-days 0" not in unit
    assert "--offense-dm-first" not in unit
    assert "BL_DM_LIVE=1" not in unit
