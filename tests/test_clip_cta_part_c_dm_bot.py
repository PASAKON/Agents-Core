"""Tests for #1464 Part C: DM bot clip resolution and Rules 1-4 on both channels.

100% synthetic handles, video IDs, comment ledgers, and keyword YAML (zero real PII; tracked YAML untouched).
"""
from __future__ import annotations

import json
from pathlib import Path
import sqlite3
import sys

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from lib import clip_keywords as ck  # noqa: E402
from tools.bl_dm import browser as dm_browser  # noqa: E402
from tools.bl_dm import channel as dm_channel  # noqa: E402
from tools.bl_dm import cli as dm_cli  # noqa: E402
from tools.bl_dm import lunar as dm_lunar  # noqa: E402
from tools.bl_dm.ledger import DMLedger  # noqa: E402

_VID_BL_1 = "7400000000000001001"
_VID_BL_2 = "7400000000000001002"
_VID_MPK_1 = "7400000000000002001"
_VID_MPK_2 = "7400000000000002002"


def _write_fixtures(tmp_path: Path) -> tuple[Path, Path, Path, Path]:
    kw_yaml = tmp_path / "tiktok-keywords.yaml"
    cfg = {
        "unique_clip_keywords": [
            {
                "channel": "black_liquidity",
                "clip_id": "bl_ep1",
                "video_id": None,
                "arm": "a",
                "keyword": "ตรุษจีน88",
                "intent": "rebate",
                "fuzzy_aliases": ["BL88"],
                "generic_words": ["อินดี้", "สเปรด"],
                "topic": "เช็กสเปรดและสิทธิ์คืนค่าสเปรด",
                "cta": "พิมพ์ ตรุษจีน88",
                "expected_inputs": ["keyword"],
                "dm_reply": ["บับเบิล BL1 หนึ่ง", "บับเบิล BL1 สอง"],
                "enabled": True,
            },
            {
                "channel": "black_liquidity",
                "clip_id": "bl_ep2",
                "video_id": None,
                "arm": "b",
                "keyword": "แฉW1",
                "intent": "rebate",
                "fuzzy_aliases": [],
                "generic_words": ["สนใจ"],
                "topic": "3 จุดต้นทุนรั่ว",
                "cta": "พิมพ์ แฉW1",
                "expected_inputs": ["keyword"],
                "dm_reply": ["บับเบิล BL2"],
                "enabled": True,
            },
            {
                "channel": "mypasakon",
                "clip_id": "mpk_ep1",
                "video_id": None,
                "arm": "a",
                "keyword": "ทองตรุษจีน",
                "intent": "value_magnet",
                "fuzzy_aliases": ["ทองจีน"],
                "generic_words": ["อินดี้", "สนใจ"],
                "topic": "จุดพลาดเทรดทอง",
                "cta": "พิมพ์ ทองตรุษจีน",
                "expected_inputs": ["keyword"],
                "dm_reply": ["บับเบิล MPK1"],
                "enabled": True,
            },
            {
                "channel": "mypasakon",
                "clip_id": "mpk_ep2",
                "video_id": None,
                "arm": "b",
                "keyword": "เช็กกราฟ99",
                "intent": "rebate",
                "fuzzy_aliases": [],
                "generic_words": ["สเปรด"],
                "topic": "เช็กกราฟทองก่อนเข้าไม้",
                "cta": "พิมพ์ เช็กกราฟ99",
                "expected_inputs": ["keyword"],
                "dm_reply": ["บับเบิล MPK2"],
                "enabled": True,
            },
        ]
    }
    kw_yaml.write_text(yaml.safe_dump(cfg, allow_unicode=True), encoding="utf-8")

    vid_map = tmp_path / "clip-video-ids.json"
    vid_map.write_text(
        json.dumps(
            {
                "by_video_id": {
                    _VID_BL_1: {"channel": "black_liquidity", "clip_id": "bl_ep1", "keyword": "ตรุษจีน88"},
                    _VID_BL_2: {"channel": "black_liquidity", "clip_id": "bl_ep2", "keyword": "แฉW1"},
                    _VID_MPK_1: {"channel": "mypasakon", "clip_id": "mpk_ep1", "keyword": "ทองตรุษจีน"},
                    _VID_MPK_2: {"channel": "mypasakon", "clip_id": "mpk_ep2", "keyword": "เช็กกราฟ99"},
                },
                "conflicts": [],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    bl_ledger = tmp_path / "bl_comments.sqlite3"
    con_bl = sqlite3.connect(bl_ledger)
    con_bl.execute("CREATE TABLE actions (id INTEGER PRIMARY KEY, account TEXT, subject TEXT, context TEXT)")
    con_bl.execute("INSERT INTO actions (account, subject, context) VALUES ('black_liquidity', 'cmt_bl_1', ?)", (_VID_BL_1,))
    con_bl.execute("INSERT INTO actions (account, subject, context) VALUES ('mypasakon', 'cmt_cross', ?)", (_VID_MPK_1,))
    con_bl.commit()
    con_bl.close()

    mpk_ledger = tmp_path / "mpk_comments.sqlite3"
    con_mpk = sqlite3.connect(mpk_ledger)
    con_mpk.execute("CREATE TABLE actions (id INTEGER PRIMARY KEY, account TEXT, subject TEXT, context TEXT)")
    con_mpk.execute("INSERT INTO actions (account, subject, context) VALUES ('mypasakon', 'cmt_mpk_1', ?)", (_VID_MPK_1,))
    con_mpk.execute("INSERT INTO actions (account, subject, context) VALUES ('black_liquidity', 'cmt_cross_bl', ?)", (_VID_BL_1,))
    con_mpk.commit()
    con_mpk.close()

    return kw_yaml, vid_map, bl_ledger, mpk_ledger


@pytest.mark.parametrize(
    ("channel_slug", "other_vid", "own_vid", "full_kw", "expected_full_first", "generic_word", "typo_word", "expected_r2_first"),
    [
        ("black_liquidity", _VID_BL_2, _VID_BL_1, "ตรุษจีน88", "บับเบิล BL1 หนึ่ง", "อินดี้", "ตรุษจิน88", "บับเบิล BL1 หนึ่ง"),
        ("mypasakon", _VID_MPK_2, _VID_MPK_1, "ทองตรุษจีน", "บับเบิล MPK1", "สนใจ", "ทองตฤษจีน", "บับเบิล MPK1"),
    ],
)
def test_all_four_rules_both_channels(
    tmp_path: Path,
    channel_slug: str,
    other_vid: str,
    own_vid: str,
    full_kw: str,
    expected_full_first: str,
    generic_word: str,
    typo_word: str,
    expected_r2_first: str,
) -> None:
    kw_yaml, vid_map, _bl_led, _mpk_led = _write_fixtures(tmp_path)

    # Rule 1: full keyword gets that keyword's dm_reply even under a DIFFERENT clip.
    d1 = dm_lunar.plan_lunar_turn(
        [{"direction": "in", "text": full_kw}],
        channel_slug=channel_slug,
        clip_video_id=other_vid,
        clip_video_ids_path=vid_map,
        clip_keywords_path=kw_yaml,
    )
    assert d1.action == "reply" and d1.bubbles[0] == expected_full_first

    # Rule 2: general word AND misspelling under a known same-channel clip get that clip's dm_reply.
    d2_gen = dm_lunar.plan_lunar_turn(
        [{"direction": "in", "text": generic_word}],
        channel_slug=channel_slug,
        clip_video_id=own_vid,
        clip_video_ids_path=vid_map,
        clip_keywords_path=kw_yaml,
    )
    assert d2_gen.action == "reply" and d2_gen.bubbles[0] == expected_r2_first
    assert d2_gen.facts.get("rule") == 2

    d2_typo = dm_lunar.plan_lunar_turn(
        [{"direction": "in", "text": typo_word}],
        channel_slug=channel_slug,
        clip_video_id=own_vid,
        clip_video_ids_path=vid_map,
        clip_keywords_path=kw_yaml,
    )
    assert d2_typo.action == "reply" and d2_typo.bubbles[0] == expected_r2_first
    assert d2_typo.stage in ("clip_keyword_value_first", "clip_context_cta_reply")

    # Rule 3: generic word with NO known clip asks ONE short question, never loops on repeat.
    d3_first = dm_lunar.plan_lunar_turn(
        [{"direction": "in", "text": "สนใจครับ"}],
        channel_slug=channel_slug,
        clip_video_id="",
        clip_video_ids_path=vid_map,
        clip_keywords_path=kw_yaml,
    )
    assert d3_first.action == "reply" and d3_first.stage == "clip_context_ask_once"
    assert d3_first.facts.get("rule") == 3

    d3_second = dm_lunar.plan_lunar_turn(
        [
            {"direction": "in", "text": "สนใจครับ"},
            {"direction": "out", "text": d3_first.reply_text},
            {"direction": "in", "text": "สนใจ"},
        ],
        channel_slug=channel_slug,
        clip_video_id="",
        clip_video_ids_path=vid_map,
        clip_keywords_path=kw_yaml,
    )
    assert d3_second.action == "skip" and d3_second.reason == "rule3_already_asked"

    # Rule 4: non-MT5 bare number with no account prompt -> skip (no reply). Thai laughter "555" is NOT a bare number.
    assert ck.is_bare_number("555") is False
    d4_skip = dm_lunar.plan_lunar_turn(
        [{"direction": "in", "text": "12345"}],
        channel_slug=channel_slug,
        clip_video_id=own_vid,
        clip_video_ids_path=vid_map,
        clip_keywords_path=kw_yaml,
    )
    assert d4_skip.action == "skip" and d4_skip.reason == "bare_number"

    # Valid MT5 ID (8 digits) MUST still reach broker-clarification instead of being dropped!
    d4_mt5_id = dm_lunar.plan_lunar_turn(
        [{"direction": "in", "text": "88776655"}],
        channel_slug=channel_slug,
        clip_video_id=own_vid,
        clip_video_ids_path=vid_map,
        clip_keywords_path=kw_yaml,
    )
    assert d4_mt5_id.stage == "stage4_ask_broker_for_mt5"

    # Bare number AFTER admin asked for MT5 account number MUST NOT be skipped!
    d4_mt5 = dm_lunar.plan_lunar_turn(
        [
            {"direction": "out", "text": "รบกวนส่งเลข MT5 มาเช็กได้เลยครับ"},
            {"direction": "in", "text": "12345"},
        ],
        channel_slug=channel_slug,
        clip_video_id=own_vid,
        clip_video_ids_path=vid_map,
        clip_keywords_path=kw_yaml,
    )
    assert d4_mt5.reason != "bare_number"


def test_cross_channel_clip_isolation_and_cli_resolution_order(tmp_path: Path) -> None:
    kw_yaml, vid_map, bl_ledger, mpk_ledger = _write_fixtures(tmp_path)

    # Cross-channel video_id MUST NOT resolve another channel's row -> falls back to Rule 3 ask-once.
    d_bl_cross = dm_lunar.plan_lunar_turn(
        [{"direction": "in", "text": "สนใจครับ"}],
        channel_slug="black_liquidity",
        clip_video_id=_VID_MPK_1,
        clip_video_ids_path=vid_map,
        clip_keywords_path=kw_yaml,
    )
    assert d_bl_cross.stage == "clip_context_ask_once"

    d_mpk_cross = dm_lunar.plan_lunar_turn(
        [{"direction": "in", "text": "สนใจครับ"}],
        channel_slug="mypasakon",
        clip_video_id=_VID_BL_1,
        clip_video_ids_path=vid_map,
        clip_keywords_path=kw_yaml,
    )
    assert d_mpk_cross.stage == "clip_context_ask_once"

    # Comment ledger lookup enforces account == channel_slug.
    assert dm_cli._lookup_comment_context_video_id("cmt_bl_1", channel_slug="black_liquidity", comment_ledger_path=bl_ledger) == _VID_BL_1
    assert dm_cli._lookup_comment_context_video_id("cmt_cross", channel_slug="black_liquidity", comment_ledger_path=bl_ledger) == ""
    assert dm_cli._lookup_comment_context_video_id("cmt_mpk_1", channel_slug="mypasakon", comment_ledger_path=mpk_ledger) == _VID_MPK_1
    assert dm_cli._lookup_comment_context_video_id("cmt_cross_bl", channel_slug="mypasakon", comment_ledger_path=mpk_ledger) == ""

    # Resolution precedence: shared_video_id in chat beats source_comment_id -> comment ledger context.
    msgs_with_share = [
        dm_browser.DmMessage(direction="in", kind="video", text="", shared_video_id=_VID_BL_2),
        dm_browser.DmMessage(direction="in", kind="text", text="สนใจ"),
    ]
    vid_pref = dm_cli._resolve_dm_clip_video_id(
        msgs_with_share,
        shared_video_match=None,
        source_comment_id="cmt_bl_1",
        channel_slug="black_liquidity",
        comment_ledger_path=bl_ledger,
    )
    assert vid_pref == _VID_BL_2

    # End-to-end inside _handle_opened_defense_thread:
    # source_comment_id -> BL comment ledger context -> _VID_BL_1 -> "อินดี้" triggers Rule 2 BL1 dm_reply.
    class _StubBrowser:
        channel = dm_channel.BLACK_LIQUIDITY_CHANNEL
        dry_run = True

    with DMLedger(tmp_path / "dm_state") as ledger:
        ledger.upsert_conversation("@synth_dm_user", external_id="cid_c1", source_comment_id="cmt_bl_1", stage="dm_first_sent")
        st = dm_browser.ThreadState(
            handle="synth_dm_user",
            exists=True,
            messages=[dm_browser.DmMessage(direction="in", kind="text", text="อินดี้")],
        )
        res = dm_cli._handle_opened_defense_thread(
            st,
            fallback_handle="synth_dm_user",
            conv_id="cid_c1",
            folder="inbox",
            ledger=ledger,
            config={},
            browser=_StubBrowser(),
            private_vars={},
            live=False,
            engine="lunar",
            comment_ledger_path=bl_ledger,
            clip_video_ids_path=vid_map,
            clip_keywords_path=kw_yaml,
        )
        assert res["clip_video_id"] == _VID_BL_1
        assert res["action"] in ("reply", "would_reply")
        assert "บับเบิล BL1 หนึ่ง" in str(res.get("text") or res.get("reply_text") or res.get("parts") or "")
