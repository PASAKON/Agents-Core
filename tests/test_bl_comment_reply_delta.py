# -*- coding: utf-8 -*-
"""Offline unit tests for the 2026-12-18 BL comment overhaul:
1) item.commentCount extraction & reply_id_in_thread empty-list guard (no false readback=not_visible),
2) transient `unsure` retry unlock (mum2391 / TimeoutError / HTTP 4xx-5xx / thread_unreadable) vs policy holds,
3) sub-comment keyword & fuzzy-typo expansion (0 Gemini tokens on general user-to-user chatter),
4) 2-mode `--backfill` + `--delta` clip_watermarks (100% skip & 0 model calls on unchanged clips).
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from tools import bl_comment_reply as m
from tools.desktop_ops.ledger import Ledger, STATUS_RETRY_OK, STATUS_SENT, STATUS_UNSURE

FIX = Path(__file__).parent / "fixtures" / "bl_comment_reply"
ACC = "black_liquidity"


@pytest.fixture(scope="module")
def reg() -> m.Registry:
    return m.parse_registry((FIX / "keywords.md").read_text(encoding="utf-8"))


def test_extract_comments_parses_item_comment_count_and_reply_to_reply_id() -> None:
    assert "✅" not in m._END
    tw = m.TemplateWriter()
    c = m.Comment("ckw", "u", "คืนสเปรด")
    for _ in range(50):
        txt = tw.write("keyword", c, intent="rebate").text
        assert "✅" not in txt and "🚨" not in txt and "👉" not in txt and "💰" not in txt

    raw = [
        {
            "commentId": "c100",
            "text": "คืนสเปรด",
            "replyCount": 2,
            "user": {"uniqueId": "fan1", "nickname": "Fan One"},
            "item": {"itemId": "7719083964400471316", "desc": "EP72", "commentCount": "49"},
            "replies": [
                {
                    "cid": "r101",
                    "text": "คืนสเปรต",
                    "reply_id": "c100",
                    "user": {"unique_id": "suthat99", "nickname": "Suthat"},
                },
                {
                    "cid": "r102",
                    "text": "ทัก inbox มาได้เลยครับ",
                    "reply_id": "c100",
                    "reply_to_reply_id": "r101",
                    "user": {"unique_id": "black_liquidity", "nickname": "Black Liquidity"},
                },
            ],
        }
    ]
    cs = m.extract_comments(raw)
    assert len(cs) == 1
    assert cs[0].item_comment_count == 49
    assert m.clip_total_comment_count(cs) == 49
    assert cs[0].replies[0].comment_id == "r101"
    assert cs[0].replies[1].reply_to_reply_id == "r101"


def test_transient_unsure_unlocked_while_policy_hold_stays_blocked(tmp_path: Path, reg: m.Registry) -> None:
    led = Ledger(tmp_path / "ledger.sqlite3")
    clip = m.match_clip("โบรกสายมืด กินเงิน 2 ต่อ", reg)

    # 1. Transient unsure (like mum2391 verify_failed:TimeoutError)
    assert led.begin(ACC, "c_mum", "reply", text="draft", author="mum2391", context="7719083964400471316")
    led.mark(ACC, "c_mum", "reply", STATUS_UNSURE, "verify_failed:TimeoutError")
    led.record_skip(ACC, "c_mum", "already_in_ledger:unsure", author="mum2391", context="7719083964400471316")

    # 2. Transient Gemini HTTP error stored on skip row
    led.record_skip(
        ACC,
        "c_http",
        "model_unsure: gemini_unavailable:gemini http 503",
        author="trader_b",
        context="7719083964400471316",
        status=STATUS_UNSURE,
    )

    # 3. Permanent policy hold (scam_accusation) must NEVER be unlocked
    assert led.begin(ACC, "c_scam", "reply", text="", author="angry_u", context="7719083964400471316")
    led.mark(ACC, "c_scam", "reply", STATUS_UNSURE, "scam_accusation")

    # Dry-run classify sees transient unsure as eligible (without mutating SQLite)
    d_mum = m.classify(
        m.Comment("c_mum", "mum2391", "คืนสเปรด"),
        reg=reg,
        clip=clip,
        ledger=led,
        account=ACC,
        context="7719083964400471316",
    )
    assert d_mum.category == "keyword"

    # If answered by hand on TikTok meanwhile, creator_replied wins and skips as already_answered
    d_mum_answered = m.classify(
        m.Comment(
            "c_mum",
            "mum2391",
            "คืนสเปรด",
            replies=[m.Comment("r_hand", "black_liquidity", "ทัก inbox ครับ", is_ours=True)],
        ),
        reg=reg,
        clip=clip,
        ledger=led,
        account=ACC,
        context="7719083964400471316",
    )
    assert (d_mum_answered.category, d_mum_answered.reason) == ("skipped", "already_answered")

    # Policy hold stays blocked in classify
    d_scam = m.classify(
        m.Comment("c_scam", "angry_u", "คืนสเปรด"),
        reg=reg,
        clip=clip,
        ledger=led,
        account=ACC,
        context="7719083964400471316",
    )
    assert d_scam.category == "skipped" and d_scam.reason == "already_in_ledger:unsure"

    # Live unlock transitions c_mum -> retry_ok (so begin() succeeds) and leaves c_scam at unsure
    unlocked = m.reopen_transient_unsure(led, ACC)
    assert unlocked == 2
    assert (led.get(ACC, "c_mum", "reply") or {})["status"] == STATUS_RETRY_OK
    assert led.get(ACC, "c_mum", "skip") is None
    assert (led.get(ACC, "c_scam", "reply") or {})["status"] == STATUS_UNSURE
    assert led.begin(ACC, "c_mum", "reply", text="new reply", author="mum2391", context="7719083964400471316") is True


def test_subcomments_only_expand_keywords_and_typos_with_zero_general_chatter(reg: m.Registry) -> None:
    clip = m.match_clip("โบรกสายมืด กินเงิน 2 ต่อ", reg)
    intents = m.intents_in_scope(reg, clip, frozenset(), live=False)
    parent = m.Comment(
        "p1",
        "p.sone9999",
        "Exness มีคืน space ด้วยหรอครับ",
        item_id="7719083964400471316",
        item_desc="EP72",
        reply_count=4,
        replies=[
            m.Comment("r_chat1", "fan_a", "จริงครับ เห็นด้วยเลย 555", parent_id="p1"),
            m.Comment("r_kw_typo", "suthat", "คืนสเปรต", parent_id="p1", author_name="Suthat"),
            m.Comment("r_kw_answered", "somchai", "คืนสเปด", parent_id="p1", author_name="Somchai"),
            m.Comment(
                "r_our_ans",
                "black_liquidity",
                "@somchai ทัก inbox มาได้เลยครับ",
                parent_id="p1",
                is_ours=True,
                reply_to_reply_id="r_kw_answered",
            ),
        ],
    )
    expanded = m.expand_keyword_subcomments([parent], intents)
    # Only parent + the 2 keyword-typo subcomments are included; r_chat1 and r_our_ans are excluded
    assert [c.comment_id for c in expanded] == ["p1", "r_kw_typo", "r_kw_answered"]

    decs = [m.classify(c, reg=reg, clip=clip) for c in expanded]
    by_id = {d.comment.comment_id: d for d in decs}
    assert by_id["r_kw_typo"].category == "keyword"
    assert (by_id["r_kw_answered"].category, by_id["r_kw_answered"].reason) == ("skipped", "already_answered")


def test_reply_id_in_thread_does_not_claim_not_visible_when_reply_list_empty() -> None:
    d = m.StudioDriver.__new__(m.StudioDriver)

    # Case 1: commentsV2 still shows replyCount=0 right after publish -> replies=[] and replies_loaded=True
    d.read_thread = lambda cid, parent_id="": m.Comment("c1", "fan", "คืนสเปรด", reply_count=0, replies=[], replies_loaded=True)
    assert d.reply_id_in_thread("c1", "7720350804851753736") is None

    # Case 2: reply list WAS loaded with real replies, and our id is absent -> False
    d.read_thread = lambda cid, parent_id="": m.Comment(
        "c1",
        "fan",
        "คืนสเปรด",
        reply_count=1,
        replies=[m.Comment("7720000000000000001", "other_fan", "hi", parent_id="c1")],
        replies_loaded=True,
    )
    assert d.reply_id_in_thread("c1", "7720350804851753736") is False
    assert d.reply_id_in_thread("c1", "7720000000000000001") is True


def test_read_thread_returns_nested_subcomment_from_parent_replies() -> None:
    d = m.StudioDriver.__new__(m.StudioDriver)
    d._clip_title = ""
    d._clip_item_id = ""
    d.open_comments = lambda *a, **k: None
    d._guard_page = lambda: None
    sub = m.Comment("sub_99", "suthat", "คืนสเปรต", parent_id="top_1")
    top = m.Comment("top_1", "p.sone9999", "คำถาม", reply_count=1, replies=[sub], replies_loaded=True)
    seen_stop: list[str] = []

    def fake_list(want=None, *, max_pages=12, stop_at=""):
        seen_stop.append(stop_at)
        assert want is not None and want(top) is True
        return [top]

    d.list_comments = fake_list
    got = d.read_thread("sub_99", parent_id="top_1")
    assert got is sub
    assert seen_stop == ["top_1"]


def test_delta_mode_skips_unchanged_clips_with_zero_gemini_calls_and_processes_dirty_clip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    (state_dir / "LIVE_APPROVED").write_text("Q-20261216-0107-8088\n", encoding="utf-8")
    monkeypatch.setenv("BL_COMMENT_REPLY_LIVE", "1")
    monkeypatch.setenv("GEMINI_API_KEY", "fake-gemini-key-never-printed")

    gemini_calls: list[str] = []

    def fake_gemini_post(url: str, headers: dict, body: dict, timeout: float = 60.0) -> dict:
        payload = json.loads(body["contents"][0]["parts"][0]["text"])
        gemini_calls.append(payload["comment"])
        reply_map = {
            "โรตีดีว่ะ🔥": "สายเทรดเข้าใจฟีลนี้เลยครับ คุมระยะกราฟดีๆ อยู่รอดยาวครับ 🔥",
            "คลิปนี้เปิดตาสว่างเลย": "มุมนี้สำคัญมากครับ อ่านโครงสร้างต้นทุนให้ออกก่อนออกไม้ช่วยพอร์ตได้จริงครับ",
        }
        return {
            "candidates": [
                {
                    "content": {
                        "parts": [
                            {
                                "text": json.dumps(
                                    {
                                        "analysis": "general praise",
                                        "action": "reply",
                                        "reply": reply_map.get(payload["comment"], "เห็นด้วยครับ วางแผนก่อนออกไม้เสมอครับ"),
                                    },
                                    ensure_ascii=False,
                                )
                            }
                        ]
                    }
                }
            ],
            "usageMetadata": {"promptTokenCount": 120, "candidatesTokenCount": 35},
        }

    monkeypatch.setattr(m, "_http_post_gemini_json", fake_gemini_post)

    # Initial comments across 2 clips: clip A (commentCount=2), clip B (commentCount=1)
    clip_a_comments = [
        m.Comment("ca1", "user_kw", "คืนสเปรด", liked=False, item_id="7719083964400471316", item_desc="EP72", item_comment_count=2),
        m.Comment("ca2", "user_gen", "โรตีดีว่ะ🔥", liked=False, item_id="7719083964400471316", item_desc="EP72", item_comment_count=2),
    ]
    clip_b_comments = [
        m.Comment("cb1", "user_b1", "คืนสเปรต", liked=False, item_id="7720301193716616468", item_desc="EP74", item_comment_count=1),
    ]
    live_feed: list[m.Comment] = [*clip_a_comments, *clip_b_comments]
    posted: list[tuple[str, str]] = []

    class FakeStudio:
        def __init__(self, *a, **k):
            self.last_submit = {
                "mechanism": "dispatch",
                "attempts": 1,
                "attempt_paths": [m.PUBLISH_PATH],
                "publish": {
                    "path": m.PUBLISH_PATH,
                    "method": "POST",
                    "status": 200,
                    "status_code": "0",
                    "status_msg": "Comment sent successfully",
                    "comment_id": "7720999999999999999",
                    "ok_status": True,
                },
            }

        def close(self) -> None:
            pass

        def open_comments(self, clip_title: str = "", item_id: str = "") -> None:
            pass

        def list_clips(self, **kw):
            return []

        def list_comments(self, want=None, *, max_pages=12, stop_at=""):
            return list(live_feed)

        def read_thread(self, cid: str, parent_id: str = ""):
            return next((c for c in live_feed if c.comment_id == cid), None)

        def publish_comment_id(self) -> str:
            return "7720999999999999999"

        def reply_id_in_thread(self, comment_id: str, reply_id: str):
            return None

        def is_liked(self, comment_id: str):
            return None

        def post_reply(self, cid: str, text: str) -> None:
            posted.append((cid, text))

        def click_like(self, cid: str) -> None:
            pass

        def page_changed_under_us(self) -> bool:
            return False

        def read_dm_state(self, handle: str) -> m.DmState:
            return m.DmState("none_found")

        def limit_notice(self):
            return None

    monkeypatch.setattr(m, "StudioDriver", FakeStudio)
    monkeypatch.setattr(m.pacing, "typing_pause_sec", lambda *_a, **_k: 0.0)
    monkeypatch.setattr(m.pacing, "inter_action_gap_sec", lambda *_a, **_k: 0.0)
    monkeypatch.setattr(m, "READBACK_PAUSE_S", 0.0)
    monkeypatch.setattr(m.yield_guard, "idle_seconds", lambda: 9999.0)
    monkeypatch.setattr(m.yield_guard, "running_process_names", lambda: set())

    base_args = [
        "--live",
        "--backfill",
        "--no-home-lock",
        "--no-quiet-hours",
        "--per-hour",
        "30",
        "--keywords",
        str(FIX / "keywords.md"),
        "--inbox-replies",
        str(FIX / "inbox-replies.md"),
        "--state-dir",
        str(state_dir),
    ]
    rc1 = m.main(base_args)
    assert rc1 == m.EXIT_OK
    assert len(posted) == 3
    # Only the 1 general comment ("โรตีดีว่ะ🔥") invoked Gemini; the 2 keyword comments used 0-token TemplateWriter
    assert gemini_calls == ["โรตีดีว่ะ🔥"]

    led = Ledger(state_dir / "ledger.sqlite3")
    wms = led.all_clip_watermarks(ACC)
    # Clip A: base 2 + 2 new replies = 4; Clip B: base 1 + 1 new reply = 2
    assert wms == {"7719083964400471316": 4, "7720301193716616468": 2}

    # Now TikTok shows updated commentCounts (4 and 2) with NO new user comments: --delta must do 0 work & 0 Gemini calls!
    gemini_calls.clear()
    posted.clear()
    for c in clip_a_comments:
        c.item_comment_count = 4
    for c in clip_b_comments:
        c.item_comment_count = 2
    capsys.readouterr()

    delta_args = [a if a != "--backfill" else "--delta" for a in base_args]
    rc2 = m.main(delta_args)
    out2 = capsys.readouterr().out
    assert rc2 == m.EXIT_OK
    assert posted == []
    assert gemini_calls == []
    assert "delta: 0 clips with new comments; 0 model tokens used." in out2

    # Now 1 new general comment arrives ONLY on Clip B (commentCount becomes 3 > watermark 2); Clip A stays 4 <= 4
    new_c = m.Comment("cb2", "new_viewer", "คลิปนี้เปิดตาสว่างเลย", liked=False, item_id="7720301193716616468", item_desc="EP74", item_comment_count=3)
    clip_b_comments[0].item_comment_count = 3
    live_feed = [*clip_a_comments, *clip_b_comments, new_c]

    rc3 = m.main(delta_args)
    out3 = capsys.readouterr().out
    assert rc3 == m.EXIT_OK
    assert "delta: skipped 1 unchanged clip(s) 7719083964400471316(4<=4)" in out3
    assert [cid for cid, _ in posted] == ["cb2"]
    assert gemini_calls == ["คลิปนี้เปิดตาสว่างเลย"]
    assert led.all_clip_watermarks(ACC) == {"7719083964400471316": 4, "7720301193716616468": 4}
