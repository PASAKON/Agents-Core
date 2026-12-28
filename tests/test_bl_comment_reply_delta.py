# -*- coding: utf-8 -*-
"""Offline unit tests for the 2026-12-18 BL comment overhaul:
1) item.commentCount extraction & reply_id_in_thread empty-list guard (no false readback=not_visible),
2) transient `unsure` retry unlock (mum2391 / TimeoutError / HTTP 4xx-5xx / thread_unreadable) vs policy holds,
3) sub-comment keyword & fuzzy-typo expansion (0 Gemini tokens on general user-to-user chatter),
4) 2-mode `--backfill` + `--delta` clip_watermarks (100% skip & 0 model calls on unchanged clips).
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path

import pytest

from tools import bl_comment_reply as m
from tools.desktop_ops.ledger import Ledger, STATUS_RETRY_OK, STATUS_SENT, STATUS_UNSURE

FIX = Path(__file__).parent / "fixtures" / "bl_comment_reply"
ACC = "black_liquidity"
_FROZEN_UTC = datetime(2026, 12, 18, 6, 15, tzinfo=timezone.utc)  # 13:15 TH, inside 14d window for fixture IDs


def _freeze_clock(monkeypatch: pytest.MonkeyPatch, fixed_utc: datetime = _FROZEN_UTC) -> None:
    """Freeze wall-clock time in bl_comment_reply + ledger so TikTok snowflake fixtures stay deterministic 24/7."""

    class _FrozenDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return fixed_utc.astimezone(tz) if tz is not None else fixed_utc.replace(tzinfo=None)

    from tools.desktop_ops import ledger as led_mod

    monkeypatch.setattr(m, "datetime", _FrozenDateTime)
    monkeypatch.setattr(led_mod, "utc_now", lambda: fixed_utc)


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
    _freeze_clock(monkeypatch)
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


def test_bug_d_zero_wai_or_emoji_in_template_writer() -> None:
    assert m._END == ("",)
    tw = m.TemplateWriter()
    c = m.Comment("ckw", "u", "คืนสเปรด")
    for _ in range(150):
        kw_txt = tw.write("keyword", c, intent="rebate").text
        gen_txt = tw.write("general", c).text
        for txt in (kw_txt, gen_txt):
            assert "🙏" not in txt and "😊" not in txt
            assert m._EMOJI_RE.findall(txt) == [], txt


def test_bug_a_pre_browser_zero_slot_gate_and_gemini_actionable_cap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _freeze_clock(monkeypatch)
    state_dir = tmp_path / "state_a"
    state_dir.mkdir()
    (state_dir / "LIVE_APPROVED").write_text("Q-20261216-0107-8088\n", encoding="utf-8")
    monkeypatch.setenv("BL_COMMENT_REPLY_LIVE", "1")
    monkeypatch.setenv("GEMINI_API_KEY", "fake-gemini-key-never-printed")

    led = Ledger(state_dir / "ledger.sqlite3")
    for idx in range(7):
        assert led.begin(ACC, f"prev_{idx}", "reply", text=f"ข้อความก่อนหน้า {idx} ครับ", author=f"u_{idx}", context="7000")
        led.mark(ACC, f"prev_{idx}", "reply", STATUS_SENT, "verified")

    # 1. With 7/7 sent in the last 60m, --live must exit 0 BEFORE home_lock or StudioDriver or Gemini
    from tools import home_lock as hl_mod

    monkeypatch.setattr(
        hl_mod,
        "home_lock",
        lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("home_lock must not be acquired when 0 slots remain")),
    )
    monkeypatch.setattr(
        m,
        "StudioDriver",
        lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("StudioDriver must not open when 0 slots remain")),
    )
    monkeypatch.setattr(
        m,
        "_http_post_gemini_json",
        lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("Gemini must not be called when 0 slots remain")),
    )

    rc_full = m.main(
        [
            "--live",
            "--delta",
            "--per-hour",
            "7",
            "--max-replies-per-run",
            "4",
            "--keywords",
            str(FIX / "keywords.md"),
            "--inbox-replies",
            str(FIX / "inbox-replies.md"),
            "--state-dir",
            str(state_dir),
        ]
    )
    out_full = capsys.readouterr().out
    assert rc_full == m.EXIT_OK
    assert "live: hour_cap_full (0 slots), skipping browser & model" in out_full

    # 2. Now test remaining_slots == 2 (5 sent in last 60m, --per-hour 7) against 1 keyword + 5 general comments:
    #    TemplateWriter handles the 1 keyword (0 tokens) and GeminiWriter is called ONLY ONCE for 1 general comment!
    state_dir2 = tmp_path / "state_a2"
    state_dir2.mkdir()
    (state_dir2 / "LIVE_APPROVED").write_text("Q-20261216-0107-8088\n", encoding="utf-8")
    led2 = Ledger(state_dir2 / "ledger.sqlite3")
    for idx in range(5):
        assert led2.begin(ACC, f"old_{idx}", "reply", text=f"ข้อความเก่า {idx} ทัก inbox ครับ", author=f"old_u{idx}", context="7000")
        led2.mark(ACC, f"old_{idx}", "reply", STATUS_SENT, "verified")

    gemini_seen: list[str] = []

    def fake_gemini(url: str, headers: dict, body: dict, timeout: float = 60.0) -> dict:
        payload = json.loads(body["contents"][0]["parts"][0]["text"])
        gemini_seen.append(payload["comment"])
        return {
            "candidates": [
                {
                    "content": {
                        "parts": [
                            {
                                "text": json.dumps(
                                    {
                                        "analysis": "ok",
                                        "action": "reply",
                                        "reply": f"สายเทรดเข้าใจเลยครับ คุมระยะกราฟดีๆ นะครับ {len(gemini_seen)}",
                                    },
                                    ensure_ascii=False,
                                )
                            }
                        ]
                    }
                }
            ],
            "usageMetadata": {"promptTokenCount": 100, "candidatesTokenCount": 30},
        }

    monkeypatch.setattr(m, "_http_post_gemini_json", fake_gemini)

    feed = [
        m.Comment("g1", "fan_g1", "คลิปแรกความรู้แน่นมาก", liked=False, item_id="7719083964400471316", item_desc="EP72", item_comment_count=6),
        m.Comment("g2", "fan_g2", "สายกราฟต้องดูเลยอันนี้", liked=False, item_id="7719083964400471316", item_desc="EP72", item_comment_count=6),
        m.Comment("g3", "fan_g3", "โดนลากมาเหมือนกันครับเมื่อวาน", liked=False, item_id="7719083964400471316", item_desc="EP72", item_comment_count=6),
        m.Comment("g4", "fan_g4", "อ่านโครงสร้างตลาดขาดเลย", liked=False, item_id="7719083964400471316", item_desc="EP72", item_comment_count=6),
        m.Comment("kw1", "fan_kw1", "คืนสเปรด", liked=False, item_id="7719083964400471316", item_desc="EP72", item_comment_count=6),
    ]
    sent_ids: list[str] = []

    class CapDrv:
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
                    "comment_id": "7720999999999999991",
                    "ok_status": True,
                },
            }

        def close(self) -> None:
            pass

        def open_comments(self, *_a, **_k) -> None:
            pass

        def list_clips(self, **_k):
            return []

        def list_comments(self, *_a, **_k):
            return list(feed)

        def read_thread(self, cid: str, parent_id: str = ""):
            return next((c for c in feed if c.comment_id == cid), None)

        def publish_comment_id(self) -> str:
            return "7720999999999999991"

        def reply_id_in_thread(self, *_a):
            return None

        def is_liked(self, *_a):
            return None

        def post_reply(self, cid: str, _text: str) -> None:
            sent_ids.append(cid)

        def click_like(self, *_a) -> None:
            pass

        def page_changed_under_us(self) -> bool:
            return False

        def limit_notice(self):
            return None

    monkeypatch.setattr(m, "StudioDriver", CapDrv)
    monkeypatch.setattr(m.pacing, "typing_pause_sec", lambda *_a, **_k: 0.0)
    monkeypatch.setattr(m.pacing, "inter_action_gap_sec", lambda *_a, **_k: 0.0)
    monkeypatch.setattr(m, "READBACK_PAUSE_S", 0.0)
    monkeypatch.setattr(m.yield_guard, "idle_seconds", lambda: 9999.0)
    monkeypatch.setattr(m.yield_guard, "running_process_names", lambda: set())

    rc_cap = m.main(
        [
            "--live",
            "--delta",
            "--no-home-lock",
            "--no-quiet-hours",
            "--per-hour",
            "7",
            "--max-replies-per-run",
            "4",
            "--keywords",
            str(FIX / "keywords.md"),
            "--inbox-replies",
            str(FIX / "inbox-replies.md"),
            "--state-dir",
            str(state_dir2),
        ]
    )
    assert rc_cap == m.EXIT_OK
    # Keyword answered first + 1 Gemini general comment = 2 remaining slots; 0 wasted Gemini calls on g2..g4!
    assert sent_ids == ["kw1", "g1"]
    assert len(gemini_seen) == 1
    # Deferred comments g2..g4 must NOT be recorded as permanent skips, and clip watermark must NOT advance yet
    for deferred_id in ("g2", "g3", "g4"):
        assert led2.get(ACC, deferred_id, "skip") is None
        assert led2.get(ACC, deferred_id, "reply") is None
    assert led2.get_clip_watermark(ACC, "7719083964400471316") is None


def test_bug_b_max_replies_per_run_and_165s_gap_cap_no_trailing_sleep(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _freeze_clock(monkeypatch)
    svc_path = Path(__file__).resolve().parent.parent / "deploy/systemd/org-bl-comment-delta.service"
    svc_txt = svc_path.read_text(encoding="utf-8")
    assert "--max-replies-per-run 4" in svc_txt
    assert "--max-gap-sec 165" in svc_txt
    assert "--time-budget-sec 0" in svc_txt

    state_dir = tmp_path / "state_b"
    state_dir.mkdir()
    (state_dir / "LIVE_APPROVED").write_text("Q-20261216-0107-8088\n", encoding="utf-8")
    monkeypatch.setenv("BL_COMMENT_REPLY_LIVE", "1")

    feed = [
        m.Comment(f"kb{i}", f"fan_{i}", "คืนสเปรด", liked=False, item_id="7719083964400471316", item_desc="EP72", item_comment_count=6)
        for i in range(1, 7)
    ]
    posted: list[str] = []
    inter_sleeps: list[float] = []

    class GapDrv:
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
                    "comment_id": "7720999999999999992",
                    "ok_status": True,
                },
            }

        def close(self) -> None:
            pass

        def open_comments(self, *_a, **_k) -> None:
            pass

        def list_clips(self, **_k):
            return []

        def list_comments(self, *_a, **_k):
            return list(feed)

        def read_thread(self, cid: str, parent_id: str = ""):
            return next((c for c in feed if c.comment_id == cid), None)

        def publish_comment_id(self) -> str:
            return "7720999999999999992"

        def reply_id_in_thread(self, *_a):
            return None

        def is_liked(self, *_a):
            return None

        def post_reply(self, cid: str, _text: str) -> None:
            posted.append(cid)

        def click_like(self, *_a) -> None:
            pass

        def page_changed_under_us(self) -> bool:
            return False

        def limit_notice(self):
            return None

    from datetime import datetime

    daytime = datetime(2026, 12, 18, 13, 15, tzinfo=m.TH_TZ)
    real_run_live = m.run_live

    def fake_sleep(sec: float) -> None:
        if sec >= 30.0:
            inter_sleeps.append(sec)

    monkeypatch.setattr(m, "StudioDriver", GapDrv)
    monkeypatch.setattr(m.pacing, "typing_pause_sec", lambda *_a, **_k: 0.0)
    monkeypatch.setattr(m, "READBACK_PAUSE_S", 0.0)
    monkeypatch.setattr(m.yield_guard, "idle_seconds", lambda: 9999.0)
    monkeypatch.setattr(m.yield_guard, "running_process_names", lambda: set())
    monkeypatch.setattr(
        m,
        "run_live",
        lambda *a, **k: real_run_live(*a, **{**k, "now_fn": lambda: daytime, "sleep": fake_sleep}),
    )

    rc = m.main(
        [
            "--live",
            "--delta",
            "--no-home-lock",
            "--no-model",
            "--per-hour",
            "7",
            "--max-replies-per-run",
            "4",
            "--max-gap-sec",
            "165",
            "--time-budget-sec",             # gaps this long need more than the default live budget
            "0",
            "--keywords",
            str(FIX / "keywords.md"),
            "--inbox-replies",
            str(FIX / "inbox-replies.md"),
            "--state-dir",
            str(state_dir),
        ]
    )
    assert rc == m.EXIT_OK
    assert len(posted) == 4
    # Exactly 3 gaps between 4 replies (NO trailing 4th gap after final reply), each strictly within 75..165s!
    assert len(inter_sleeps) == 3
    assert all(75.0 <= g <= 165.0 for g in inter_sleeps), inter_sleeps
    assert sum(inter_sleeps) <= 495.0


def test_bug_c_single_zero_comment_clip_no_exit_6_and_incremental_per_clip_watermarks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from datetime import datetime, timedelta, timezone

    state_dir = tmp_path / "state_c"
    state_dir.mkdir()
    (state_dir / "LIVE_APPROVED").write_text("Q-20261216-0107-8088\n", encoding="utf-8")
    monkeypatch.setenv("BL_COMMENT_REPLY_LIVE", "1")

    now_utc = datetime.now(timezone.utc)
    clips = [
        # idx == 0: brand-new clip with 0 comments (picker gives no comment_count)! Previously raised EXIT_SELECTORS_STALE (6)!
        m.StudioClip("9903", "EP75 brand new 0 comments", now_utc - timedelta(minutes=10)),
        m.StudioClip("9902", "โบรกสายมืด กินเงิน 2 ต่อ", now_utc - timedelta(hours=3)),
        m.StudioClip("9901", "EP74 older clip", now_utc - timedelta(hours=8)),
    ]
    by_clip = {
        "9902": [
            m.Comment("c92_1", "u_92_1", "คืนสเปรด", liked=False, item_id="9902", item_desc="โบรกสายมืด กินเงิน 2 ต่อ", item_comment_count=2),
            m.Comment("c92_2", "u_92_2", "คืนสเปรต", liked=False, item_id="9902", item_desc="โบรกสายมืด กินเงิน 2 ต่อ", item_comment_count=2),
        ],
        "9901": [
            m.Comment("c91_1", "u_91_1", "คืนสเปรด", liked=False, item_id="9901", item_desc="EP74 older clip", item_comment_count=3),
            m.Comment("c91_2", "u_91_2", "คืนเสปรด", liked=False, item_id="9901", item_desc="EP74 older clip", item_comment_count=3),
            m.Comment("c91_3", "u_91_3", "คืนสเปด", liked=False, item_id="9901", item_desc="EP74 older clip", item_comment_count=3),
        ],
    }
    posted: list[str] = []
    wm_snapshot_when_9901_starts: dict[str, int] = {}

    class MultiClipDrv:
        def __init__(self, *a, **k):
            self._cur = ""
            self.last_submit = {
                "mechanism": "dispatch",
                "attempts": 1,
                "attempt_paths": [m.PUBLISH_PATH],
                "publish": {
                    "path": m.PUBLISH_PATH,
                    "method": "POST",
                    "status": 200,
                    "status_code": "0",
                    "comment_id": "7720999999999999993",
                    "ok_status": True,
                },
            }

        def close(self) -> None:
            pass

        def open_comments(self, clip_title: str = "", item_id: str = "") -> None:
            self._cur = item_id
            if item_id == "9901" and posted:
                # Snapshot SQLite watermarks the moment we switch from 9902 -> 9901 during live execution!
                wm_snapshot_when_9901_starts.update(
                    Ledger(state_dir / "ledger.sqlite3").all_clip_watermarks(ACC)
                )

        def list_clips(self, **_k):
            return list(clips)

        def list_comments(self, *_a, **_k):
            if self._cur == "9903":
                raise m.SelectorsStale(
                    "selectors stale: 0 comment rows matched on a signed-in page (0 comments in the page's own responses)."
                )
            return list(by_clip[self._cur])

        def read_thread(self, cid: str, parent_id: str = ""):
            if cid == "c91_1":
                # Simulate mid-batch transient 0-row reload on a single comment: must NOT raise exit 6!
                raise m.SelectorsStale("selectors stale: 0 comment rows matched on a signed-in page (0 comments in the page's own responses).")
            for cs in by_clip.values():
                for c in cs:
                    if c.comment_id == cid:
                        return c
            return None

        def publish_comment_id(self) -> str:
            return "7720999999999999993"

        def reply_id_in_thread(self, *_a):
            return None

        def is_liked(self, *_a):
            return None

        def post_reply(self, cid: str, _text: str) -> None:
            posted.append(cid)

        def click_like(self, *_a) -> None:
            pass

        def page_changed_under_us(self) -> bool:
            return False

        def limit_notice(self):
            return None

    monkeypatch.setattr(m, "StudioDriver", MultiClipDrv)
    monkeypatch.setattr(m.pacing, "typing_pause_sec", lambda *_a, **_k: 0.0)
    monkeypatch.setattr(m.pacing, "inter_action_gap_sec", lambda *_a, **_k: 0.0)
    monkeypatch.setattr(m, "READBACK_PAUSE_S", 0.0)
    monkeypatch.setattr(m.yield_guard, "idle_seconds", lambda: 9999.0)
    monkeypatch.setattr(m.yield_guard, "running_process_names", lambda: set())

    rc = m.main(
        [
            "--live",
            "--delta",
            "--no-home-lock",
            "--no-quiet-hours",
            "--no-model",
            "--per-hour",
            "7",
            "--max-replies-per-run",
            "3",
            "--keywords",
            str(FIX / "keywords.md"),
            "--inbox-replies",
            str(FIX / "inbox-replies.md"),
            "--state-dir",
            str(state_dir),
        ]
    )
    assert rc == m.EXIT_OK
    # 9903 (0-comment clip at idx 0) did not exit 6 and got watermark 0;
    # 9902 got its 2 replies sent and its watermark (2 + 2 = 4) persisted INCREMENTALLY before 9901 even ran!
    assert wm_snapshot_when_9901_starts.get("9903") == 0
    assert wm_snapshot_when_9901_starts.get("9902") == 4
    # On 9901: c91_1 hit transient SelectorsStale -> recorded thread_unreadable (unsure, not exit 6!),
    # c91_2 sent (3rd reply = max_replies_per_run), c91_3 deferred -> 9901 NOT watermarked yet!
    assert posted == ["c92_1", "c92_2", "c91_2"]
    final_wms = Ledger(state_dir / "ledger.sqlite3").all_clip_watermarks(ACC)
    assert final_wms == {"9903": 0, "9902": 4}

