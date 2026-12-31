"""Single-source-of-truth tests for `unique_clip_keywords` (`ตรุษจีน88` & `ทองตรุษจีน`).

Verifies every consumer reads `config/tiktok-keywords.yaml`:
  - `tools/bl_comment_reply.py` (prepended before generic intents + `mpk-comment-inbox-replies.md`)
  - `tools/bl_dm/lunar.py` (BL `ตรุษจีน88` -> rebate, MPK `ทองตรุษจีน` gated on `ebook_confirmed`)
  - `tools/care_runner.py` & `tools/lead_magnet_bind.py` (`ชีททอง1` unchanged, `ทองตรุษจีน` gated on `ebook_confirmed` + whole-only)
  - `tools/rebate_leads_export.py` (exact attribution to `K-20261230-005` / `K-20261230-008`)
  - Bad/empty YAML fails safe (bots keep running on existing keywords).
"""
from __future__ import annotations

from pathlib import Path
import sys

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from lib import clip_keywords  # noqa: E402
from lib.care import outbound_facts as obf  # noqa: E402
from tools import bl_comment_reply, care_runner, lead_magnet_bind as lmb, rebate_leads_export as rle  # noqa: E402
from tools.bl_dm import lunar as bl_lunar  # noqa: E402


def _write_mpk_yaml(tmp_path: Path, *, ebook_confirmed: bool) -> Path:
    data = yaml.safe_load((ROOT / "config" / "tiktok-keywords.yaml").read_text(encoding="utf-8"))
    for entry in data["unique_clip_keywords"]:
        if entry["channel"] == "mypasakon" and entry["keyword"] == "ทองตรุษจีน":
            entry["ebook_confirmed"] = ebook_confirmed
    out = tmp_path / f"tiktok-keywords-{ebook_confirmed}.yaml"
    out.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8")
    return out


def test_seeded_yaml_and_fail_safe_loader(tmp_path: Path) -> None:
    bl = clip_keywords.load_unique_clip_keywords(channel="black_liquidity")
    mpk = clip_keywords.load_unique_clip_keywords(channel="mypasakon")
    assert [e["keyword"] for e in bl] == [
        "ตรุษจีน88",
        "รีเบต31",
        "แฉW1",
        "สเปรด01",
        "เช็กโบรก02",
        "รีเบต03",
        "คืนสเปรด04",
        "เช็กถอน05",
        "สตอรี่BL",
    ]
    assert bl[0]["clip_id"] == "K-20261230-005"
    assert bl[0]["intent"] == "rebate"
    assert bl[1]["clip_id"] == "K-20261231-003"
    assert bl[1]["intent"] == "rebate"

    assert [e["keyword"] for e in mpk] == [
        "ทองตรุษจีน",
        "เช็กจุดW1",
        "ตั้งค่าW1",
        "อินดี้01",
        "เสี่ยง02",
        "กราฟทอง03",
        "ข่าวทอง04",
        "แผนทอง05",
        "สตอรี่MPK",
    ]
    assert mpk[0]["clip_id"] == "K-20261230-008"
    assert mpk[0]["intent"] == "value_magnet"
    assert mpk[0]["ebook_confirmed"] is True

    # Missing, empty, and malformed YAML return [] without raising.
    assert clip_keywords.load_unique_clip_keywords(tmp_path / "missing.yaml") == []
    empty = tmp_path / "empty.yaml"
    empty.write_text("", encoding="utf-8")
    assert clip_keywords.load_unique_clip_keywords(empty) == []
    bad = tmp_path / "bad.yaml"
    bad.write_text("unique_clip_keywords: [unclosed", encoding="utf-8")
    assert clip_keywords.load_unique_clip_keywords(bad) == []


def test_comment_reply_prepends_clip_keywords_and_safe_reply_block(tmp_path: Path) -> None:
    base_reg = bl_comment_reply.Registry(
        intents=[bl_comment_reply.Intent("rebate", ("คืนสเปรด", "รีเบต"), "live rule")],
        clips=[],
    )
    bl_reg = bl_comment_reply.apply_channel_extra_keywords(
        bl_comment_reply.Registry(intents=list(base_reg.intents), clips=[]),
        bl_comment_reply.resolve_comment_channel("black_liquidity"),
    )
    assert bl_reg.intents[0].name == "clip/K-20261230-005"
    hit_bl = bl_comment_reply.match_keywords("ตรุษจีน88 รีเบต", bl_reg.intents)
    assert hit_bl is not None and hit_bl[0].name == "clip/K-20261230-005" and hit_bl[1] == "ตรุษจีน88"

    mpk_reg = bl_comment_reply.apply_channel_extra_keywords(
        bl_comment_reply.Registry(intents=list(base_reg.intents), clips=[]),
        bl_comment_reply.resolve_comment_channel("mypasakon"),
    )
    assert mpk_reg.intents[0].name == "clip/K-20261230-008"
    hit_mpk = bl_comment_reply.match_keywords("ทองตรุษจีน", mpk_reg.intents)
    assert hit_mpk is not None and hit_mpk[0].name == "clip/K-20261230-008" and hit_mpk[1] == "ทองตรุษจีน"

    # Bad YAML keeps preset extra_keywords alive.
    bad = tmp_path / "bad.yaml"
    bad.write_text(":::invalid", encoding="utf-8")
    fb_reg = bl_comment_reply.apply_channel_extra_keywords(
        bl_comment_reply.Registry(intents=list(base_reg.intents), clips=[]),
        bl_comment_reply.resolve_comment_channel("mypasakon"),
        keywords_yaml=bad,
    )
    assert bl_comment_reply.match_keywords("ชีททอง1", fb_reg.intents) is not None

    # Public comment block for ทองตรุษจีน has zero URLs, %, $, or partner codes.
    md = (ROOT / "config" / "mpk-comment-inbox-replies.md").read_text(encoding="utf-8")
    blocks = bl_comment_reply.parse_inbox_blocks(md)
    cny_blocks = [b for b in blocks if "ทองตรุษจีน" in b["heading"]]
    assert len(cny_blocks) == 1
    txt = cny_blocks[0]["text"]
    for forbidden in ("http", "www.", ".com", "%", "$", "QPHQ7", "898DY", "111153708", "111155019", "MNVIP30", "MNFUNDS"):
        assert forbidden not in txt


def test_dm_lunar_bl_rebate_and_mpk_ebook_confirmation_gate(tmp_path: Path) -> None:
    # BL: ตรุษจีน88 routes directly to live rebate flow.
    dec_bl = bl_lunar.plan_lunar_turn(
        [{"direction": "in", "text": "ตรุษจีน88"}],
        channel_slug="black_liquidity",
    )
    assert dec_bl.facts["intent"] == "rebate"
    assert dec_bl.action == "reply"
    assert "http" not in dec_bl.reply_text and ".com" not in dec_bl.reply_text

    # Unconfirmed YAML fixture must NOT trigger E-Book handoff.
    unconfirmed_yaml = _write_mpk_yaml(tmp_path, ebook_confirmed=False)
    assert bl_lunar._mpk_sheet_gold1_decision("mypasakon", "ทองตรุษจีน", clip_keywords_path=unconfirmed_yaml) is None

    # Live config (CMO confirmed yes): whole ทองตรุษจีน triggers 2-bubble @mooniex handoff with zero raw URLs/codes.
    dec_mpk = bl_lunar._mpk_sheet_gold1_decision("mypasakon", "ทองตรุษจีน")
    assert dec_mpk is not None
    assert dec_mpk.stage == "mpk_sheet_gold1_handoff"
    assert dec_mpk.intent == "value_magnet"
    assert dec_mpk.bubbles[1] == "@mooniex"
    assert "ทองตรุษจีน" in dec_mpk.bubbles[0]
    assert obf.check_outbound_facts("mypasakon", dec_mpk.bubbles, customer_text="ทองตรุษจีน")["ok"] is True

    # Longer message with slip/rebate does NOT trigger whole-only E-Book handoff.
    assert bl_lunar._mpk_sheet_gold1_decision(
        "mypasakon",
        "ทองตรุษจีน สลิปโอนไม่เข้า ขอเช็กรีเบตย้อนหลังครับ",
    ) is None


def test_care_runner_and_lead_magnet_bind_respect_confirmation_and_whole_only(tmp_path: Path) -> None:
    # Unconfirmed YAML fixture must NOT trigger E-Book PDF delivery or lead-magnet resolution.
    unconfirmed_yaml = _write_mpk_yaml(tmp_path, ebook_confirmed=False)
    assert care_runner._resolve_mpk_ebook_trigger("ทองตรุษจีน", clip_keywords_path=unconfirmed_yaml) is None
    assert lmb.resolve_binding("mypasakon", "ทองตรุษจีน", clip_keywords_path=unconfirmed_yaml) is None

    # ชีททอง1 still resolves cleanly via config/lead-magnets.yaml.
    sg1 = care_runner._resolve_mpk_ebook_trigger("ชีททอง1")
    assert sg1 is not None and sg1["pdf_url"] == care_runner.MPK_SHEET_GOLD1_PDF_URL

    # Live config (CMO confirmed ebook_confirmed=true): whole ทองตรุษจีน resolves the same E-Book binding & URL.
    binding = lmb.resolve_binding("mypasakon", "ทองตรุษจีน")
    assert binding is not None and binding["drive_file_id"] == "1ioOTJUXGZWfKJVc1RDdmacuQd8S81IsZ"

    hit = care_runner._resolve_mpk_ebook_trigger("ทองตรุษจีน")
    assert hit is not None and hit["keyword"] == "ทองตรุษจีน" and hit["clip_id"] == "K-20261230-008"
    assert hit["pdf_url"] == care_runner.MPK_SHEET_GOLD1_PDF_URL

    # Longer message about a slip or missing rebate must NOT match whole-only clip keyword.
    assert care_runner._resolve_mpk_ebook_trigger(
        "ทองตรุษจีน สลิปไม่เข้าครับ ขอเช็กรีเบตย้อนหลัง",
    ) is None


def test_rebate_leads_exporter_attributes_both_clip_keywords() -> None:
    cfg = rle.load_keywords_config(ROOT / "config" / "tiktok-keywords.yaml")
    m_bl = rle.match_keyword("ตรุษจีน88 คืนสเปรด", cfg)
    assert m_bl is not None
    assert m_bl["channel"] == "black_liquidity"
    assert m_bl["clip_id"] == "K-20261230-005"
    assert m_bl["attribution_type"] == "exact_unique_clip_keyword"

    m_mpk = rle.match_keyword("ทองตรุษจีน", cfg)
    assert m_mpk is not None
    assert m_mpk["channel"] == "mypasakon"
    assert m_mpk["clip_id"] == "K-20261230-008"
    assert m_mpk["attribution_type"] == "exact_unique_clip_keyword"
