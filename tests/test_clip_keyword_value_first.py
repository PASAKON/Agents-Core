"""#180: a clip keyword gets the promised value first, and a bad keyword config is never silent."""
from __future__ import annotations

import copy
from pathlib import Path
import sys

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from lib import clip_keywords  # noqa: E402
from tools import care_runner  # noqa: E402
from tools.bl_dm import lunar  # noqa: E402

CONFIG = yaml.safe_load(clip_keywords.DEFAULT_KEYWORDS_YAML.read_text(encoding="utf-8"))
WAVE1 = [e["keyword"] for e in CONFIG["unique_clip_keywords"] if e["route"] == "mpk_wave1_stack"]


def _in(text: str) -> dict:
    return {"direction": "in", "text": text, "is_text": True}


def _out(text: str) -> dict:
    return {"direction": "out", "text": text, "is_text": True}


def _plan(*messages: dict, channel: str) -> lunar.LunarDecision:
    return lunar.plan_lunar_turn(list(messages), channel_slug=channel, facts_mode="enforce")


def test_repo_config_has_no_problem(capsys) -> None:
    assert clip_keywords.config_problems(CONFIG) == []
    assert clip_keywords.main([]) == 0
    assert "OK" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("change", "needle"),
    [
        ({"route": "mpk_wave_typo"}, "unknown route"),
        ({"intent": "rebat"}, "unknown intent"),
        ({"dm_reply": ["ดูที่ mooniex.com ครับ"]}, "link or a domain"),
        ({"dm_reply": ["บรรทัดหนึ่ง\nบรรทัดสอง"]}, "line break"),
        ({"keyword": "ตรุษจีน 88"}, "listed twice"),
    ],
)
def test_bad_value_is_reported_and_bots_keep_running(tmp_path, caplog, capsys, change, needle) -> None:
    data = copy.deepcopy(CONFIG)
    row = next(e for e in data["unique_clip_keywords"] if e["keyword"] == "รีเบต31")
    row.update(change)
    path = tmp_path / "kw.yaml"
    path.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")
    entries = clip_keywords.load_unique_clip_keywords(path, channel="black_liquidity")
    assert len(entries) == sum(e["channel"] == "black_liquidity" for e in data["unique_clip_keywords"])
    assert needle in caplog.text
    assert clip_keywords.main([str(path)]) == 1
    assert needle in capsys.readouterr().out


def test_spread01_teaches_first_and_asks_the_broker_last() -> None:
    d = _plan(_in("สเปรด01"), channel="black_liquidity")
    assert (d.action, d.stage, d.intent) == ("reply", "clip_keyword_value_first", "rebate")
    assert len(d.bubbles) == 3
    assert "Ask Price Line" in d.bubbles[0]
    assert "0.1 ล็อต สเปรด 0.20 = 2 ดอลลาร์" in d.bubbles[1]
    assert "โบรกไหน" not in "".join(d.bubbles[:2]) and "โบรกไหน" in d.bubbles[2]


def test_w1_lists_the_three_leaks_first_and_asks_the_broker_last() -> None:
    d = _plan(_in("แฉW1"), channel="black_liquidity")
    assert (d.action, d.stage, d.intent) == ("reply", "clip_keyword_value_first", "rebate")
    assert len(d.bubbles) == 4
    for i, topic in enumerate(("1. สเปรด", "2. ค่าธรรมเนียมกับ Swap", "3. สิทธิ์คืนค่าสเปรด")):
        assert topic in d.bubbles[i]
    assert "โบรกไหน" not in "".join(d.bubbles[:3]) and "โบรกไหน" in d.bubbles[3]
    nxt = _plan(_in("แฉW1"), *[_out(b) for b in d.bubbles], _in("ใช้ XM ครับ"), channel="black_liquidity")
    assert nxt.action == "reply" and nxt.stage != "clip_keyword_value_first" and nxt.broker == "xm"


@pytest.mark.parametrize("keyword", WAVE1)
def test_every_wave1_keyword_gets_the_value_text(keyword: str) -> None:
    d = _plan(_in(f"สวัสดีครับ {keyword}"), channel="mypasakon")
    assert (d.action, d.stage, d.intent) == ("reply", "clip_keyword_value_first", "value_magnet")
    row = next(e for e in CONFIG["unique_clip_keywords"] if e["keyword"] == keyword)
    teaches = bool(row.get("dm_reply")) and keyword != "อินดี้01"
    # A clip with its own lesson teaches first and offers the E-Book last (CMO + COS, 1 Jan 2027).
    offer = d.bubbles[-1] if teaches else d.bubbles[0]
    assert keyword in offer and "อีบุ๊ก" in offer
    assert ("อีบุ๊ก" in d.bubbles[0]) != teaches
    # Only the indicator clip promises the indicators (CMO, 1 Jan 2027).
    assert ("MoonRush" in d.reply_text) == (keyword == "อินดี้01")
    assert ("เทรดครบ 0.01 ล็อต" in d.reply_text) == (keyword == "อินดี้01")
    assert len(d.bubbles) == len(row.get("dm_reply") or CONFIG["route_dm_replies"]["mpk_wave1_stack"])
    assert "@mooniex" in d.bubbles[-1]
    assert "@484hmkqs" not in d.reply_text and ".com" not in d.reply_text
    # The text sends them to LINE, so LINE must know the same word.
    assert care_runner._resolve_mpk_ebook_trigger(keyword)["keyword"] == keyword


def test_value_text_is_sent_once_per_chat() -> None:
    first = _plan(_in("อินดี้01"), channel="mypasakon")
    again = _plan(_in("อินดี้01"), *[_out(b) for b in first.bubbles], _in("อินดี้01"), channel="mypasakon")
    assert again.stage == "mpk_sheet_gold1_handoff"
    for keyword in ("อินดี้01", "เช็กจุดW1"):
        sent = _plan(_in(keyword), channel="mypasakon").bubbles
        ebook = _plan(_in(keyword), *[_out(b) for b in sent], _in("ขอแค่อีบุ๊กครับ"), channel="mypasakon")
        assert ebook.stage == "mpk_sheet_gold1_handoff"
    spread = _plan(_in("สเปรด01"), channel="black_liquidity")
    nxt = _plan(_in("สเปรด01"), *[_out(b) for b in spread.bubbles], _in("ใช้ XM ครับ"), channel="black_liquidity")
    assert nxt.action == "reply" and nxt.stage != "clip_keyword_value_first" and nxt.broker == "xm"


@pytest.mark.parametrize(
    "text",
    [
        "สเปรด 0.1",
        "สเปรด012",
        "เห็นคลิปสเปรด01 แล้วครับ แต่พอร์ตผมถอนเงินไม่ได้มาสามวันแล้ว ช่วยดูให้หน่อย",
    ],
)
def test_other_text_goes_to_the_normal_planner(text: str) -> None:
    assert clip_keywords.match_clip_dm_reply(text, channel="black_liquidity") is None


def test_keywords_do_not_cross_channels() -> None:
    assert clip_keywords.match_clip_dm_reply("สเปรด01", channel="mypasakon") is None
    assert clip_keywords.match_clip_dm_reply("อินดี้01", channel="black_liquidity") is None
