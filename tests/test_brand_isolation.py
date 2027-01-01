"""One channel's name never leaves another channel (CEO 2027-01-01, Q-20270101-0135-8467)."""
import random

import pytest

from lib.brand_isolation import brand_leaks
from tools import bl_comment_reply as bcr
from tools.bl_dm import offense
from tools.bl_dm.browser import BlDmBrowser, DmRefused
from tools.bl_dm.channel import CHANNELS
from tools.bl_line_oa.browser import BlLineOaBrowser, LineOaRefused

LEAKED_31_DEC = "หรือแอดไลน์ไอดี @mooniex ส่งรูปให้แอดมินช่อง Black Liquidity เช็กต่อได้ทันทีครับ"


@pytest.mark.parametrize("slug,text", [
    ("mypasakon", LEAKED_31_DEC),
    ("mpk_tiktok_dm", "ทัก @484hmkqs ได้เลยครับ"),
    ("mypasakon", "BLACK\u200b LIQUIDITY"),
    ("mypasakon", "ｂｌａｃｋ＿ｌｉｑｕｉｄｉｔｙ"),
    ("mypasakon", "โค้ด 898DY ครับ"),
    ("black_liquidity", "ทักไลน์ @mooniex ครับ"),
    ("black_liquidity", "จากช่อง MyPasakon ครับ"),
    ("bl", "โค้ด QPHQ7 ครับ"),
    ("", "Black Liquidity"),
    ("new_channel", "@mooniex"),
])
def test_another_channels_identity_is_found(slug, text):
    assert brand_leaks(slug, text)


@pytest.mark.parametrize("slug,text", [
    ("mypasakon", "ทักไลน์ไอดี @mooniex พิมพ์ ชีททอง1 ครับ"),
    ("black_liquidity", "แอดมินช่อง Black Liquidity ครับ ทัก @484hmkqs"),
    ("black_liquidity", "ลิงก์ mooniex.com/c/@black_liquidity หน้าโปรไฟล์ครับ"),
    ("@mypasakon", "ตอนนี้เทรดกับโบรกเกอร์ไหนอยู่ครับ"),
])
def test_a_channel_may_use_its_own_identity(slug, text):
    assert brand_leaks(slug, text) == []


def _dm(slug, tmp_path):
    b = BlDmBrowser.__new__(BlDmBrowser)
    b.channel, b.dry_run, b.state_dir, b.env, b.send_clicked = CHANNELS[slug], True, tmp_path, {}, False
    return b                       # no page: reaching the browser would raise AttributeError, not DmRefused


@pytest.mark.parametrize("call", [
    lambda b: b.send_dm("someone", [LEAKED_31_DEC]),
    lambda b: b.reply_conversation("c1", ["สวัสดีครับ", LEAKED_31_DEC]),
    lambda b: b.send_offense_dm("someone", LEAKED_31_DEC),
    lambda b: b._type_and_send_parts(None, [LEAKED_31_DEC]),
])
def test_every_dm_sender_refuses_before_touching_the_page(call, tmp_path):
    with pytest.raises(DmRefused) as e:
        call(_dm("mypasakon", tmp_path))
    assert e.value.kind == "brand_leak"


def test_black_liquidity_line_oa_sender_refuses():
    b = BlLineOaBrowser.__new__(BlLineOaBrowser)
    b.dry_run = True
    with pytest.raises(LineOaRefused) as e:
        b.send_bubbles("x", ["ทัก @mooniex ครับ"])
    assert e.value.kind == "brand_leak"


@pytest.mark.parametrize("slug", sorted(CHANNELS))
def test_every_opener_a_channel_can_draw_is_its_own(slug, monkeypatch):
    for intent in offense.OFFENSE_OPENER_POOL_BY_INTENT:
        for seed in range(40):
            text, _ = offense.generate_offense_opener(
                intent=intent, comment_text="สนใจครับ", use_llm=False, rng=random.Random(seed), channel_slug=slug)
            assert brand_leaks(slug, text) == []


def test_shared_comment_dm_openers_name_no_channel():
    assert brand_leaks("", bcr.DM_OPENERS) == []
