"""The DM bot reads a misspelt clip keyword the way the comment bot does (CMO letter 2027-01-01), and nobody guesses
what a bare number means (CEO 2027-01-01, Q-20270101-0135-9e7d)."""
from __future__ import annotations

import pytest
import yaml

from lib.clip_keywords import match_clip_dm_reply
from lib.thai_fuzzy import keyword_edits
from tools import bl_comment_reply as m
from tools.bl_dm.lunar import plan_lunar_turn


@pytest.fixture()
def cfg(tmp_path):
    p = tmp_path / "kw.yaml"
    p.write_text(yaml.safe_dump({"unique_clip_keywords": [
        {"channel": "mypasakon", "clip_id": "a", "keyword": "อินดี้01", "dm_reply": ["หนึ่ง"],
         "fuzzy_aliases": ["อินดิเคเตอร์", "สนใจ"]},
        {"channel": "mypasakon", "clip_id": "b", "keyword": "เสี่ยง02", "dm_reply": ["สอง"], "fuzzy_aliases": ["สนใจ"]},
        {"channel": "black_liquidity", "clip_id": "c", "keyword": "สเปรด01", "dm_reply": ["สาม"]},
    ]}, allow_unicode=True), encoding="utf-8")
    return p


@pytest.mark.parametrize("channel,text,want", [
    ("mypasakon", "อินดี้1", "อินดี้01"),
    ("mypasakon", "ขออินดี้ 1 ครับ", "อินดี้01"),
    ("mypasakon", "ขออินดิเคเตอร์ในคลิปหน่อยครับ", "อินดี้01"),      # a listed alias
    ("mypasakon", "อินดี้02", None),                                  # another number is another clip
    ("mypasakon", "สนใจครับ", None),                                  # fits two clips: nobody guesses
    ("black_liquidity", "เสปรด01", "สเปรด01"),
    ("black_liquidity", "สเปรต01", "สเปรด01"),
    ("black_liquidity", "สเปรด 0.1", None),
    ("black_liquidity", "สเปรด 1 จุด", None),                         # a question about one point
    ("black_liquidity", "อินดี้01", None),                            # the other channel's keyword
])
def test_dm_keyword(cfg, channel, text, want):
    hit = match_clip_dm_reply(text, channel=channel, config_path=cfg)
    assert (hit and hit["keyword"]) == want


@pytest.mark.parametrize("text,keyword,hit", [
    ("อินดี้1", "อินดี้01", True), ("เช็คโบรก02", "เช็กโบรก02", True), ("รีเบท03", "รีเบต03", True),
    ("อินดี้02", "อินดี้01", False), ("คืนสเปรด05", "คืนสเปรด04", False), ("คืนสเปรดดดด", "คืนสเปรด", True),
])
def test_the_number_is_strict_and_the_letters_are_not(text, keyword, hit):
    assert (keyword_edits(text, keyword) is not None) is hit


def _classify(text):
    return m.classify(m.Comment(comment_id="c", author="viewer", text=text), reg=m.Registry(), clip=None)


@pytest.mark.parametrize("text", ["7000000000000000001", "12345678", "081-234-5678", "1 🙏"])
def test_a_bare_number_comment_is_skipped(text):
    d = _classify(text)
    assert (d.category, d.reason, d.unsure) == ("skipped", "bare_number", False)


@pytest.mark.parametrize("text", ["555", "5555555", "พอร์ต 12345678 ใช้ได้ไหม"])
def test_laughter_and_sentences_are_not_bare_numbers(text):
    assert _classify(text).category == "general"


def test_an_unknown_long_number_in_a_dm_goes_to_a_person():
    turns = [{"side": "peer", "text": "สนใจรีเบต Exness พอร์ต 12345678"}, {"side": "self", "text": "รับทราบครับ"},
             {"side": "peer", "text": "7000000000000000001"}]
    d = plan_lunar_turn(turns, mt5_verifier=lambda *_: True)
    assert (d.action, d.reason, d.reply_text) == ("needs_human", "unknown_long_number", "")


@pytest.mark.parametrize("channel,text,keyword", [
    ("mypasakon", "อินดี้", "อินดี้01"), ("mypasakon", "ขออินดิเคเตอร์ครับ", "อินดี้01"),
    ("black_liquidity", "สเปรต01", "สเปรด01"), ("mypasakon", "เช็คจุดw1", "เช็กจุดW1"),
])
def test_live_aliases_reach_their_own_clip(channel, text, keyword):
    assert match_clip_dm_reply(text, channel=channel)["keyword"] == keyword


@pytest.mark.parametrize("channel,text", [
    ("black_liquidity", "สเปรดเท่าไหร่"), ("black_liquidity", "ถอนเงินยังไง"), ("black_liquidity", "อินดี้01"),
    ("mypasakon", "ดี"),
])
def test_ordinary_words_and_other_channels_do_not_match(channel, text):
    assert match_clip_dm_reply(text, channel=channel) is None
