"""Tests for `--keyword-only` in `tools/bl_comment_reply.py` and `org-mpk-comment-delta.service`."""
from __future__ import annotations

import json
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools import bl_comment_reply as bcr  # noqa: E402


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
    base = bcr.Registry(intents=[bcr.Intent("rebate", ("คืนสเปรด", "รีเบต"), "live rule")], clips=[])
    return bcr.apply_channel_extra_keywords(base, bcr.resolve_comment_channel("mypasakon"))


def test_classify_keyword_only_skips_general_and_interest_keeps_mpk_keywords() -> None:
    reg = _mpk_registry()

    d_gen = bcr.classify(_comment("c1", "ขอบคุณสำหรับความรู้ดีๆ ครับ"), reg=reg, clip=None,
                         account="mypasakon", live=True, keyword_only=True)
    assert d_gen.category == "skipped"
    assert d_gen.reason == "keyword_only"
    assert d_gen.would_dm is False
    assert d_gen.unsure is False

    d_int = bcr.classify(_comment("c2", "สนใจ1"), reg=reg, clip=None,
                         account="mypasakon", live=True, keyword_only=True)
    assert d_int.category == "skipped"
    assert d_int.reason == "keyword_only"
    assert d_int.would_dm is False
    assert d_int.unsure is False

    # Backwards compatible default keeps interest comments eligible when keyword_only is False.
    d_int_default = bcr.classify(_comment("c2", "สนใจ1"), reg=reg, clip=None,
                                 account="mypasakon", live=True)
    assert d_int_default.category == "general"
    assert d_int_default.would_dm is True

    d_cny = bcr.classify(_comment("c3", "ทองตรุษจีน"), reg=reg, clip=None,
                         account="mypasakon", live=True, keyword_only=True)
    assert d_cny.category == "keyword"
    assert d_cny.intent == "clip/K-20261230-008"
    assert d_cny.would_dm is True

    d_sg1 = bcr.classify(_comment("c4", "ชีททอง1"), reg=reg, clip=None,
                         account="mypasakon", live=True, keyword_only=True)
    assert d_sg1.category == "keyword"
    assert d_sg1.intent == "channel/mypasakon_extra"
    assert d_sg1.would_dm is True


def test_main_keyword_only_uses_template_only_and_skips_general_and_interest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _no_infisical(*_a, **_kw):
        raise AssertionError("keyword-only must not call Infisical or look up model keys")

    def _no_gemini(*_a, **_kw):
        raise AssertionError("keyword-only must not instantiate GeminiWriter")

    def _no_agno(*_a, **_kw):
        raise AssertionError("keyword-only must not instantiate LunarAgnoCommentWriter")

    monkeypatch.setattr(bcr, "maybe_reexec_under_infisical", _no_infisical)
    monkeypatch.setattr(bcr, "GeminiWriter", _no_gemini)
    monkeypatch.setattr(bcr, "LunarAgnoCommentWriter", _no_agno)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)

    kw_md = tmp_path / "keywords.md"
    kw_md.write_text("# Keywords\n", encoding="utf-8")
    in_json = tmp_path / "comments.json"
    in_json.write_text(
        json.dumps([
            {"comment_id": "c1", "item_id": "1001", "item_desc": "clip", "author": "u1", "text": "ขอบคุณมากครับ"},
            {"comment_id": "c2", "item_id": "1001", "item_desc": "clip", "author": "u2", "text": "สนใจ1"},
            {"comment_id": "c3", "item_id": "1001", "item_desc": "clip", "author": "u3", "text": "ทองตรุษจีน"},
            {"comment_id": "c4", "item_id": "1001", "item_desc": "clip", "author": "u4", "text": "ชีททอง1"},
        ], ensure_ascii=False),
        encoding="utf-8",
    )
    out_json = tmp_path / "out.json"
    out_md = tmp_path / "out.md"
    rc = bcr.main([
        "--channel", "mypasakon",
        "--keyword-only",
        "--no-dm-probe",
        "--from-json", str(in_json),
        "--keywords", str(kw_md),
        "--state-dir", str(tmp_path / "state"),
        "--out", str(out_md),
        "--json-out", str(out_json),
    ])
    assert rc == bcr.EXIT_OK
    rows = {r["comment_id"]: r for r in json.loads(out_json.read_text(encoding="utf-8"))}
    assert rows["c1"]["category"] == "skipped" and rows["c1"]["would_dm"] is False and not rows["c1"].get("reply")
    assert rows["c2"]["category"] == "skipped" and rows["c2"]["would_dm"] is False and not rows["c2"].get("reply")
    assert rows["c3"]["category"] == "keyword" and rows["c3"]["reply"]
    assert rows["c4"]["category"] == "keyword" and rows["c4"]["reply"]
    assert "template (--keyword-only)" in out_md.read_text(encoding="utf-8")
    assert "model spend this run: $0.00000" in out_md.read_text(encoding="utf-8")


def test_org_mpk_comment_delta_service_uses_keyword_only_and_30d_cutoff() -> None:
    unit = (ROOT / "deploy" / "systemd" / "org-mpk-comment-delta.service").read_text(encoding="utf-8")
    assert "--keyword-only" in unit
    assert "--max-age-days 30" in unit
    assert "--max-age-days 0" not in unit
