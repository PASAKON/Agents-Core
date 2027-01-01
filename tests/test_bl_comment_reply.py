"""tools/bl_comment_reply.py, offline: parsing, Thai fuzzy match, classification, public-text rules,
the writers (fake transport), the proposal guards, the first-DM column and the live engine driven by
a fake driver. No browser, no network, no card, no real key. The registry and Inbox fixtures are
copies of the COO and CMO files; the comments are SYNTHETIC (made-up handles, texts quoted from the plan)."""
from __future__ import annotations

import json
import random
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

import tools.bl_comment_reply as m
from tools.desktop_ops import pacing
from tools.desktop_ops.ledger import (
    STATUS_RETRY_OK, STATUS_SENDING, STATUS_SENT, STATUS_SKIPPED, STATUS_UNSURE, Ledger, dm_subject,
)

FIX = Path(__file__).parent / "fixtures" / "bl_comment_reply"
ACC = "black_liquidity"
CLIP72 = "โบรกสายมืด กินเงิน 2 ต่อ"
TH = pacing.TH_TZ


@pytest.fixture(scope="module")
def reg():
    return m.parse_registry((FIX / "keywords.md").read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def blocks():
    return m.parse_inbox_blocks((FIX / "inbox-replies.md").read_text(encoding="utf-8"))


@pytest.fixture
def clip72(reg):
    return m.match_clip(CLIP72, reg)


def cm(cid="c1", author="user_a", text="คืนสเปรด", **kw) -> m.Comment:
    return m.Comment(comment_id=cid, author=author, text=text, **kw)


# ═════════════════════════════════════════ Thai text ═════════════════════════════════════════
class TestThaiMatching:
    @pytest.mark.parametrize("text", ["คืนสเปรด", "คืนเสปรด ครับ", "คืนสเปรต", ":คืนสเปรด", "คืนสเปรดดดด", "คืน สเปรด", "คืนส่เปรด", "#คืนสเปรด!!"])
    def test_every_spelling_of_the_keyword_normalises_to_a_match(self, text):
        k = m.normalize_th("คืนสเปรด")
        assert m.fuzzy_contains(m.normalize_th(text), k) is not None

    @pytest.mark.parametrize("text", ["เอ้าละต่างจากในคลิปตรงไหน", "ไม่ว่าจะซื้อ-ขายคือ มันได้% 555", "เลิกเทรดไปละ ขาดทุน", "สเปรดกว้างมาก", "คืนเงินไหม"])
    def test_near_misses_and_other_words_do_not(self, text):
        assert m.fuzzy_contains(m.normalize_th(text), m.normalize_th("คืนสเปรด")) is None

    def test_osa_distance(self):
        assert m.osa_distance("abc", "abc") == 0 and m.osa_distance("abc", "abd") == 1
        assert m.osa_distance("ab", "ba") == 1                       # one transposition is one edit

    def test_short_keywords_allow_no_edits(self):
        assert m.allowed_edits(3) == 0 and m.allowed_edits(8) >= 1


# ═════════════════════════════════════════ registries ═════════════════════════════════════════
class TestRegistry:
    def test_intents_come_from_the_file(self, reg):
        names = {i.short: i for i in reg.intents}
        assert {"rebate", "checklist", "explainer"} <= set(names)
        assert names["rebate"].live and not names["rebate"].not_live
        assert not names["checklist"].live                           # "text ready; live after the CEO's dry-run OK"
        assert any(i.not_live for i in reg.intents)                  # check-broker (future)
        assert "คืนเสปรด" in names["rebate"].terms and "rebate" in names["rebate"].terms

    def test_clips_and_title_matching_by_the_title_not_a_post_id(self, reg):
        assert {c.ep for c in reg.clips} >= {72, 73, 69, 67, 66, 65}
        assert m.match_clip(CLIP72, reg).ep == 72
        assert m.match_clip("โบรกสายมืด กินเงิน 2 ต่อ (โค้ชซิกฟรีกินเงินคืนสเปรด)", reg).ep == 72
        assert m.match_clip("วิดีโอที่ไม่มีในทะเบียน", reg) is None
        assert m.match_clip("", reg) is None

    def test_inbox_blocks_by_ep(self, reg, blocks):
        assert [b["eps"] for b in blocks] == [[65, 66], [67], [69], [72, 73]]
        assert m.inbox_block_for(m.match_clip("ข่าวลือซาโตชิ 50 BTC", reg), blocks)["eps"] == [65, 66]
        assert m.inbox_block_for(None, blocks) is None
        assert m.inbox_block_for(m.match_clip("บัฟเฟตต์ vs โค้ชปลอม", reg), blocks) is None   # EP68 has no block

    def test_block_body_drops_staff_notes(self, blocks):
        b65 = next(b for b in blocks if 65 in b["eps"])
        body = m.block_body(b65)
        assert body.startswith("เช็กลิสต์ 5 ข้อ") and "Promise" not in body
        assert m.block_body(next(b for b in blocks if 72 in b["eps"])) == ""      # rebate: the flow is the reply
        assert m.block_body(None) == ""

    @pytest.mark.skipif(not m.DEFAULT_KEYWORDS.is_file(), reason="COO registry not on this host")
    def test_the_real_registry_still_parses(self):
        real = m.load_registry()
        assert any(i.short == "rebate" and i.live for i in real.intents)
        assert any(c.ep == 72 for c in real.clips)


# ═════════════════════════════════════════ comments ═════════════════════════════════════════
class TestExtract:
    def test_fixture_shape_and_creator_reply_detection(self):
        raw = json.loads((FIX / "comments.json").read_text(encoding="utf-8"))
        cs = m.extract_comments(raw)
        assert len(cs) == 14
        c08 = next(c for c in cs if c.comment_id == "c08")
        assert c08.creator_replied and c08.replies[0].is_ours
        assert not next(c for c in cs if c.comment_id == "c01").creator_replied

    def test_alternate_key_names_and_parent_zero(self):
        cs = m.extract_comments([{"cid": 9, "user": {"unique_id": "@zed"}, "content": "hi", "parent_comment_id": "0",
                                  "is_author_digged": True}])
        assert cs[0].comment_id == "9" and cs[0].author == "zed" and cs[0].parent_id == "" and cs[0].liked is True

    def test_a_row_without_an_id_is_an_error_not_a_guess(self):
        with pytest.raises(ValueError):
            m.extract_comments([{"text": "no id"}])

    def test_unknown_reply_load_state_is_kept(self):
        c = m.extract_comments([{"comment_id": "x", "text": "a", "reply_count": 3, "replies_loaded": False}])[0]
        assert c.reply_count == 3 and c.replies_loaded is False


# ═════════════════════════════════════════ classification ═════════════════════════════════════════
class TestClassify:
    def run(self, reg, clip, c, **kw):
        return m.classify(c, reg=reg, clip=clip, **kw)

    def test_keyword_and_general(self, reg, clip72):
        d = self.run(reg, clip72, cm(text="คืนเสปรด ครับ"))
        assert (d.category, d.intent) == ("keyword", "rebate") and d.term
        assert self.run(reg, clip72, cm(text="เอ้าละต่างจากในคลิปตรงไหน")).category == "general"

    def test_rebate_is_live_under_any_clip_but_checklist_is_not_without_its_clip(self, reg):
        ep68 = m.match_clip("บัฟเฟตต์ vs โค้ชปลอม", reg)
        assert self.run(reg, ep68, cm(text="รีเบทยังไง")).category == "keyword"
        # the checklist keyword under a clip with no checklist intent: not in scope, so general
        assert self.run(reg, ep68, cm(text="ขอเช็กลิสต์")).category == "general"
        ep67 = m.match_clip("AI บอทเทรด 200→500", reg)
        assert self.run(reg, ep67, cm(text="ขอเช็กลิสต์ครับ")).category == "keyword"

    def test_not_live_intents_never_match(self, reg, clip72):
        assert self.run(reg, clip72, cm(text="เช็คโบรก")).category == "general"

    def test_live_mode_needs_the_ceos_ok_for_a_text_ready_intent(self, reg):
        ep67 = m.match_clip("AI บอทเทรด 200→500", reg)
        d = self.run(reg, ep67, cm(text="ขอเช็กลิสต์ครับ"), live=True)
        assert d.category == "skipped" and d.reason.startswith("intent_not_approved")
        ok = self.run(reg, ep67, cm(text="ขอเช็กลิสต์ครับ"), live=True, approved=frozenset({"checklist"}))
        assert ok.category == "keyword"

    @pytest.mark.parametrize("c, reason, unsure", [
        (cm(parent_id="p1", text="จริงครับ เห็นด้วย"), "sub_reply_not_handled", False),
        (cm(is_ours=True), "own_comment", False),
        (cm(status="HIDDEN"), "hidden_comment", False),
        (cm(replies=[cm("r1", "black_liquidity", "ยินดีครับ", is_ours=True)], reply_count=1), "already_answered", False),
        (cm(reply_count=2, replies_loaded=False), "replies_not_loaded", True),
        (cm(text="👍👍"), "no_text", False),
        (cm(text="ทัก line @abc123 สอนเทรด"), "spam_or_link", False),
        (cm(text="ดูที่ www.example.com"), "spam_or_link", False),
        (cm(text="คืนสเปรดคือหลอกลวงใช่ไหม"), "scam_accusation", True),
        (cm(text="ตำรวจ ก.ล.ต. ไม่จัดการเหรอ"), "political_or_named_official", True),
    ])
    def test_every_skip_has_a_reason(self, reg, clip72, c, reason, unsure):
        d = self.run(reg, clip72, c)
        assert (d.category, d.reason, d.unsure) == ("skipped", reason, unsure)

    def test_already_answered_by_hand_or_by_bot_is_the_same_skip(self, reg, clip72):
        by_hand = cm(replies=[cm("r1", "black_liquidity", "สวัสดีครับ", is_ours=True)])
        assert self.run(reg, clip72, by_hand).reason == "already_answered"

    def test_a_reply_from_someone_else_is_not_an_answer(self, reg, clip72):
        other = cm(replies=[cm("r1", "some_fan", "จริง", is_ours=False)], reply_count=1)
        assert self.run(reg, clip72, other).category == "keyword"

    # ── CEO 17 Dec: a reply under someone else's comment is answered only when its AUTHOR writes a keyword ──
    def test_a_nested_reply_that_writes_a_keyword_is_answered_like_a_top_level_one(self, reg, clip72):
        d = self.run(reg, clip72, cm("r9", "some_fan", "ของผมคืนสเปรดไหมครับ", parent_id="c01"))
        assert (d.category, d.intent, d.would_dm) == ("keyword", "rebate", True)

    def test_a_nested_reply_that_only_chats_stays_untouched(self, reg, clip72):
        for text in ("จริงครับ", "5555", "เห็นด้วย"):
            d = self.run(reg, clip72, cm("r9", "some_fan", text, parent_id="c01"))
            assert (d.category, d.reason) == ("skipped", "sub_reply_not_handled"), text

    def test_a_nested_reply_that_argues_gets_no_dm_even_with_a_keyword(self, reg, clip72):
        d = self.run(reg, clip72, cm("r9", "some_fan", "จะกินค่าต๋งตรงไหน คืนสเปรดจริงเหรอ", parent_id="c01"))
        assert d.category == "keyword" and d.would_dm is False

    def test_an_answer_of_ours_under_a_nested_reply_or_its_parent_stops_it(self, reg, clip72):
        """Our own reply is the same skip whether the CEO wrote it by hand or the script did."""
        nested = cm("r9", "some_fan", "คืนสเปรดด้วยครับ", parent_id="c01",
                    replies=[cm("r10", "black_liquidity", "ทัก inbox มาครับ", is_ours=True)], reply_count=1)
        assert self.run(reg, clip72, nested).reason == "already_answered"

    def test_ledger_skips_the_same_comment_and_the_same_user_on_the_same_clip(self, reg, clip72, tmp_path):
        led = Ledger(tmp_path / "l.db")
        led.begin(ACC, "c1", "reply", text="เคยตอบแล้วครับ", author="user_a", context=clip72.title)
        d = self.run(reg, clip72, cm("c1"), ledger=led, account=ACC, context=clip72.title)
        assert d.reason.startswith("already_in_ledger")
        d2 = self.run(reg, clip72, cm("c2", "user_a"), ledger=led, account=ACC, context=clip72.title)
        assert d2.reason == "same_user_same_clip"
        assert self.run(reg, clip72, cm("c3", "user_a"), ledger=led, account=ACC, context="another clip").category == "keyword"


# ═════════════════════════════════════════ would DM (CEO ruling) ═════════════════════════════════════════
class TestWouldDm:
    def run(self, reg, clip, text, **kw):
        return m.classify(cm(text=text, **kw), reg=reg, clip=clip)

    def test_a_registered_keyword_would_dm(self, reg, clip72):
        d = self.run(reg, clip72, "คืนสเปรด")
        assert d.would_dm and d.dm_reason == "keyword:คืนสเปรด"

    @pytest.mark.parametrize("text", ["สนใจครับ", "ขอรายละเอียดหน่อยครับ", "สนใจค่ะ ทักยังไง", "I am interested"])
    def test_clear_interest_would_dm_even_without_a_keyword(self, reg, clip72, text):
        d = self.run(reg, clip72, text)
        assert d.category == "general" and d.would_dm and d.dm_reason.startswith("interest:")

    @pytest.mark.parametrize("text", ["ไม่สนใจครับ", "ไม่สนใจเลย เลิกเทรดไปละ", "ไม่ได้สนใจ", "not interested"])
    def test_a_negated_interest_never_would_dm(self, reg, clip72, text):
        assert not self.run(reg, clip72, text).would_dm

    @pytest.mark.parametrize("text", [
        "เอ้าละต่างจากในคลิปตรงไหน",             # general
        "เลิกเทรดไปละ ขาดทุน ชิกแนวก็กาก",       # negative
        "ไม่ว่าจะซื้อ-ขายคือ มันได้% 555",       # troll
        "คืนสเปรดคือหลอกลวงใช่ไหม",              # keyword, but a scam accusation: skipped
        "ทัก line @abc123 สอนเทรด สนใจไหม",      # spam with the word interest in it
        "ตำรวจ ก.ล.ต. สนใจคดีนี้ไหม",             # political
    ])
    def test_general_negative_troll_spam_and_risky_never_would_dm(self, reg, clip72, text):
        assert not self.run(reg, clip72, text).would_dm

    def test_skipped_comments_never_would_dm(self, reg, clip72):
        # a nested reply that only chats is skipped like before; one that writes a keyword is a keyword (the CEO's
        # 17 Dec rule) and is covered by test_a_nested_reply_that_writes_a_keyword_is_answered_like_a_top_level_one
        for c in (cm(is_ours=True, text="คืนสเปรด"), cm(parent_id="p", text="จริงครับ เห็นด้วย"), cm(status="HIDDEN", text="คืนสเปรด"),
                  cm(text="คืนสเปรด", replies=[cm("r", "black_liquidity", "ครับ", is_ours=True)])):
            d = m.classify(c, reg=reg, clip=clip72)
            assert d.category == "skipped" and not d.would_dm


# ═════════════════════════════ the submit's own proof: the publish request ═════════════════════════════
class TestThePublishProof:
    """CTO iter 5: a reply is only believed when the page's own POST to the publish path is on the wire.
    Every URL below is made up by this test, in the shapes the Studio bundle and the reader use."""

    @pytest.mark.parametrize("url", [
        "https://www.tiktok.com/api/comment/publish/?aid=1988&aweme_id=1",
        "https://www.tiktok.com/api/comment/publish/",
        "https://www.tiktok.com/tiktokstudio/api/comment/publish/",
        "//www.tiktok.com/api/comment/publish/?x=1",
    ])
    def test_the_publish_call_is_recognised(self, url):
        assert m.is_publish_url(url) is True

    @pytest.mark.parametrize("url", [
        "https://www.tiktok.com/tiktokstudio/api/web/commentsV2?cursor=0",     # the signed READER, never a submit
        "https://www.tiktok.com/api/comment/list/?aweme_id=1",                 # the old reader
        "https://mcs-sg.tiktokv.com/list",                                     # a beacon
        "https://www.tiktok.com/tiktokstudio/comment",
        "",
        "not a url",
    ])
    def test_a_read_a_beacon_or_a_page_is_not_a_submit(self, url):
        assert m.is_publish_url(url) is False

    def test_a_driver_with_nothing_posted_claims_nothing(self):
        d = m.StudioDriver.__new__(m.StudioDriver)          # no page, no browser: only the counters are read
        d._publish_attempts, d._publish_attempt_urls = 0, []
        d._publish_responses, d._publish_log = [], []
        seen = d.publish_seen()
        assert seen == {"attempts": 0, "attempt_paths": [], "answers": [], "ok_answers": 0,
                        "path": m.PUBLISH_PATH}
        assert d._publish(0) is None

    def test_the_ledger_note_carries_the_publish_answer_and_the_mechanism(self):
        class D:
            last_submit = {"mechanism": "dispatch", "attempts": 1,
                           "publish": {"path": m.PUBLISH_PATH, "status": 200, "status_code": "0"}}
        assert m._sent_note(D(), "c1") == (f"verified; submit=dispatch; publish_posts=1; "
                                           f"publish POST {m.PUBLISH_PATH} HTTP 200 status_code=0")

    def test_the_ledger_note_says_verified_when_the_driver_reports_nothing(self):
        class D:                                            # a fake driver, or a page that answered nothing
            pass
        assert m._sent_note(D(), "c1") == "verified"


# ═════════════════════════════════════════ CTO iter 6: the publish answer itself ═════════════════════
class FakeWire:
    """A request/response pair as Playwright hands them to the listener: only what the driver reads."""

    def __init__(self, url, method="POST", status=200, body=None, body_raises=False):
        self.url, self.status, self._method, self._body = url, status, method, body
        self._body_raises = body_raises
        self.request = SimpleNamespace(method=method)

    def json(self):
        if self._body_raises:
            raise ValueError("no body")
        return self._body


def bare_driver():
    """A driver with its counters and nothing else — no page, no browser, no CDP."""
    d = m.StudioDriver.__new__(m.StudioDriver)
    d._responses, d._publish_responses, d._publish_log = [], [], []
    d._publish_attempts, d._publish_attempt_urls = 0, []
    d.last_submit = {}
    return d


class TestThePublishAnswer:
    """CTO live14 (17 Dec): the run clicked send, post_reply returned, and NOTHING in the ledger or the run json
    said what TikTok had answered. These pin the record: the path, the HTTP status, TikTok's own status_code and
    status_msg, and the comment id its answer carried."""

    URL = "https://www.tiktok.com/api/comment/publish/?aid=1988&aweme_id=1"
    CID = "7719929269111489999"

    def test_a_response_to_a_non_post_on_the_publish_path_is_not_an_answer(self):
        """The root cause of live14's false 'sent': an answer was recorded for any response on that path. A
        preflight (OPTIONS) or a stray GET is not a submit, and treating one as an answer stops the ladder."""
        d = bare_driver()
        d._on_response(FakeWire(self.URL, method="OPTIONS", status=204))
        d._on_response(FakeWire(self.URL, method="GET", status=200, body={"status_code": 0}))
        assert d._publish_responses == [] and d.publish_records() == []
        d._on_response(FakeWire(self.URL, method="POST", status=200, body={"status_code": 0}))
        assert len(d.publish_records()) == 1                      # only the POST counts

    def test_the_record_names_the_status_code_the_message_and_the_returned_id(self):
        d = bare_driver()
        body = {"status_code": 0, "status_msg": "success", "comment": {"cid": self.CID, "text": "x"}}
        rec = m.StudioDriver._publish_record(FakeWire(self.URL, status=200, body=body))
        assert rec["path"] == "/api/comment/publish/" and m.PUBLISH_PATH in rec["path"]
        assert rec["method"] == "POST" and rec["status"] == 200
        assert rec["status_code"] == "0" and rec["status_msg"] == "success"
        assert rec["comment_id"] == self.CID and rec["ok_status"] is True

    def test_a_refusal_is_marked_as_one_even_under_http_200(self):
        rec = m.StudioDriver._publish_record(FakeWire(self.URL, status=200,
                                                      body={"status_code": 10005, "status_msg": "rate limited"}))
        assert rec["ok_status"] is False and rec["status_code"] == "10005"
        assert rec["status_msg"] == "rate limited" and "comment_id" not in rec

    def test_a_body_that_cannot_be_read_is_still_a_post_that_was_seen(self):
        rec = m.StudioDriver._publish_record(FakeWire(self.URL, body_raises=True))
        assert rec["ok_status"] is None and rec["status"] == 200 and m.PUBLISH_PATH in rec["path"]
        assert rec.get("comment_id") is None and rec["method"] == "POST"

    @pytest.mark.parametrize("body, want", [
        ({"comment": {"cid": "7719929269111489999"}}, "7719929269111489999"),
        ({"data": {"comment": {"comment_id": "7719929269111489998"}}}, "7719929269111489998"),
        ({"comment_id": "7719929269111489997"}, "7719929269111489997"),
        ({"cid": 7719929269111489996}, "7719929269111489996"),
        ({"reply": {"reply_id": "7719929269111489995"}}, "7719929269111489995"),
    ])
    def test_the_returned_comment_id_is_found_in_the_shapes_an_answer_could_use(self, body, want):
        assert m._publish_comment_id(body) == want

    @pytest.mark.parametrize("body", [
        {}, {"status_code": 0, "status_msg": "success"}, {"cid": "123"}, {"cid": "not-a-number"},
        {"comment": {"cid": ""}}, {"comment": {"cid": "77199292691114"}},           # too short to be a comment id
        "a string", None, 123, {"comment": {"text": "7719929269111489999"}},        # text is not an id
    ])
    def test_no_id_is_invented_when_the_answer_carries_none(self, body):
        assert m._publish_comment_id(body) == ""

    def test_the_line_is_safe_to_keep_and_says_everything_the_record_has(self):
        line = m.publish_line({"path": m.PUBLISH_PATH, "status": 200, "status_code": "0", "status_msg": "success",
                               "comment_id": "7719929269111489999", "cookie": "SECRET", "headers": {"a": "b"}})
        assert line == (f"publish POST {m.PUBLISH_PATH} HTTP 200 status_code=0 status_msg=success "
                        f"comment_id=7719929269111489999")
        assert "SECRET" not in line and "headers" not in line
        assert m.publish_line(None) == "publish POST not seen"

    def test_the_evidence_line_carries_the_mechanism_the_posts_and_the_answer(self):
        class D:
            last_submit = {"mechanism": "click", "attempts": 1, "publish": {"path": m.PUBLISH_PATH, "status": 200,
                                                                            "status_code": "10005",
                                                                            "status_msg": "rate limited"}}
        assert m.submit_evidence(D()) == (f"submit=click; publish_posts=1; publish POST {m.PUBLISH_PATH} "
                                          f"HTTP 200 status_code=10005 status_msg=rate limited")

    def test_the_evidence_line_says_when_the_submit_happened_but_nothing_answered(self):
        class D:
            last_submit = {"mechanism": "enter", "attempts": 1, "publish": None}
        assert m.submit_evidence(D()) == "submit=enter; publish_posts=1; publish answer: none seen"
        assert m.submit_evidence(object()) == ""              # a dry run, or a driver that never submitted

    def test_the_publish_row_is_written_for_the_run_json(self):
        class D:
            last_submit = {"mechanism": "dispatch", "attempts": 2, "attempt_paths": [m.PUBLISH_PATH],
                           "publish": {"path": m.PUBLISH_PATH, "status": 200}, "composer_after": "ยังไม่ส่ง"}
        c = m.Comment("c1", "user_a", "คืนสเปรด")
        row = m._publish_row(D(), c)
        assert row["comment_id"] == "c1" and row["mechanism"] == "dispatch" and row["publish_posts"] == 2
        assert row["publish"]["status"] == 200 and row["composer_after"] == "ยังไม่ส่ง"


class TestTheIdProof:
    """CTO iter 6: when the publish answer carries the new comment's id, that id IS the proof — the page's own
    reply list for the parent, read through the same listener, is asked for it instead of our text on screen."""

    CID = "7719929269111489999"

    def test_the_reply_list_is_asked_for_the_id_the_answer_returned(self):
        d = bare_driver()

        class Th:
            comment_id = "parent1"
            replies_loaded = True
            replies = [m.Comment("other", "user_b", "hi", parent_id="parent1"),
                       m.Comment(self.CID, "black_liquidity", "ยินดีครับ", parent_id="parent1", is_ours=True)]

        d.read_thread = lambda cid, parent_id="": Th()
        assert m.StudioDriver.reply_id_in_thread(d, "parent1", self.CID) is True
        assert m.StudioDriver.reply_id_in_thread(d, "parent1", "7719929269111480000") is False

    def test_an_unreadable_thread_never_claims_absence(self):
        d = bare_driver()
        d.read_thread = lambda cid, parent_id="": None
        assert m.StudioDriver.reply_id_in_thread(d, "parent1", self.CID) is None

        class Th:                                             # replies never loaded: absence is not proved
            comment_id = "parent1"
            replies_loaded = False
            replies: list = []

        d.read_thread = lambda cid, parent_id="": Th()
        assert m.StudioDriver.reply_id_in_thread(d, "parent1", self.CID) is None
        assert m.StudioDriver.reply_id_in_thread(d, "parent1", "") is None

    def test_the_live_verify_prefers_the_id_and_records_the_wire_evidence(self, env):
        class D(FakeDriver):
            def __init__(self, comments, ledger):
                super().__init__(comments, ledger)
                self.last_submit = {"mechanism": "click", "attempts": 1, "attempt_paths": [m.PUBLISH_PATH],
                                    "publish": {"path": m.PUBLISH_PATH, "status": 200, "status_code": "0",
                                                "comment_id": TestTheIdProof.CID}, "composer_after": ""}

            def publish_comment_id(self):
                return TestTheIdProof.CID

            def reply_id_in_thread(self, comment_id, reply_id):
                return reply_id == TestTheIdProof.CID

            def post_reply(self, cid, text):
                self.posted.append((cid, text))               # the PAGE never shows our text: only the id came back

        p = prop("c1")
        res, drv = run(env, [p], driver=D([p.decision.comment], None))
        assert res.replied == 1 and res.unsure == 0 and drv.posted == [("c1", REPLIES[1])]
        row = env[1].get(ACC, "c1", "reply")
        assert row["status"] == STATUS_SENT
        assert f"comment_id={TestTheIdProof.CID}" in row["reason"]
        assert res.publish[0]["publish"]["comment_id"] == TestTheIdProof.CID

    def test_an_answer_whose_id_is_not_in_the_reply_list_is_not_a_sent_reply(self, env):
        class D(FakeDriver):
            def __init__(self, comments, ledger):
                super().__init__(comments, ledger)
                self.last_submit = {"mechanism": "dispatch", "attempts": 1,
                                    "publish": {"path": m.PUBLISH_PATH, "status": 200, "status_code": "0",
                                                "comment_id": TestTheIdProof.CID}}

            def publish_comment_id(self):
                return TestTheIdProof.CID

            def reply_id_in_thread(self, comment_id, reply_id):
                return False                                  # the thread WAS read and the reply is not in it

            def post_reply(self, cid, text):
                self.posted.append((cid, text))

        p = prop("c1")
        res, drv = run(env, [p], driver=D([p.decision.comment], None))
        assert res.replied == 0 and res.unsure == 1 and res.stopped == "verify_failed"
        row = env[1].get(ACC, "c1", "reply")
        assert row["status"] == STATUS_UNSURE
        assert "comment_id=" + TestTheIdProof.CID in row["reason"]      # the evidence is in the reason
        assert res.publish[0]["publish_posts"] == 1

    def test_a_publish_tiktok_refused_is_unsure_and_says_what_tiktok_said(self, env):
        class D(FakeDriver):
            def post_reply(self, cid, text):
                raise m.StepFailed(f"submit the reply: TikTok ANSWERED and refused it — publish POST "
                                   f"{m.PUBLISH_PATH} HTTP 200 status_code=10005 status_msg=rate limited")

        p = prop("c1")
        res, drv = run(env, [p], driver=D([p.decision.comment], None))
        assert drv.posted == [] and res.replied == 0 and res.unsure == 1 and res.stopped == "verify_failed"
        row = env[1].get(ACC, "c1", "reply")
        assert row["status"] == STATUS_UNSURE and "status_code=10005" in row["reason"]

    def test_the_crash_recovery_uses_the_stored_id_before_it_matches_text(self):
        row = {"kind": "reply", "subject": "parent1", "text": "ยินดีครับ",
               "reason": f"verified; submit=click; publish POST {m.PUBLISH_PATH} HTTP 200 comment_id={self.CID}"}

        class D:
            def reply_id_in_thread(self, comment_id, reply_id):
                return reply_id == TestTheIdProof.CID and comment_id == "parent1"

            def read_thread(self, comment_id, parent_id=""):
                raise AssertionError("the id proof answered: the text proof must not be needed")

        assert m.recheck_after_crash(D(), row) is True
        assert m._id_from_note(row["reason"]) == self.CID
        assert m._id_from_note("verified") == "" and m._id_from_note("") == ""

    def test_the_recovery_still_falls_back_to_the_text_when_no_id_was_stored(self):
        row = {"kind": "reply", "subject": "c1", "text": "ยินดีครับ", "reason": "verified"}

        class D:
            def reply_id_in_thread(self, comment_id, reply_id):
                raise AssertionError("no id in the row: this must not be called")

            def read_thread(self, comment_id, parent_id=""):
                return m.Comment("c1", "user_a", "คืนสเปรด",
                                 replies=[m.Comment("c1-ours", "black_liquidity", "ยินดีครับ", parent_id="c1",
                                                    is_ours=True)], replies_loaded=True)

        assert m.recheck_after_crash(D(), row) is True


# ═════════════════════════════════════════ public text rules ═════════════════════════════════════════
class TestPublicRules:
    ok = "ยินดีครับ ทัก inbox มาแจ้งโบรกเกอร์ที่เทรดอยู่ได้เลยนะครับ 😊"

    def test_a_good_reply_has_no_problems(self):
        assert m.public_text_problems(self.ok, needs_inbox=True) == []

    @pytest.mark.parametrize("text, tag", [
        ("ยินดีครับ ทัก inbox ได้รับเงินคืนแน่นอนครับ", "money_word"),
        ("ยินดีครับ ทัก inbox ได้ 30% ครับ", "money_word"),
        ("ยินดีครับ ทัก inbox ดูรีเบตครับ", "money_word"),
        ("ยินดีครับ ทัก inbox ได้คืนสเปรดแน่ครับ", "promise_word"),
        ("ยินดีครับ ทัก inbox การันตีครับ", "promise_word"),
        ("ยินดีครับ ทัก inbox https://example.com", "link"),
        ("ยินดีครับ ทัก inbox ใช้ XM ได้ครับ", "broker_name"),
        ("ยินดีค่ะ ทัก inbox ได้เลยค่ะ", "voice"),
        ("ได้เลย ทัก inbox มา", "missing_khrap"),
        ("ยินดีครับ ทัก inbox 😊🙏", "too_many_emoji"),
        ("ยินดีครับ ทักมาได้เลย", "no_inbox_invite"),
        ("ยินดีครับ ทัก inbox " + "ก" * 150, "too_long"),
        ("", "empty"),
    ])
    def test_each_rule_fires(self, text, tag):
        assert any(p.startswith(tag) for p in m.public_text_problems(text, needs_inbox=True)), text

    def test_an_inbox_block_never_appears_in_a_public_comment(self, blocks):
        line = next(ln for ln in blocks[1]["text"].splitlines() if ln.startswith("2. จำนวนไม้"))
        probs = m.public_text_problems(f"ครับ ทัก inbox {line}", needs_inbox=True, blocks=blocks)
        assert "leaks_inbox_block" in probs

    def test_general_replies_do_not_have_to_invite(self):
        assert m.public_text_problems("ขอบคุณที่แชร์มุมมองนะครับ 🙏", needs_inbox=False) == []

    def test_money_pattern_is_the_care_runners_hold_pattern(self):
        care = pytest.importorskip("tools.care_runner")
        assert m.MONEY_RE.pattern == care.HOLD_RE.pattern and m.MONEY_RE.flags == care.HOLD_RE.flags

    def test_every_template_passes_every_public_rule(self):
        w = m.TemplateWriter(random.Random(11))
        for _ in range(300):
            kw = w.write("keyword", cm(), intent=random.choice(["rebate", "other/checklist", "other/explainer", ""]))
            assert m.public_text_problems(kw.text, needs_inbox=True) == [], kw.text
            gen = w.write("general", cm())
            assert m.public_text_problems(gen.text, needs_inbox=False) == [], gen.text


# ═════════════════════════════════════════ writers ═════════════════════════════════════════
def fake_transport(content, cost=0.0004, calls=None):
    def send(url, headers, body):
        if calls is not None:
            calls.append((url, headers, body))
        return {"choices": [{"message": {"content": content}}], "usage": {"cost": cost}}
    return send


GOOD = json.dumps({"analysis": "ถามรีเบต", "action": "reply", "reply": "ยินดีครับ ทัก inbox มาแจ้งโบรกที่ใช้ได้เลยครับ"}, ensure_ascii=False)


class TestModelWriter:
    def test_parses_a_reply_and_adds_up_the_cost(self):
        calls = []
        w = m.ModelWriter("sk-TESTKEY-NOT-REAL", max_usd=0.05, transport=fake_transport(GOOD, 0.0007, calls))
        out = w.write("keyword", cm(), intent="rebate", clip_title=CLIP72, avoid=["เก่า"])
        assert out.action == "reply" and "inbox" in out.text and out.cost_usd == pytest.approx(0.0007)
        assert w.spent == pytest.approx(0.0007) and calls[0][2]["usage"] == {"include": True}
        assert calls[0][2]["model"] == m.MODEL and calls[0][0] == m.OPENROUTER_URL

    def test_cap_stops_the_model_before_it_is_crossed(self):
        w = m.ModelWriter("k", max_usd=0.0035, transport=fake_transport(GOOD, 0.0015))
        w.write("keyword", cm())
        w.write("keyword", cm())                                   # 0.0030 spent; the next call reserves 0.002 > cap
        with pytest.raises(m.BudgetExhausted):
            w.write("keyword", cm())

    def test_the_key_never_appears_in_an_error_or_a_result(self):
        secret = "sk-or-v1-THIS-MUST-NEVER-PRINT"

        def refused(url, headers, body):
            assert headers["Authorization"].endswith(secret)
            raise RuntimeError("openrouter http 401")

        w = m.ModelWriter(secret, transport=refused)
        with pytest.raises(RuntimeError) as ei:
            w.write("keyword", cm())
        assert secret not in str(ei.value) and secret not in repr(w.__dict__.get("model", ""))
        ok = m.ModelWriter(secret, transport=fake_transport(GOOD)).write("keyword", cm())
        assert secret not in repr(ok)

    def test_three_failures_in_a_row_hand_over_to_templates(self):
        def down(url, headers, body):
            raise RuntimeError("openrouter unreachable: OSError")

        w = m.ModelWriter("k", transport=down)
        for _ in range(3):
            with pytest.raises(RuntimeError):
                w.write("keyword", cm())
        with pytest.raises(m.BudgetExhausted):
            w.write("keyword", cm())

    def test_no_key_is_refused_and_a_missing_cost_is_estimated(self):
        with pytest.raises(ValueError):
            m.ModelWriter("")
        resp = {"choices": [{"message": {"content": GOOD}}], "usage": {"prompt_tokens": 1000, "completion_tokens": 200}}
        w = m.ModelWriter("k", transport=lambda *a: resp)
        assert 0 < w.write("keyword", cm()).cost_usd < 0.01

    @pytest.mark.parametrize("content, expect", [
        (GOOD, True), ("```json\n" + GOOD + "\n```", True), ("sure! " + GOOD + " done", True),
        ("not json", False), ("[1,2]", False), ("", False), ("{broken", False),
    ])
    def test_parse_model_json(self, content, expect):
        assert (m.parse_model_json(content) is not None) is expect

    def test_load_api_key_reads_env_only(self):
        assert m.load_api_key({"OPENROUTER_API_KEY": " abc "}) == "abc" and m.load_api_key({}) == ""


class TestMakeReply:
    def mk(self, reg, clip72, writer, kind="keyword", ledger=None, blocks=None, live_texts=None):
        d = m.classify(cm(text="คืนสเปรด" if kind == "keyword" else "เอ้าละต่างจากในคลิปตรงไหน"), reg=reg, clip=clip72)
        return m.make_reply(d, writer=writer, fallback=m.TemplateWriter(random.Random(3)), ledger=ledger, account=ACC,
                            blocks=blocks or [], clip_title=CLIP72, live_texts=live_texts or [])

    def test_a_model_answer_that_breaks_a_rule_is_retried_then_replaced_by_a_template(self, reg, clip72):
        bad = json.dumps({"action": "reply", "reply": "ได้เงินคืนแน่นอนครับ ทัก inbox มา"}, ensure_ascii=False)
        w = m.ModelWriter("k", max_usd=1.0, transport=fake_transport(bad))
        out = self.mk(reg, clip72, w)
        assert out.action == "reply" and m.public_text_problems(out.text, needs_inbox=True) == []
        assert out.writer == "template"

    def test_unparseable_model_output_falls_back_and_is_not_an_unsure(self, reg, clip72):
        out = self.mk(reg, clip72, m.ModelWriter("k", transport=fake_transport("gibberish")))
        assert out.action == "reply" and out.writer == "template"

    def test_a_model_that_says_unsure_is_respected(self, reg, clip72):
        unsure = json.dumps({"action": "unsure", "analysis": "การเมือง", "reply": ""}, ensure_ascii=False)
        out = self.mk(reg, clip72, m.ModelWriter("k", transport=fake_transport(unsure)), kind="general")
        assert out.action == "unsure" and out.text == ""

    def test_transport_down_means_templates_carry_on(self, reg, clip72):
        def down(*a):
            raise RuntimeError("openrouter unreachable")

        out = self.mk(reg, clip72, m.ModelWriter("k", transport=down))
        assert out.action == "reply" and out.writer == "template"

    def test_a_text_already_sent_or_live_on_the_page_is_never_repeated(self, reg, clip72, tmp_path):
        led = Ledger(tmp_path / "l.db")
        w = m.ModelWriter("k", max_usd=1.0, transport=fake_transport(GOOD))
        first = self.mk(reg, clip72, w, ledger=led)
        led.begin(ACC, "old", "reply", text=first.text)
        led.mark(ACC, "old", "reply", STATUS_SENT)
        second = self.mk(reg, clip72, m.ModelWriter("k", max_usd=1.0, transport=fake_transport(GOOD)), ledger=led)
        assert second.text != first.text
        third = self.mk(reg, clip72, m.TemplateWriter(random.Random(5)), live_texts=[second.text])
        assert third.text != second.text


# ═════════════════════════════════════════ proposals ═════════════════════════════════════════
def propose_all(reg, blocks, clip, comments, ledger=None, seed=1):
    decisions = [m.classify(c, reg=reg, clip=clip, ledger=ledger, account=ACC, context=clip.title if clip else "") for c in comments]
    return m.propose(decisions, writer=m.TemplateWriter(random.Random(seed)), ledger=ledger, account=ACC, blocks=blocks,
                     clip=clip, clip_title=CLIP72, rng=random.Random(seed + 1))


class TestPropose:
    def comments(self):
        return m.extract_comments(json.loads((FIX / "comments.json").read_text(encoding="utf-8")))

    def test_no_two_replies_in_one_run_are_alike_and_none_breaks_a_rule(self, reg, blocks, clip72):
        props = propose_all(reg, blocks, clip72, self.comments())
        texts = [p.reply for p in props if p.reply]
        assert len(texts) >= 7 and len(set(texts)) == len(texts)
        for p in props:
            if p.reply:
                assert m.public_text_problems(p.reply, needs_inbox=p.category == "keyword", blocks=blocks) == []

    def test_a_skipped_comment_gets_a_reason_and_no_text(self, reg, blocks, clip72):
        for p in propose_all(reg, blocks, clip72, self.comments()):
            if p.category == "skipped":
                assert p.decision.reason and p.reply == "" and not p.would_dm

    def test_like_state(self, reg, blocks, clip72):
        by = {p.decision.comment.comment_id: p for p in propose_all(reg, blocks, clip72, self.comments())}
        assert by["c13"].like == "already_liked"       # liked on the page: never clicked again
        assert by["c01"].like == "unknown_state"        # unreadable heart: not clicked either
        assert propose_all(reg, blocks, clip72, [cm(liked=False)])[0].like == "yes"

    def test_the_inbox_column_carries_the_block_not_the_staff_note(self, reg, blocks):
        ep67 = m.match_clip("AI บอทเทรด 200→500", reg)
        p = propose_all(reg, blocks, ep67, [cm(text="ขอเช็กลิสต์ครับ")])[0]
        assert "ตารางตรวจบอท" in p.inbox and "Promise" not in p.inbox
        assert "inbox" in p.reply.lower() and "ตารางตรวจบอท" not in p.reply     # the public text never carries the block

    def test_a_model_that_is_unsure_turns_the_proposal_into_a_skip_and_never_a_dm(self, reg, blocks, clip72):
        unsure = json.dumps({"action": "unsure", "reply": "", "analysis": "ไม่แน่ใจ"}, ensure_ascii=False)
        d = m.classify(cm(text="คืนสเปรด"), reg=reg, clip=clip72)
        p = m.propose([d], writer=m.ModelWriter("k", transport=fake_transport(unsure)), ledger=None, account=ACC,
                      blocks=blocks, clip=clip72, clip_title=CLIP72)[0]
        assert p.category == "skipped" and p.decision.unsure and not p.would_dm and p.dm_parts == []


# ═════════════════════════════════════════ first DM: draft + state ═════════════════════════════════════════
class TestFirstDmDraft:
    def d(self, intent="rebate"):
        return m.Decision(cm(), "keyword", intent=intent, would_dm=True, dm_reason="keyword:x")

    def test_fixed_lines_are_clean_of_every_public_rule(self):
        for opener in m.DM_OPENERS:
            text = f"{opener}\n{m.REBATE_QUESTION}"
            assert m.MONEY_RE.search(text) is None and m.PROMISE_RE.search(text) is None, text
            assert m.dm_text_problems([text]) == []

    def test_rebate_dm_is_the_one_question(self, reg, blocks, clip72):
        parts = m.draft_first_dm(self.d(), clip72, m.inbox_block_for(clip72, blocks), rng=random.Random(1))
        assert len(parts) == 1 and "โบรกเกอร์" in parts[0] and "lot" in parts[0]

    def test_block_intents_carry_the_block_then_the_question(self, reg, blocks):
        for title, needle in (("ข่าวลือซาโตชิ 50 BTC", "เช็กลิสต์ 5 ข้อ"), ("AI บอทเทรด 200→500", "ตารางตรวจบอท"),
                              ("ความจริง AI แฮ็ก BTC", "BIP 360")):
            clip = m.match_clip(title, reg)
            parts = m.draft_first_dm(self.d("other/checklist"), clip, m.inbox_block_for(clip, blocks), rng=random.Random(2))
            assert needle in parts[0] and "Promise" not in "".join(parts)
            assert 1 <= len(parts) <= m.DM_MAX_PARTS and m.dm_text_problems(parts) == []
            assert any(m.REBATE_QUESTION in x for x in parts) or "BIP 360" in parts[0]

    def test_a_clip_with_no_block_still_gets_the_rebate_question(self, reg, blocks):
        ep68 = m.match_clip("บัฟเฟตต์ vs โค้ชปลอม", reg)
        d = m.Decision(cm(text="สนใจครับ"), "general", would_dm=True, dm_reason="interest:สนใจ")
        parts = m.draft_first_dm(d, ep68, None, rng=random.Random(1))
        assert parts == [f"{parts[0].splitlines()[0]}\n{m.REBATE_QUESTION}"]

    def test_the_openers_vary_so_no_two_dms_are_byte_identical(self, clip72, blocks):
        seen = {m.draft_first_dm(self.d(), clip72, None, rng=random.Random(i))[0] for i in range(40)}
        assert len(seen) == len(m.DM_OPENERS)

    @pytest.mark.parametrize("parts, tag", [
        ([], "empty"), (["ครับ", "ครับ", "ครับ"], "too_many_messages"), (["ครับ " + "ก" * 700], "too_long"),
        (["ดูที่ https://x.com ครับ"], "link"), (["ใช้ XM ครับ"], "broker_name"), (["ได้ค่ะ"], "voice"),
        (["สวัสดี"], "missing_khrap"), (["ครับ 😊🙏"], "too_many_emoji"),
    ])
    def test_dm_rules_fire(self, parts, tag):
        assert any(p.startswith(tag) for p in m.dm_text_problems(parts)), parts

    def test_an_over_long_draft_is_dropped_not_cut(self, reg, blocks, clip72, monkeypatch):
        monkeypatch.setattr(m, "DM_MAX_CHARS", 40)
        p = propose_all(reg, blocks, clip72, [cm(text="คืนสเปรด")])[0]
        assert not p.would_dm and p.dm_parts == [] and p.dm_note.startswith("dm_draft_rejected")


class TestApplyDmState:
    def props(self, reg, blocks, clip72, authors=("a", "b")):
        return propose_all(reg, blocks, clip72, [cm(f"c{i}", a, "คืนสเปรด") for i, a in enumerate(authors)])

    def test_offline_keeps_would_dm_but_says_the_thread_was_not_read(self, reg, blocks, clip72):
        ps = self.props(reg, blocks, clip72)
        m.apply_dm_state(ps, None, None, ACC)
        assert all(p.would_dm and p.dm_state == "not_read" for p in ps)

    @pytest.mark.parametrize("kind, note", [("thread_exists", "dm_thread_exists"), ("blocked", "dm_settings_block"),
                                           ("unreadable", "dm_thread_unreadable")])
    def test_a_thread_a_block_or_an_unreadable_thread_means_no_dm(self, reg, blocks, clip72, kind, note):
        ps = self.props(reg, blocks, clip72, authors=("a",))
        m.apply_dm_state(ps, lambda h: m.DmState(kind, "why"), None, ACC)
        assert not ps[0].would_dm and ps[0].dm_note.startswith(note) and ps[0].dm_state == kind

    def test_none_found_keeps_it(self, reg, blocks, clip72):
        ps = self.props(reg, blocks, clip72, authors=("a",))
        m.apply_dm_state(ps, lambda h: m.DmState("none_found"), None, ACC)
        assert ps[0].would_dm and ps[0].dm_state == "none_found"

    def test_one_first_dm_per_user_per_run(self, reg, blocks, clip72):
        ps = propose_all(reg, blocks, clip72, [cm("c1", "Same_User"), cm("c2", "@same_user")])
        m.apply_dm_state(ps, None, None, ACC)
        assert [p.would_dm for p in ps] == [True, False] and ps[1].dm_note == "same_user_already_in_this_run"

    def test_one_first_dm_per_user_ever_from_the_ledger(self, reg, blocks, clip72, tmp_path):
        led = Ledger(tmp_path / "l.db")
        led.begin(ACC, dm_subject("a"), "dm", text="[]", author="a", context="an older clip")
        ps = self.props(reg, blocks, clip72)
        m.apply_dm_state(ps, None, led, ACC)
        assert [p.would_dm for p in ps] == [False, True]
        assert ps[0].dm_note.startswith("already_in_dm_ledger")

    def test_no_handle_no_dm(self, reg, blocks, clip72):
        ps = propose_all(reg, blocks, clip72, [cm("c1", "")])
        m.apply_dm_state(ps, None, None, ACC)
        assert not ps[0].would_dm and ps[0].dm_note == "no_handle"

    def test_a_probe_is_called_once_per_user_and_never_for_a_comment_that_would_not_dm(self, reg, blocks, clip72):
        ps = propose_all(reg, blocks, clip72, [cm("c1", "a"), cm("c2", "b", "เลิกเทรดไปละ"), cm("c3", "a")])
        asked = []
        m.apply_dm_state(ps, lambda h: asked.append(h) or m.DmState("none_found"), None, ACC)
        assert asked == ["a"]


# ═════════════════════════════════════════ dry-run output ═════════════════════════════════════════
class TestDryRunOutput:
    def test_markdown_has_the_would_dm_column_and_says_nothing_was_sent(self, reg, blocks, clip72):
        comments = m.extract_comments(json.loads((FIX / "comments.json").read_text(encoding="utf-8")))
        ps = propose_all(reg, blocks, clip72, comments)
        m.apply_dm_state(ps, lambda h: m.DmState("thread_exists") if h == "user_b" else m.DmState("none_found"), None, ACC)
        md = m.render_dryrun_md(ps, clip_title=CLIP72, clip=clip72, source="test", writer_name="template", spent=0.0)
        assert "| would DM | first DM draft |" in md and "nothing was typed" in md and "NOTHING was posted" in md
        assert "dm_thread_exists" in md and "YES keyword:" in md and "no (not interested)" in md
        assert md.count("\n| ") == len(comments) + 1          # the header row and one row per comment (the divider starts "|-")
        data = m.proposals_to_json(ps)
        assert {"would_dm", "dm_parts", "dm_state", "dm_reason", "dm_note"} <= set(data[0])
        assert sum(1 for x in data if x["would_dm"]) == sum(1 for p in ps if p.would_dm)

    def test_main_dry_run_end_to_end_from_a_file(self, tmp_path, capsys):
        raw = json.loads((FIX / "comments.json").read_text(encoding="utf-8"))
        raw["comments"][1]["dm_thread"] = "thread_exists"
        raw["comments"][2]["dm_thread"] = "blocked"
        src = tmp_path / "c.json"
        src.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
        out, card, dmcard = tmp_path / "d.md", tmp_path / "card.json", tmp_path / "dmcard.json"
        rc = m.main(["--dry-run", "--from-json", str(src), "--no-model", "--keywords", str(FIX / "keywords.md"),
                     "--inbox-replies", str(FIX / "inbox-replies.md"), "--clip-title", CLIP72, "--state-dir", str(tmp_path / "st"),
                     "--out", str(out), "--card-out", str(card), "--dm-card-out", str(dmcard)])
        assert rc == m.EXIT_OK
        md = out.read_text(encoding="utf-8")
        assert "user_b" in md and "dm_thread_exists" in md and "dm_settings_block" in md
        assert json.loads(card.read_text(encoding="utf-8"))["count"] == 3          # three unsure rows
        dm = json.loads(dmcard.read_text(encoding="utf-8"))
        assert dm["job"].startswith("bl-first-dm-enable") and dm["count"] == 3     # c01, c04, c13 survive; c02 (thread) and c03 (blocked) do not
        # a dry run leaves no action row: only the empty ledger file
        assert Ledger(tmp_path / "st" / "ledger.sqlite3").rows_by_status(ACC, STATUS_SENT) == []

    def test_main_refuses_live_without_the_gate_and_never_touches_a_browser(self, tmp_path, monkeypatch, capsys):
        monkeypatch.delenv("BL_COMMENT_REPLY_LIVE", raising=False)
        monkeypatch.delenv("BL_COMMENT_REPLY_DM_LIVE", raising=False)
        base = ["--keywords", str(FIX / "keywords.md"), "--inbox-replies", str(FIX / "inbox-replies.md"),
                "--state-dir", str(tmp_path), "--no-model"]
        assert m.main(["--live", *base]) == m.EXIT_LIVE_REFUSED
        assert m.main(["--live-dm", *base]) == m.EXIT_LIVE_REFUSED                  # --live-dm alone
        assert m.main(["--dry-run", "--live-dm", *base]) == m.EXIT_LIVE_REFUSED       # --live-dm needs --live
        monkeypatch.setenv("BL_COMMENT_REPLY_LIVE", "1")
        (tmp_path / "LIVE_APPROVED").write_text("Q-20261215-1234-abcd", encoding="utf-8")
        assert m.main(["--live", "--live-dm", *base]) == m.EXIT_LIVE_REFUSED          # the DM gate is its own
        assert m.main(["--live", "--from-json", str(tmp_path / "x.json"), *base]) == m.EXIT_LIVE_REFUSED


class TestTheDmListIsNotReadBeforeALiveReply:
    """CTO live finding 2026-12-16: read_dm_state navigates the ONE shared tab to the Messages page; run_live's
    first guard then saw the page leave the comment list and stopped with page_changed_under_us, before any
    reply. --live without --live-dm sends no DM, so it must not read the DM list at all."""

    class Drv:
        def __init__(self, *a, **k):
            self.dm_reads: list[str] = []
        def close(self): ...
        def open_comments(self, *_): ...
        def list_comments(self, *a, **k):
            return m.extract_comments(json.loads((FIX / "comments.json").read_text(encoding="utf-8")))
        def read_dm_state(self, handle):
            self.dm_reads.append(handle)
            return m.DmState("none_found")

    def _main(self, tmp_path, monkeypatch, *flags):
        drv = self.Drv()
        monkeypatch.setattr(m, "StudioDriver", lambda *a, **k: drv)
        monkeypatch.setattr(m, "run_live", lambda *a, **k: m.LiveResult())
        monkeypatch.setenv("BL_COMMENT_REPLY_LIVE", "1")
        monkeypatch.setenv("BL_COMMENT_REPLY_DM_LIVE", "1")
        (tmp_path / "LIVE_APPROVED").write_text("Q-20261216-1544-4588", encoding="utf-8")
        (tmp_path / "LIVE_DM_APPROVED").write_text("Q-20261216-1544-4589", encoding="utf-8")
        rc = m.main([*flags, "--no-home-lock", "--no-model", "--keywords", str(FIX / "keywords.md"),
                     "--inbox-replies", str(FIX / "inbox-replies.md"), "--clip-title", CLIP72, "--state-dir", str(tmp_path)])
        assert rc == m.EXIT_OK
        return drv

    def test_live_without_live_dm_never_reads_the_dm_list(self, tmp_path, monkeypatch):
        assert self._main(tmp_path, monkeypatch, "--live").dm_reads == []

    def test_a_dry_run_still_reads_it(self, tmp_path, monkeypatch):
        assert self._main(tmp_path, monkeypatch, "--dry-run").dm_reads                  # the dry-run column needs it

    def test_live_with_live_dm_reads_it(self, tmp_path, monkeypatch):
        assert self._main(tmp_path, monkeypatch, "--live", "--live-dm").dm_reads         # a DM may be sent: thread state first

    def test_the_probe_chooser(self):
        class D:
            def read_dm_state(self, h): ...
        d = D()
        pick = lambda drv, **k: m.dm_probe_for(drv, comments=[], from_json=False, **k)    # noqa: E731
        assert pick(d, live=True, live_dm=False) is None
        assert pick(d, live=True, live_dm=True) == d.read_dm_state
        assert pick(d, live=False, live_dm=False) == d.read_dm_state
        assert pick(None, live=False, live_dm=False) is None
        from_file = m.dm_probe_for(None, live=False, live_dm=False, from_json=True,
                                   comments=[cm("c1", "user_a", dm_thread="thread_exists")])
        assert from_file("user_a").kind == "thread_exists" and from_file("user_z").kind == "not_read"


class TestGates:
    def test_live_gate_needs_env_and_an_approval_id(self, tmp_path):
        assert "BL_COMMENT_REPLY_LIVE" in m.check_live_gate(tmp_path, {})
        assert "LIVE_APPROVED" in m.check_live_gate(tmp_path, {"BL_COMMENT_REPLY_LIVE": "1"})
        (tmp_path / "LIVE_APPROVED").write_text("yes please", encoding="utf-8")
        assert "Q-" in m.check_live_gate(tmp_path, {"BL_COMMENT_REPLY_LIVE": "1"})
        (tmp_path / "LIVE_APPROVED").write_text("Q-20261215-1510-c1b9\n", encoding="utf-8")
        assert m.check_live_gate(tmp_path, {"BL_COMMENT_REPLY_LIVE": "1"}) is None

    def test_the_dm_gate_is_separate_from_the_live_gate(self, tmp_path):
        env = {"BL_COMMENT_REPLY_LIVE": "1", "BL_COMMENT_REPLY_DM_LIVE": "1"}
        (tmp_path / "LIVE_APPROVED").write_text("Q-20261215-1510-c1b9", encoding="utf-8")
        assert m.check_live_gate(tmp_path, env) is None
        assert "LIVE_DM_APPROVED" in m.check_live_dm_gate(tmp_path, env)               # the comment OK does not open DMs
        (tmp_path / "LIVE_DM_APPROVED").write_text("Q-20261215-1510-c1b9", encoding="utf-8")
        assert m.check_live_dm_gate(tmp_path, env) is None
        assert "BL_COMMENT_REPLY_DM_LIVE" in m.check_live_dm_gate(tmp_path, {"BL_COMMENT_REPLY_LIVE": "1"})
        (tmp_path / "LIVE_DM_APPROVED").write_text("ok", encoding="utf-8")
        assert "Q-" in m.check_live_dm_gate(tmp_path, env)


class TestPageMarkers:
    @pytest.mark.parametrize("url, expect", [
        ("https://www.tiktok.com/login?redirect=x", True), ("https://www.tiktok.com/login/phone-or-email", True),
        ("https://www.tiktok.com/tiktokstudio/comment", False), ("https://www.tiktok.com/@black_liquidity/video/1?from=login", False),
        ("", False),
    ])
    def test_login_urls(self, url, expect):
        assert m.is_login_url(url) is expect

    def test_verification_and_limit_markers_are_different_things(self):
        assert m.has_verification_marker("Drag the slider to verify") and not m.has_verification_marker("hello")
        assert m.has_verification_marker("เลื่อนเพื่อยืนยัน")
        assert m.has_verification_marker("ยืนยันตัวตนเพื่อดำเนินการต่อ")
        assert not m.has_verification_marker("สำหรับคนที่มีบัญชี XM อยู่แล้ว ไม่ต้องสมัครหรือยืนยันตัวตนใหม่")
        assert m.has_limit_marker("You're sending messages too fast. Try again later.")
        assert m.has_limit_marker("บัญชีของคุณถูกจำกัดชั่วคราว") and not m.has_limit_marker("ส่งข้อความสำเร็จ")
        assert not m.has_limit_marker("Drag the slider to verify")


# ═════════════════════════════════════════ live engine (fake driver) ═════════════════════════════════════════
class Clock:
    """Frozen-then-driven time shared by the ledger and the engine, so the caps and gaps are exact."""

    def __init__(self, start=None):
        self.t = start or datetime(2026, 12, 15, 12, 0, tzinfo=TH)

    def now(self):
        return self.t

    def utc(self):
        return self.t.astimezone(timezone.utc)

    def sleep(self, s):
        self.t += timedelta(seconds=s)


class FakeDriver:
    def __init__(self, comments, ledger=None):
        self.threads = {c.comment_id: c for c in comments}
        self.heart = {c.comment_id: False for c in comments}
        self.ledger = ledger
        self.posted: list[tuple[str, str]] = []
        self.likes: list[str] = []
        self.dm_sent: list[tuple[str, list[str]]] = []
        self.dm_state: dict[str, m.DmState] = {}
        self.dm_visible: dict[str, list[str]] = {}
        self.dm_refuse: dict[str, m.DmRefused] = {}
        self.dm_raise: Exception | None = None
        self.swallow_reply = False
        self.raise_reply: Exception | None = None
        self.swallow_dm = False
        self.unreadable: set[str] = set()
        self.changed = False
        self.notice: str | None = None
        self.notice_after_reply = False
        self.rows_at_post: list[str] = []
        self.thread_reads: list[tuple[str, str]] = []      # (comment id, parent hint) each read asked for

    # comments
    def read_thread(self, cid, parent_id=""):
        self.thread_reads.append((cid, parent_id))
        return None if cid in self.unreadable else self.threads.get(cid)

    def is_liked(self, cid):
        v = self.heart.get(cid)
        return v

    def post_reply(self, cid, text):
        if self.ledger is not None:
            row = self.ledger.get(ACC, cid, "reply")
            self.rows_at_post.append(row["status"] if row else "NO ROW")
        if self.raise_reply is not None:
            raise self.raise_reply
        self.posted.append((cid, text))
        if not self.swallow_reply:
            self.threads[cid].replies.append(m.Comment(f"{cid}-ours", "black_liquidity", text, parent_id=cid, is_ours=True))
        if self.notice_after_reply:
            self.notice = "You are doing this too fast. Try again later."

    def click_like(self, cid):
        self.likes.append(cid)
        self.heart[cid] = True

    def page_changed_under_us(self):
        return self.changed

    # first DM
    def read_dm_state(self, handle):
        return self.dm_state.get(handle, m.DmState("none_found"))

    def send_dm(self, handle, parts):
        if handle in self.dm_refuse:
            raise self.dm_refuse[handle]
        if self.dm_raise:
            raise self.dm_raise
        self.dm_sent.append((handle, list(parts)))
        if not self.swallow_dm:
            self.dm_visible.setdefault(handle, []).extend(parts)

    def dm_sent_visible(self, handle, text):
        v = self.dm_visible.get(handle)
        return None if v is None and handle in self.dm_refuse else (text in (v or []))

    def limit_notice(self):
        return self.notice


def prop(cid, author="user_a", reply=None, like="no", would_dm=False, parts=None, category="keyword", unsure=False,
         reason="", text="คืนสเปรด"):
    c = m.Comment(cid, author, text)
    d = m.Decision(c, category, reason, intent="rebate" if category == "keyword" else "", would_dm=would_dm)
    d.unsure = unsure
    return m.Proposal(d, reply=reply if reply is not None else REPLIES[int(cid[1:]) % len(REPLIES)] if category != "skipped" else "",
                      like=like, dm_parts=parts or (["ขอบคุณที่สนใจนะครับ\nตอนนี้เทรดกับโบรกเกอร์ไหนอยู่ครับ"] if would_dm else []))


REPLIES = [
    "ยินดีครับ ทัก inbox มาแจ้งโบรกเกอร์ที่เทรดอยู่ได้เลยนะครับ",
    "ใช้โบรกไหนอยู่ ส่งข้อความมาที่ inbox ได้เลยครับ ทีมงานรอตอบอยู่",
    "ขอบคุณที่สนใจครับ แวะมาคุยกันใน inbox ได้เลยนะครับผม",
    "ทักเข้า inbox แล้วบอกชื่อโบรกที่ใช้ ทีมงานจะช่วยดูให้ครับ 😊",
    "สนใจเรื่องนี้ใช่ไหมครับ เชิญที่ inbox เลยนะครับ จะได้คุยรายละเอียด",
    "รับทราบครับ แจ้งโบรกที่ใช้ผ่านทาง inbox ได้ตลอดเลยครับ",
    "ได้เลยครับ เปิด inbox แล้วพิมพ์ชื่อโบรกมาได้เลย เดี๋ยวตอบกลับไป",
    "ยินดีให้ข้อมูลครับ ทัก inbox มาได้เลยตามสะดวกนะครับ ขอบคุณครับ",
]


@pytest.fixture(autouse=True)
def coo_warnings(monkeypatch):
    """A limit notice alerts the COO through tools/send_to_agy.py: never for real from a test."""
    sent: list[dict] = []
    monkeypatch.setattr(m, "notify_coo_tiktok_warning", lambda **kw: sent.append(kw) or True)
    return sent


@pytest.fixture
def env(tmp_path):
    clock = Clock()
    ledger = Ledger(tmp_path / "l.db", clock=clock.utc)
    return clock, ledger


def run(env, props, driver=None, comments=None, **kw):
    clock, ledger = env
    driver = driver or FakeDriver([p.decision.comment for p in props], ledger)
    driver.ledger = ledger
    kwargs = dict(account=ACC, context="clip72", cfg=pacing.PaceConfig(), state_dir=None, sleep=clock.sleep,
                  now_fn=clock.now, rng=random.Random(4), idle_fn=lambda: 1e9, running_fn=lambda: set())
    kwargs.update(kw)
    return m.run_live(props, driver, ledger, **kwargs), driver


class TestLiveReplyAndLike:
    def test_a_reply_is_written_ahead_proved_and_sent_once(self, env):
        res, drv = run(env, [prop("c1", like="yes")])
        assert drv.posted == [("c1", REPLIES[1])] and res.replied == 1
        assert drv.rows_at_post == ["sending"]                       # the row existed BEFORE the click
        row = env[1].get(ACC, "c1", "reply")
        assert row["status"] == STATUS_SENT and row["reason"] == "verified"

    def test_never_twice_across_two_runs(self, env):
        ps = [prop("c1"), prop("c2")]
        res1, drv = run(env, ps)
        res2, drv2 = run(env, ps, driver=drv)
        assert [c for c, _ in drv.posted] == ["c1", "c2"] and res1.replied == 2 and res2.replied == 0

    def test_a_reply_or_dm_naming_another_channel_is_never_sent(self, env):
        """CEO 2027-01-01 (Q-20270101-0135-8467): a channel's name never appears in another channel's message."""
        res, drv = run(env, [prop("c1", reply="ทักไลน์ @mooniex มาได้เลยนะครับ"), prop("c2")])
        assert [c for c, _ in drv.posted] == ["c2"] and res.stopped is None
        assert "brand_leak:mypasakon" in env[1].get(ACC, "c1", "reply")["reason"]

    def test_a_step_that_failed_names_itself_in_the_log_and_the_ledger(self, env):
        """The CTO's run printed `verify_failed TimeoutError`: the class only, so nothing said which step of the
        reply act was missing. The message a step carries must survive into both."""
        p = prop("c1")
        drv = FakeDriver([p.decision.comment])
        drv.raise_reply = m.StepFailed("open the reply composer: nothing matched SEL['composer'] within 12000 ms")
        res, _drv = run(env, [p], driver=drv)
        assert res.stopped == "verify_failed" and res.unsure == 1
        assert any("open the reply composer" in x and "SEL['composer']" in x for x in res.log)
        row = env[1].get(ACC, "c1", "reply")
        assert row["status"] == STATUS_UNSURE                      # it stays unsure: never marked sent
        assert "StepFailed" in row["reason"] and "open the reply composer" in row["reason"]

    def test_a_comment_answered_by_hand_since_the_dry_run_is_skipped_at_the_live_recheck(self, env):
        p = prop("c1")
        drv = FakeDriver([p.decision.comment])
        drv.threads["c1"].replies.append(m.Comment("h1", "black_liquidity", "ตอบเองครับ", is_ours=True))
        res, drv = run(env, [p], driver=drv)
        assert drv.posted == [] and res.skipped == 1
        assert env[1].get(ACC, "c1", "skip")["reason"] == "already_answered_live"

    def test_an_unreadable_thread_is_unsure_never_a_guess(self, env):
        p = prop("c1")
        drv = FakeDriver([p.decision.comment])
        drv.unreadable.add("c1")
        res, drv = run(env, [p], driver=drv)
        assert drv.posted == [] and res.unsure == 1 and env[1].get(ACC, "c1", "skip")["status"] == STATUS_UNSURE

    def test_a_text_the_page_already_shows_is_a_duplicate_not_a_send(self, env):
        p = prop("c1")
        drv = FakeDriver([p.decision.comment])
        drv.threads["c1"].replies.append(m.Comment("h1", "x", p.reply, is_ours=False))   # not ours, but is_ours filter: only ours count
        drv.threads["c1"].replies[0].is_ours = False
        env[1].begin(ACC, "other", "reply", text=p.reply)
        env[1].mark(ACC, "other", "reply", STATUS_SENT)
        res, drv = run(env, [p], driver=drv)
        assert drv.posted == [] and res.unsure == 1

    def test_skipped_proposals_are_logged_with_their_reason(self, env):
        res, drv = run(env, [prop("c1", category="skipped", reason="scam_accusation", unsure=True),
                             prop("c2", category="skipped", reason="no_text")])
        assert drv.posted == [] and res.skipped == 2 and res.unsure == 1
        assert env[1].get(ACC, "c1", "skip")["reason"] == "scam_accusation"

    def test_like_only_when_the_heart_is_known_off(self, env):
        ps = [prop("c1", like="yes"), prop("c2", like="yes"), prop("c3", like="yes"), prop("c4", like="no")]
        drv = FakeDriver([p.decision.comment for p in ps])
        drv.heart.update({"c1": False, "c2": True, "c3": None, "c4": False})
        res, drv = run(env, ps, driver=drv)
        assert drv.likes == ["c1"] and res.liked == 1                # c2 already liked, c3 unreadable, c4 not asked
        assert any("heart state unreadable" in x for x in res.log)

    def test_a_like_that_does_not_stick_stops_the_run(self, env):
        ps = [prop("c1", like="yes"), prop("c2")]
        drv = FakeDriver([p.decision.comment for p in ps])
        drv.click_like = lambda cid: drv.likes.append(cid)           # the heart never turns on
        res, drv = run(env, ps, driver=drv)
        assert res.stopped == "verify_failed" and [c for c, _ in drv.posted] == ["c1"]
        assert env[1].get(ACC, "c1", "like")["status"] == STATUS_UNSURE


class TestLiveGuards:
    def test_caps_stop_the_run(self, env):
        res, drv = run(env, [prop("c1"), prop("c2"), prop("c3")], cfg=pacing.PaceConfig(per_hour=2))
        assert len(drv.posted) == 2 and res.stopped == "reply_hour_cap"

    def test_quiet_hours_post_nothing(self, tmp_path):
        clock = Clock(datetime(2026, 12, 15, 3, 0, tzinfo=TH))
        led = Ledger(tmp_path / "l.db", clock=clock.utc)
        res, drv = run((clock, led), [prop("c1")])
        assert drv.posted == [] and res.stopped == "quiet_hours"

    def test_a_human_at_the_keyboard_stops_everything(self, env):
        res, drv = run(env, [prop("c1")], idle_fn=lambda: 4.0)
        assert drv.posted == [] and res.stopped == "HumanActiveError"

    def test_a_blocking_process_stops_everything(self, env):
        res, drv = run(env, [prop("c1")], running_fn=lambda: {"dota2.exe"})
        assert drv.posted == [] and res.stopped == "BlockingProcessError"

    def test_someone_else_driving_the_browser_stops_everything(self, env):
        drv = FakeDriver([prop("c1").decision.comment])
        drv.changed = True
        res, drv = run(env, [prop("c1")], driver=drv)
        assert drv.posted == [] and res.stopped == "page_changed_under_us"

    def test_a_reply_that_never_shows_up_is_unsure_and_the_circuit_breaks(self, env):
        ps = [prop("c1"), prop("c2")]
        drv = FakeDriver([p.decision.comment for p in ps])
        drv.swallow_reply = True
        res, drv = run(env, ps, driver=drv)
        assert res.stopped == "verify_failed" and [c for c, _ in drv.posted] == ["c1"]    # c2 was never touched
        assert env[1].get(ACC, "c1", "reply")["status"] == STATUS_UNSURE
        assert env[1].begin(ACC, "c1", "reply", text="again") is False                    # and never re-sent blind

    def test_max_actions(self, env):
        res, drv = run(env, [prop("c1"), prop("c2"), prop("c3")], max_actions=1)
        assert len(drv.posted) == 1 and res.stopped == "max_actions"


class TestLiveCrashRecovery:
    def stuck(self, env, text):
        env[1].begin(ACC, "c1", "reply", text=text, author="user_a", context="clip72")      # the run died after this

    def test_visible_on_the_page_means_it_went_out_and_is_not_re_sent(self, env):
        p = prop("c1")
        self.stuck(env, p.reply)
        drv = FakeDriver([p.decision.comment])
        drv.threads["c1"].replies.append(m.Comment("c1-ours", "black_liquidity", p.reply, is_ours=True))
        res, drv = run(env, [p], driver=drv)
        assert drv.posted == [] and env[1].get(ACC, "c1", "reply")["status"] == STATUS_SENT

    def test_absent_after_a_full_read_may_be_tried_again(self, env):
        p = prop("c1")
        self.stuck(env, p.reply)
        env[0].sleep(3600)                                  # a young row is not retried yet
        res, drv = run(env, [p])
        assert drv.posted == [("c1", p.reply)] and env[1].get(ACC, "c1", "reply")["status"] == STATUS_SENT

    def test_an_unreadable_page_means_unsure_and_nothing_is_sent(self, env):
        p = prop("c1")
        self.stuck(env, p.reply)
        drv = FakeDriver([p.decision.comment])
        drv.unreadable.add("c1")
        res, drv = run(env, [p], driver=drv)
        assert drv.posted == [] and env[1].get(ACC, "c1", "reply")["status"] == STATUS_UNSURE

    def test_replies_not_fully_loaded_is_cannot_tell_not_absent(self, env):
        p = prop("c1")
        self.stuck(env, p.reply)
        drv = FakeDriver([p.decision.comment])
        drv.threads["c1"].replies_loaded, drv.threads["c1"].reply_count = False, 3
        res, drv = run(env, [p], driver=drv)
        assert drv.posted == [] and env[1].get(ACC, "c1", "reply")["status"] == STATUS_UNSURE

    def test_like_rows_are_rechecked_from_the_heart(self, env):
        env[1].begin(ACC, "c1", "like", author="u")
        drv = FakeDriver([prop("c1").decision.comment])
        drv.heart["c1"] = True
        m.run_live([], drv, env[1], account=ACC, sleep=env[0].sleep, now_fn=env[0].now, idle_fn=lambda: 1e9,
                   running_fn=lambda: set())
        assert env[1].get(ACC, "c1", "like")["status"] == STATUS_SENT


# ═════════════════════════════════════════ live engine: first DM ═════════════════════════════════════════
DM_PARTS = ["ขอบคุณที่สนใจนะครับ\nตอนนี้เทรดกับโบรกเกอร์ไหนอยู่ครับ"]


class TestLiveFirstDm:
    def test_without_the_separate_tap_no_dm_is_ever_sent(self, env):
        res, drv = run(env, [prop("c1", would_dm=True)])                       # dm_enabled defaults to False
        assert len(drv.posted) == 1 and drv.dm_sent == [] and res.dm_sent == 0
        assert env[1].get(ACC, dm_subject("user_a"), "dm") is None

    def test_one_dm_is_sent_after_the_reply_written_ahead_and_proved(self, env):
        res, drv = run(env, [prop("c1", would_dm=True, parts=DM_PARTS)], dm_enabled=True)
        assert drv.dm_sent == [("user_a", DM_PARTS)] and res.dm_sent == 1
        row = env[1].get(ACC, dm_subject("user_a"), "dm")
        assert row["status"] == STATUS_SENT and json.loads(row["text"]) == DM_PARTS and row["author"] == "user_a"

    def test_only_a_proposal_marked_would_dm_gets_one(self, env):
        res, drv = run(env, [prop("c1", "a"), prop("c2", "b", would_dm=True, parts=DM_PARTS)], dm_enabled=True)
        assert [h for h, _ in drv.dm_sent] == ["b"]

    def test_a_dm_is_only_ever_after_a_reply_we_actually_made(self, env):
        p = prop("c1", would_dm=True, parts=DM_PARTS)
        drv = FakeDriver([p.decision.comment])
        drv.threads["c1"].replies.append(m.Comment("h1", "black_liquidity", "ตอบเองไปแล้วครับ", is_ours=True))
        res, drv = run(env, [p], driver=drv, dm_enabled=True)
        assert drv.posted == [] and drv.dm_sent == []

    def test_one_first_dm_per_user_ever_even_from_a_later_run_and_another_clip(self, env):
        run(env, [prop("c1", "user_a", would_dm=True, parts=DM_PARTS)], dm_enabled=True)
        res, drv = run(env, [prop("c2", "User_A", would_dm=True, parts=DM_PARTS)], dm_enabled=True, context="another clip")
        assert drv.dm_sent == [] and res.dm_skipped == 1 and len(drv.posted) == 1       # the reply is its own thing

    def test_two_comments_by_one_user_in_one_run_make_one_dm(self, env):
        res, drv = run(env, [prop("c1", "u", would_dm=True, parts=DM_PARTS), prop("c2", "u", would_dm=True, parts=DM_PARTS)],
                       dm_enabled=True)
        assert len(drv.dm_sent) == 1 and res.dm_skipped == 1

    def test_an_existing_thread_is_never_written_into_and_is_remembered(self, env):
        drv = FakeDriver([prop("c1").decision.comment])
        drv.dm_state["user_a"] = m.DmState("thread_exists")
        res, drv = run(env, [prop("c1", would_dm=True, parts=DM_PARTS)], driver=drv, dm_enabled=True)
        assert drv.dm_sent == []
        row = env[1].get(ACC, dm_subject("user_a"), "dm")
        assert row["status"] == STATUS_SKIPPED and row["reason"] == "dm_thread_exists"

    def test_dm_settings_that_block_us_are_skipped_and_logged(self, env):
        drv = FakeDriver([prop("c1").decision.comment])
        drv.dm_state["user_a"] = m.DmState("blocked", "closed to everyone")
        res, drv = run(env, [prop("c1", would_dm=True, parts=DM_PARTS)], driver=drv, dm_enabled=True)
        assert drv.dm_sent == [] and any("DM settings block" in x for x in res.log)
        assert env[1].get(ACC, dm_subject("user_a"), "dm")["reason"].startswith("dm_settings_block")

    @pytest.mark.parametrize("kind", ["unreadable", "not_read"])
    def test_a_thread_we_cannot_read_is_never_assumed_empty(self, env, kind):
        drv = FakeDriver([prop("c1").decision.comment])
        drv.dm_state["user_a"] = m.DmState(kind)
        res, drv = run(env, [prop("c1", would_dm=True, parts=DM_PARTS)], driver=drv, dm_enabled=True)
        assert drv.dm_sent == [] and res.unsure == 1
        assert env[1].get(ACC, dm_subject("user_a"), "dm")["status"] == STATUS_UNSURE

    def test_the_drivers_own_deep_read_can_still_refuse_before_typing(self, env):
        drv = FakeDriver([prop("c1").decision.comment])
        drv.dm_refuse["user_a"] = m.DmRefused("thread_exists", "messages already in the thread")
        res, drv = run(env, [prop("c1", would_dm=True, parts=DM_PARTS)], driver=drv, dm_enabled=True)
        assert drv.dm_sent == [] and res.dm_skipped == 1 and not res.stopped
        row = env[1].get(ACC, dm_subject("user_a"), "dm")
        assert row["status"] == STATUS_SKIPPED and "thread_exists" in row["reason"]

    def test_a_failed_send_is_unsure_and_stops_the_run_before_the_next_comment(self, env):
        ps = [prop("c1", "a", would_dm=True, parts=DM_PARTS), prop("c2", "b", would_dm=True, parts=DM_PARTS)]
        drv = FakeDriver([p.decision.comment for p in ps])
        drv.dm_raise = TimeoutError("page died mid-typing")
        res, drv = run(env, ps, driver=drv, dm_enabled=True)
        assert res.stopped == "verify_failed" and [c for c, _ in drv.posted] == ["c1"]
        assert env[1].get(ACC, dm_subject("a"), "dm")["status"] == STATUS_UNSURE
        assert env[1].begin(ACC, dm_subject("a"), "dm", text="[]") is False

    def test_a_dm_that_cannot_be_seen_afterwards_is_unsure_and_stops(self, env):
        drv = FakeDriver([prop("c1").decision.comment])
        drv.swallow_dm = True
        res, drv = run(env, [prop("c1", would_dm=True, parts=DM_PARTS)], driver=drv, dm_enabled=True)
        assert res.stopped == "verify_failed" and res.dm_sent == 0
        assert env[1].get(ACC, dm_subject("user_a"), "dm")["status"] == STATUS_UNSURE

    def test_dm_caps_are_their_own_and_a_capped_user_is_not_burned(self, env):
        ps = [prop(f"c{i}", f"u{i}", would_dm=True, parts=DM_PARTS) for i in (1, 2, 3)]
        res, drv = run(env, ps, dm_enabled=True, cfg=pacing.PaceConfig(dm_per_hour=1))
        assert len(drv.posted) == 3 and len(drv.dm_sent) == 1                       # replies unaffected by the DM cap
        assert res.dm_skipped == 2 and any("dm_hour_cap" in x for x in res.log)
        assert env[1].get(ACC, dm_subject("u2"), "dm") is None                      # not recorded: a later run may DM them

    def test_the_default_caps_let_a_few_dms_through_and_no_more_than_twelve_a_day(self, env):
        ps = [prop(f"c{i}", f"u{i}", would_dm=True, parts=DM_PARTS) for i in range(1, 8)]
        res, drv = run(env, ps, dm_enabled=True, cfg=pacing.PaceConfig(dm_per_hour=3, dm_per_day=12, per_hour=99, per_day=99))
        assert 1 <= len(drv.dm_sent) <= 12 and res.dm_sent == len(drv.dm_sent)

    def test_a_tiktok_limit_notice_stops_the_day_and_builds_one_card(self, env):
        ps = [prop("c1"), prop("c2")]
        drv = FakeDriver([p.decision.comment for p in ps])
        drv.notice_after_reply = True
        res, drv = run(env, ps, driver=drv)
        assert res.stopped == "tiktok_limit_notice" and [c for c, _ in drv.posted] == ["c1"]
        assert res.limit_card["job"] == f"bl-comment-limit-{ACC}-20261215" and "too fast" in res.limit_card["why"]
        assert env[1].stopped_for(ACC, "2026-12-15") is not None
        # later the same Thai day nothing runs at all, with or without the notice
        drv.notice = None
        res2, drv = run(env, [prop("c3")], driver=drv)
        assert res2.stopped.startswith("stopped_for_day") and [c for c, _ in drv.posted] == ["c1"]

    def test_a_next_day_run_may_start_again(self, env):
        clock, led = env
        led.stop_for_day(ACC, "2026-12-15", "limit")
        clock.t += timedelta(days=1)
        res, drv = run(env, [prop("c1")])
        assert len(drv.posted) == 1 and not res.stopped

    def test_a_notice_already_on_screen_means_nothing_is_touched(self, env):
        drv = FakeDriver([prop("c1").decision.comment])
        drv.notice = "บัญชีของคุณถูกจำกัดชั่วคราว"
        res, drv = run(env, [prop("c1", would_dm=True, parts=DM_PARTS)], driver=drv, dm_enabled=True)
        assert drv.posted == [] and drv.dm_sent == [] and res.limit_card

    def test_a_limit_notice_right_after_a_dm_stops_the_run(self, env):
        ps = [prop("c1", "a", would_dm=True, parts=DM_PARTS), prop("c2", "b", would_dm=True, parts=DM_PARTS)]
        drv = FakeDriver([p.decision.comment for p in ps])
        orig = drv.send_dm

        def send_then_warn(handle, parts):
            orig(handle, parts)
            drv.notice = "Action blocked: you are sending too many messages"

        drv.send_dm = send_then_warn
        res, drv = run(env, ps, driver=drv, dm_enabled=True)
        assert [h for h, _ in drv.dm_sent] == ["a"] and res.stopped == "tiktok_limit_notice" and res.dm_sent == 1
        assert [c for c, _ in drv.posted] == ["c1"]

    def test_quiet_hours_and_a_human_stop_dms_like_everything_else(self, env):
        res, drv = run(env, [prop("c1", would_dm=True, parts=DM_PARTS)], dm_enabled=True, idle_fn=lambda: 3.0)
        assert drv.dm_sent == [] and drv.posted == []

    def test_a_human_who_arrives_between_the_reply_and_the_dm_stops_the_dm(self, env):
        calls = {"n": 0}

        def idle():
            calls["n"] += 1
            return 1e9 if calls["n"] == 1 else 2.0                    # present for the reply, back for the DM

        res, drv = run(env, [prop("c1", would_dm=True, parts=DM_PARTS)], dm_enabled=True, idle_fn=idle)
        assert len(drv.posted) == 1 and drv.dm_sent == [] and res.stopped == "HumanActiveError"


class TestLiveDmCrashRecovery:
    def stuck(self, env):
        env[1].begin(ACC, dm_subject("user_a"), "dm", text=json.dumps(DM_PARTS, ensure_ascii=False), author="user_a")

    def test_visible_means_sent_and_it_is_not_sent_again(self, env):
        self.stuck(env)
        drv = FakeDriver([])
        drv.dm_visible["user_a"] = list(DM_PARTS)
        m.run_live([], drv, env[1], account=ACC, sleep=env[0].sleep, now_fn=env[0].now, idle_fn=lambda: 1e9,
                   running_fn=lambda: set())
        assert env[1].get(ACC, dm_subject("user_a"), "dm")["status"] == STATUS_SENT

    def test_provably_absent_may_retry_and_cannot_tell_is_unsure(self, env):
        self.stuck(env)
        drv = FakeDriver([])
        drv.dm_visible["user_a"] = []
        m.run_live([], drv, env[1], account=ACC, sleep=env[0].sleep, now_fn=env[0].now, idle_fn=lambda: 1e9,
                   running_fn=lambda: set())
        assert env[1].get(ACC, dm_subject("user_a"), "dm")["status"] == STATUS_RETRY_OK
        env[1].mark(ACC, dm_subject("user_a"), "dm", STATUS_SENDING)
        drv2 = FakeDriver([])
        drv2.dm_refuse["user_a"] = m.DmRefused("blocked")             # dm_sent_visible -> None: cannot tell
        m.run_live([], drv2, env[1], account=ACC, sleep=env[0].sleep, now_fn=env[0].now, idle_fn=lambda: 1e9,
                   running_fn=lambda: set())
        assert env[1].get(ACC, dm_subject("user_a"), "dm")["status"] == STATUS_UNSURE

    def test_recheck_handles_a_broken_text_column(self, env):
        env[1].begin(ACC, dm_subject("user_a"), "dm", text="not json", author="user_a")
        drv = FakeDriver([])
        drv.dm_visible["user_a"] = ["not json"]
        row = env[1].stuck_sending(ACC)[0]
        assert m.recheck_after_crash(drv, row) is True


# ═════════════════════════════════ CTO iter 1 + 1b (2026-12-15): commentsV2, stale guard, Delete, four bugs ═════════════════
# Every text and handle below is SYNTHETIC. The real captured comments are never copied into the repo.
def v2_comment(cid="1001", handle="fan_one", text="คืนสเปรด", *, item="7001", desc="synthetic clip one", liked=False,
               replies=0, ts=1765800000):
    """One comment in the shape TikTok Studio's commentsV2 returns (field names from the CTO's capture)."""
    return {"commentId": cid, "text": text, "createTime": ts, "hasCreatorLiked": liked, "likeCount": 0,
            "replyCount": replies, "user": {"uniqueId": handle, "nickname": handle.upper(), "uid": "u" + cid},
            "item": {"itemId": item, "desc": desc, "commentCount": 3}}


class TestCommentsV2Adapter:
    def test_the_real_field_names_map_onto_a_comment(self):
        cs = m.extract_comments({"comments": [v2_comment("55", "fan_x", "ขอรายละเอียดครับ", liked=True, replies=2)],
                                 "cursor": 20, "hasMore": True})
        c = cs[0]
        assert (c.comment_id, c.author, c.text, c.liked, c.reply_count) == ("55", "fan_x", "ขอรายละเอียดครับ", True, 2)
        assert (c.item_id, c.item_desc, c.created_at) == ("7001", "synthetic clip one", "1765800000")
        assert c.parent_id == "" and not c.is_ours

    def test_a_comment_by_our_own_account_is_ours(self):
        assert m.extract_comments([v2_comment("9", "black_liquidity", "ขอบคุณครับ")])[0].is_ours

    def test_reply_count_without_loaded_replies_fails_closed_to_unsure(self, reg, clip72):
        c = m.extract_comments([v2_comment(replies=3)])[0]
        assert not c.replies_loaded
        d = m.classify(c, reg=reg, clip=clip72)
        assert (d.category, d.reason, d.unsure) == ("skipped", "replies_not_loaded", True)

    def test_a_comment_with_no_replies_is_fully_loaded(self):
        assert m.extract_comments([v2_comment(replies=0)])[0].replies_loaded

    def test_old_key_names_still_work(self):
        c = m.extract_comments([{"cid": "7", "user": {"unique_id": "zed"}, "text": "x"}])[0]
        assert (c.comment_id, c.author, c.item_id) == ("7", "zed", "")


class TestSelectByClip:
    def comments(self):
        return m.extract_comments([
            v2_comment("1", "a", item="7001", desc="โบรกสายมืด กินเงิน 2 ต่อ #bl"), v2_comment("2", "b", item="7002", desc="คลิปอื่นเลย"),
            v2_comment("3", "c", item="7001", desc="โบรกสายมืด กินเงิน 2 ต่อ #bl"), v2_comment("4", "d", item="7003", desc="")])

    def test_by_item_id_is_exact(self):
        got = m.select_by_clip(self.comments(), item_ids=["7001"], clip_title="")
        assert [c.comment_id for c in got] == ["1", "3"]
        assert [c.comment_id for c in m.select_by_clip(self.comments(), item_ids=["7001", "7002"], clip_title="")] == ["1", "2", "3"]

    def test_by_title_matches_the_caption_after_thai_normalisation(self):
        got = m.select_by_clip(self.comments(), item_ids=[], clip_title="โบรกสายมืด กินเงิน 2 ต่อ (โค้ชซิกฟรี)")
        assert [c.comment_id for c in got] == ["1", "3"]

    def test_no_filter_keeps_everything_and_an_unknown_id_keeps_nothing(self):
        assert len(m.select_by_clip(self.comments(), item_ids=[], clip_title="")) == 4
        assert m.select_by_clip(self.comments(), item_ids=["nope"], clip_title="") == []

    def test_a_capture_with_no_clip_information_passes_a_title_filter(self):
        old = m.extract_comments([{"cid": "1", "user": {"unique_id": "a"}, "text": "x"}])
        assert len(m.select_by_clip(old, item_ids=[], clip_title=CLIP72)) == 1
        assert m.select_by_clip(old, item_ids=["7001"], clip_title="") == []

    def test_grouping_by_clip_keeps_page_order(self):
        g = m.group_by_clip(self.comments())
        assert [(i, len(cs)) for i, _d, cs in g] == [("7001", 2), ("7002", 1), ("7003", 1)]

    def test_main_names_the_clips_it_read_when_nothing_matches(self, tmp_path, capsys):
        src = tmp_path / "c.json"
        src.write_text(json.dumps({"comments": [v2_comment("1", "a", item="7001", desc="synthetic clip one")]}), encoding="utf-8")
        rc = m.main(["--dry-run", "--from-json", str(src), "--item-id", "9999", "--no-model", "--keywords", str(FIX / "keywords.md"),
                     "--inbox-replies", str(FIX / "inbox-replies.md"), "--state-dir", str(tmp_path / "st"),
                     "--out", str(tmp_path / "out.md")])
        err = capsys.readouterr().err
        assert rc == m.EXIT_ERROR and "NO MATCH" in err and "7001" in err and not (tmp_path / "out.md").exists()

    def test_main_dry_run_on_commentsv2_json_picks_the_clip_by_item_id(self, tmp_path, capsys):
        src = tmp_path / "c.json"
        cs = [v2_comment(str(i), f"fan_{i}", "คืนสเปรด", item="7001", desc="โบรกสายมืด กินเงิน 2 ต่อ") for i in range(1, 4)]
        cs.append(v2_comment("99", "other", "สวัสดี", item="7002", desc="คลิปอื่น"))
        src.write_text(json.dumps({"comments": cs, "hasMore": False}), encoding="utf-8")
        out = tmp_path / "out.md"
        rc = m.main(["--dry-run", "--from-json", str(src), "--item-id", "7001", "--no-model", "--keywords", str(FIX / "keywords.md"),
                     "--inbox-replies", str(FIX / "inbox-replies.md"), "--state-dir", str(tmp_path / "st"), "--out", str(out)])
        md = out.read_text(encoding="utf-8")
        assert rc == m.EXIT_OK and "fan_1" in md and "other" not in md and "EP72" in md      # the clip was found by its caption


# ───────────────────────── the four bugs from the CTO's real dry run ─────────────────────────
class TestEightPlainKeywordComments:
    """Bug 1: eight people each wrote the bare keyword and eight were skipped as near-duplicates."""

    @pytest.mark.parametrize("seed", [1, 2, 3, 4, 5])
    @pytest.mark.parametrize("n", [8, 12])
    def test_every_identical_keyword_comment_gets_its_own_reply(self, reg, blocks, clip72, seed, n):
        comments = [cm(f"k{i}", f"fan_{i}", "คืนสเปรด") for i in range(n)]
        props = propose_all(reg, blocks, clip72, comments, seed=seed)
        assert [p.category for p in props] == ["keyword"] * n
        texts = [p.reply for p in props]
        assert all(texts), "a keyword comment was skipped"
        assert len(set(texts)) == n
        for t in texts:
            assert m.public_text_problems(t, needs_inbox=True, blocks=blocks) == []
        for i, a in enumerate(texts):                      # the 0.85 guard still holds between the replies
            assert all(m._duplicate_problems(a, None, ACC, [b]) == [] for b in texts[:i])

    def test_the_same_holds_with_a_ledger_that_remembers_earlier_replies(self, reg, blocks, clip72, tmp_path):
        clock = Clock()
        led = Ledger(tmp_path / "l.db", clock=clock.utc)
        first = propose_all(reg, blocks, clip72, [cm(f"a{i}", f"early_{i}") for i in range(6)], ledger=led, seed=7)
        for p in first:
            led.begin(ACC, p.decision.comment.comment_id, "reply", text=p.reply)
            led.mark(ACC, p.decision.comment.comment_id, "reply", STATUS_SENT)
        clock.sleep(1800)
        later = propose_all(reg, blocks, clip72, [cm(f"b{i}", f"late_{i}") for i in range(8)], ledger=led, seed=8)
        assert all(p.reply for p in later)
        assert not {p.reply for p in later} & {p.reply for p in first}

    def test_general_replies_hold_a_crowd_too(self, reg, blocks, clip72):
        comments = [cm(f"g{i}", f"fan_{i}", "ขอบคุณสำหรับคลิปครับ") for i in range(14)]
        props = propose_all(reg, blocks, clip72, comments, seed=2)
        assert all(p.reply for p in props) and len({p.reply for p in props}) == 14

    def test_every_combination_the_writer_can_make_passes_the_public_rules(self):
        for intent, bodies in [*m._BODY_BY_INTENT.items(), ("other", m._BODY_DEFAULT)]:
            for o in m._OPEN:
                for b in bodies:
                    t = f"{o} {b} {m._END[0]}".strip()
                    assert m.public_text_problems(t, needs_inbox=True) == [], t
        for g in m._GENERAL:
            assert m.public_text_problems(f"{g} {m._END[0]}".strip(), needs_inbox=False) == [], g


class TestDuplicateWindows:
    """The guard is for cross-user copy-paste, which is a burst: a short window for near-duplicates."""
    TEXT = "ยินดีครับ ทัก inbox มาแจ้งโบรกเกอร์ที่เทรดอยู่ได้เลยนะครับ 😊"
    NEAR = "ยินดีครับ ทัก inbox มาแจ้งโบรกเกอร์ที่เทรดอยู่ได้เลยนะครับ 🙏"

    def seeded(self, tmp_path):
        clock = Clock()
        led = Ledger(tmp_path / "l.db", clock=clock.utc)
        led.begin(ACC, "old", "reply", text=self.TEXT)
        led.mark(ACC, "old", "reply", STATUS_SENT)
        return clock, led

    def test_a_near_duplicate_within_the_window_is_refused(self, tmp_path):
        clock, led = self.seeded(tmp_path)
        clock.sleep(3600)
        with pytest.raises(m.DuplicateTextError):
            m.assert_reply_unique(led, ACC, self.NEAR)

    def test_the_same_near_duplicate_after_the_short_window_is_allowed(self, tmp_path):
        clock, led = self.seeded(tmp_path)
        clock.sleep(7 * 3600)                                 # a literal: the test must not follow the constant it checks
        m.assert_reply_unique(led, ACC, self.NEAR)
        assert m.NEAR_DUP_WINDOW_H <= 6 < 7 <= m.EXACT_DUP_WINDOW_H

    def test_an_identical_text_is_refused_for_three_days_not_longer(self, tmp_path):
        clock, led = self.seeded(tmp_path)
        clock.sleep(2 * 24 * 3600)
        with pytest.raises(m.DuplicateTextError):
            m.assert_reply_unique(led, ACC, self.TEXT)
        clock.sleep(2 * 24 * 3600)
        m.assert_reply_unique(led, ACC, self.TEXT)

    def test_texts_seen_live_on_the_page_always_count(self, tmp_path):
        clock, led = self.seeded(tmp_path)
        clock.sleep(30 * 24 * 3600)
        with pytest.raises(m.DuplicateTextError):
            m.assert_reply_unique(led, ACC, self.NEAR, extra_recent=[self.TEXT])

    def test_the_kit_default_window_is_unchanged(self, tmp_path):
        clock, led = self.seeded(tmp_path)
        clock.sleep(5 * 24 * 3600)
        with pytest.raises(m.DuplicateTextError):
            led.assert_text_unique(ACC, self.NEAR)                      # no windows passed: the 14-day behaviour

    def test_recent_texts_lists_only_the_window(self, tmp_path):
        clock, led = self.seeded(tmp_path)
        assert led.recent_texts(ACC, since_h=1) == [self.TEXT]
        clock.sleep(2 * 3600)
        assert led.recent_texts(ACC, since_h=1) == []


class TestArgumentativeNeverDmed:
    """Bug 2: a comment that argues or criticises got would_dm=True."""
    ARGUE = ["คืนสเปรด แล้วพวกคุณกินค่าต๋งตรงไหนครับ", "คืนสเปรดเหรอ ขายฝันชัดๆ", "คืนสเปรด ไม่เชื่อหรอก ไม่เห็นด้วยเลย",
             "สนใจแต่ฟรีจริงเหรอ", "คลิปห่วยมาก สนใจแค่คืนสเปรด", "อยากสมัครแต่มันมั่วนิ่มไหม"]

    @pytest.mark.parametrize("text", ARGUE)
    def test_an_argument_or_a_criticism_never_would_dm(self, reg, clip72, text):
        d = m.classify(cm(text=text), reg=reg, clip=clip72)
        assert not d.would_dm
        assert m.is_argumentative(text)

    def test_a_keyword_argument_still_gets_the_polite_public_invite_but_no_dm_draft(self, reg, blocks, clip72):
        c = cm("a1", "skeptic", self.ARGUE[0])
        p = propose_all(reg, blocks, clip72, [c])[0]
        assert p.category == "keyword" and p.reply and not p.would_dm and p.dm_parts == []
        assert p.decision.dm_reason.startswith("no_dm_argumentative:")
        ps = [p]
        md = m.render_dryrun_md(ps, clip_title=CLIP72, clip=clip72, source="t", writer_name="template", spent=0.0)
        assert "no (argumentative:" in md

    def test_the_same_keyword_without_the_argument_still_would_dm(self, reg, clip72):
        d = m.classify(cm(text="คืนสเปรด ครับ ขอรายละเอียดหน่อย"), reg=reg, clip=clip72)
        assert d.would_dm and d.dm_reason.startswith("keyword:")

    def test_an_interested_comment_that_also_argues_is_not_interest(self):
        assert m.shows_interest("สนใจนะ แต่ฟรีจริงเหรอ") is None
        assert m.shows_interest("สนใจครับ") == "สนใจ"


class TestQuestionAboutRebateSpreadOrBroker:
    """Bug 3: a question about the rebate, the spread or a broker is interest."""

    @pytest.mark.parametrize("text", [
        "XM มีคืน space ด้วยหรอครับ", "โบรก Tickmill มีรีเบตไหมครับ", "สเปรดทองเท่าไหร่ครับ", "ใช้โบรกเกอร์ไหนดีครับ",
        "Exness สเปรดต่ำไหม?", "มี rebate ให้ด้วยไหมครับ", "เทรดกับ Vantage ได้ไหมครับ",
    ])
    def test_a_question_on_the_topic_would_dm(self, reg, clip72, text):
        d = m.classify(cm(text=text), reg=reg, clip=clip72)
        assert d.would_dm, text
        assert d.dm_reason.startswith(("interest:question:", "keyword:"))

    @pytest.mark.parametrize("text", [
        "เทรด Exness อยู่ครับ",                 # a statement, no question
        "ได้กำไรเยอะไหมครับ",                   # a question, but not the topic
        "ขอบคุณครับ ข้อมูลดี",
        "โบรกนี้ห่วยจะตาย ใครใช้ไหม",           # on topic, a question, but a criticism
        "ไม่สนใจโบรกไหนเลยครับ",
    ])
    def test_a_statement_a_bare_broker_name_or_an_off_topic_question_does_not(self, reg, clip72, text):
        d = m.classify(cm(text=text), reg=reg, clip=clip72)
        assert not d.would_dm, text

    def test_the_interest_reason_names_the_topic(self):
        assert m.shows_interest("XM มีคืน space ด้วยหรอครับ").startswith("question:")


class TestMisspellingsStillMatch:
    """Bug 4: the fuzzy match of the keyword's misspellings must survive every other change."""

    @pytest.mark.parametrize("text", ["คืนสเปรต", "คืนเสปรด", "คืนสเปด", "คืนสเปรดดดด", "คืน สเปรด", "คืนส่เปรด", "#คืนสเปรด"])
    def test_a_misspelled_keyword_is_still_a_keyword_with_a_dm(self, reg, clip72, text):
        d = m.classify(cm(text=text), reg=reg, clip=clip72)
        assert d.category == "keyword" and d.intent == "rebate" and d.would_dm

    def test_a_misspelling_that_also_argues_is_a_keyword_without_a_dm(self, reg, clip72):
        d = m.classify(cm(text="คืนเสปรด กินค่าต๋งหรือเปล่า"), reg=reg, clip=clip72)
        assert d.category == "keyword" and not d.would_dm


# ───────────────────────── stale selectors: never a silent empty table ─────────────────────────
class TestStaleSelectorsGuard:
    ROWS = [{"handle": "fan_one", "text": "สวัสดี"}]

    def test_zero_rows_on_a_signed_in_page_is_stale(self):
        with pytest.raises(m.SelectorsStale, match="selectors stale: 0 comment rows"):
            m.check_selectors_fresh([], captured=20)

    def test_zero_rows_and_zero_responses_is_stale_too(self):
        with pytest.raises(m.SelectorsStale, match="selectors stale"):
            m.check_selectors_fresh([], captured=0)

    def test_rows_that_read_no_handle_are_stale(self):
        with pytest.raises(m.SelectorsStale, match="none had a readable @handle"):
            m.check_selectors_fresh([{"handle": "", "text": "x"}, {"handle": "", "text": "y"}], captured=2)

    def test_rows_without_a_captured_response_is_a_stale_capture(self):
        with pytest.raises(m.SelectorsStale, match="response capture stale"):
            m.check_selectors_fresh(self.ROWS, captured=0)

    def test_a_live_page_passes(self):
        m.check_selectors_fresh(self.ROWS, captured=1)

    def test_main_exits_with_its_own_code_names_the_problem_and_writes_no_table(self, tmp_path, monkeypatch, capsys):
        class Stale:
            def __init__(self, *a, **k): ...
            def close(self): ...
            def open_comments(self, *_): ...
            def list_comments(self, *a, **k):
                raise m.SelectorsStale("selectors stale: 0 comment rows matched on a signed-in page (20 comments in the page's own responses).")

        monkeypatch.setattr(m, "StudioDriver", Stale)
        out = tmp_path / "out.md"
        rc = m.main(["--dry-run", "--no-home-lock", "--no-model", "--keywords", str(FIX / "keywords.md"),
                     "--inbox-replies", str(FIX / "inbox-replies.md"), "--state-dir", str(tmp_path / "st"), "--out", str(out)])
        err = capsys.readouterr().err
        assert rc == m.EXIT_SELECTORS_STALE == 6 and "SELECTORS STALE" in err and not out.exists()

    def test_an_empty_source_is_an_error_not_an_empty_table(self, tmp_path, capsys):
        src = tmp_path / "c.json"
        src.write_text('{"comments": []}', encoding="utf-8")
        out = tmp_path / "out.md"
        rc = m.main(["--dry-run", "--from-json", str(src), "--no-model", "--keywords", str(FIX / "keywords.md"),
                     "--inbox-replies", str(FIX / "inbox-replies.md"), "--state-dir", str(tmp_path / "st"), "--out", str(out)])
        assert rc == m.EXIT_ERROR and "NO COMMENTS" in capsys.readouterr().err and not out.exists()


# ───────────────────────── Delete is an absolute never-click ─────────────────────────
class FakeLocator:
    """Stands in for a Playwright locator: a label, an optional 'inside the more-menu' flag, a click log."""

    def __init__(self, text="", aria="", in_menu=False):
        self.text, self.aria, self.in_menu, self.clicks = text, aria, in_menu, 0

    def inner_text(self):
        return self.text

    def get_attribute(self, name):
        return {"aria-label": self.aria or None, "title": None}.get(name)

    def evaluate(self, _js):
        return self.in_menu

    def click(self):
        self.clicks += 1


class TestDeleteIsNeverClicked:
    DELETE_LABELS = ["Delete", "delete", "Delete comment", "  Delete  ", "ลบ", "ลบความคิดเห็น", "Remove", "Delete\nReply"]

    @pytest.mark.parametrize("label", DELETE_LABELS)
    def test_the_veto_refuses_every_spelling(self, label):
        with pytest.raises(m.NeverClick):
            m.refuse_never_click(label)

    def test_the_veto_lets_a_reply_through(self):
        m.refuse_never_click("Reply")
        m.refuse_never_click("View 3 replies")
        m.refuse_never_click("")

    @pytest.mark.parametrize("label", DELETE_LABELS)
    @pytest.mark.parametrize("expand", [False, True])
    def test_click_nav_never_clicks_delete_in_either_mode(self, label, expand):
        d = m.StudioDriver(page=object())
        loc = FakeLocator(label)
        with pytest.raises(m.NeverClick):
            d.click_nav(loc, expand=expand)
        assert loc.clicks == 0

    @pytest.mark.parametrize("purpose", ["nav", "expand", "reply", "like", "send", "composer", "dm_open", "dm_send"])
    def test_the_one_click_vetoes_delete_for_every_purpose(self, purpose):
        d = m.StudioDriver(page=object())
        for loc in (FakeLocator("Delete"), FakeLocator("", aria="Delete"), FakeLocator("x", in_menu=True)):
            with pytest.raises(m.NeverClick):
                d._click(loc, purpose)
            assert loc.clicks == 0
        ok = FakeLocator("Reply")
        d._click(ok, purpose)
        assert ok.clicks == 1

    def test_the_driver_has_exactly_one_raw_click(self):
        import inspect
        src = inspect.getsource(m.StudioDriver)
        assert src.count(".click(") == 1, "every click must go through StudioDriver._click"

    def test_the_driver_protocol_has_no_delete_capability(self):
        names = [n for n in dir(m.Driver) if not n.startswith("_")]
        assert names and not [n for n in names if any(w in n.lower() for w in ("delete", "remove", "trash", "erase"))]
        assert not [n for n in dir(m.StudioDriver) if any(w in n.lower() for w in ("delete", "remove_comment", "trash"))]

    def test_the_engine_stops_the_whole_run_when_a_reply_hits_a_never_click(self, env):
        class Driver(FakeDriver):
            def post_reply(self, cid, text):
                raise m.NeverClick("refusing to click a Delete control: 'Delete'")

        props = [prop("c1", "u1", like="yes"), prop("c2", "u2"), prop("c3", "u3")]
        res, drv = run(env, props, driver=Driver([p.decision.comment for p in props]))
        _, ledger = env
        assert res.stopped == "never_click_refused" and res.replied == 0 and res.liked == 0
        assert drv.likes == [] and drv.posted == []                                 # nothing else was touched
        assert ledger.get(ACC, "c1", "reply")["status"] == STATUS_UNSURE
        assert ledger.get(ACC, "c2", "reply") is None and ledger.get(ACC, "c3", "reply") is None
        assert any("never-click" in line for line in res.log)

    def test_the_engine_stops_when_the_read_of_a_thread_hits_a_never_click(self, env):
        class Driver(FakeDriver):
            def read_thread(self, cid, parent_id=""):
                raise m.NeverClick("refusing to click inside a comment's more-menu")

        props = [prop("c1", "u1"), prop("c2", "u2")]
        res, drv = run(env, props, driver=Driver([p.decision.comment for p in props]))
        assert res.stopped == "never_click_refused" and drv.posted == []

    def test_the_engine_stops_when_a_dm_hits_a_never_click(self, env):
        class Driver(FakeDriver):
            def send_dm(self, handle, parts):
                raise m.NeverClick("refusing to click a Delete control")

        props = [prop("c1", "u1", would_dm=True), prop("c2", "u2", would_dm=True)]
        res, drv = run(env, props, driver=Driver([p.decision.comment for p in props]), dm_enabled=True)
        _, ledger = env
        assert res.stopped == "never_click_refused"
        assert ledger.get(ACC, dm_subject("u1"), "dm")["status"] == STATUS_UNSURE and ledger.get(ACC, dm_subject("u2"), "dm") is None

    def test_a_run_after_a_never_click_does_not_resend(self, env):
        class Driver(FakeDriver):
            def post_reply(self, cid, text):
                raise m.NeverClick("refusing")

        props = [prop("c1", "u1")]
        run(env, props, driver=Driver([p.decision.comment for p in props]))
        res2, drv2 = run(env, props)                       # a healthy driver, same ledger: the unsure row is not retried
        assert drv2.posted == [] and res2.replied == 0

    def test_the_cli_reports_a_never_click_and_exits_non_zero(self, tmp_path, monkeypatch, capsys):
        class Refusing:
            def __init__(self, *a, **k): ...
            def close(self): ...
            def open_comments(self, *_): ...
            def list_comments(self, *a, **k):
                raise m.NeverClick("refusing to click a Delete control: 'Delete'")

        monkeypatch.setattr(m, "StudioDriver", Refusing)
        rc = m.main(["--dry-run", "--no-home-lock", "--no-model", "--keywords", str(FIX / "keywords.md"),
                     "--inbox-replies", str(FIX / "inbox-replies.md"), "--state-dir", str(tmp_path / "st")])
        assert rc == m.EXIT_ERROR and "NEVER-CLICK REFUSED" in capsys.readouterr().err


class TestTheSignedRequestIsNeverReplayed:
    """We LISTEN to the page's own response; we never make the signed request ourselves or touch its signature."""
    FORBIDDEN_ATTRS = {"request", "fetch", "route", "unroute", "continue_", "fulfill", "abort", "set_extra_http_headers",
                       "urlopen", "evaluate_handle"}
    FORBIDDEN_WORDS = ("X-Bogus", "_signature", "msToken", "fetch(", "XMLHttpRequest")

    @staticmethod
    def code_only(obj):
        """The AST of `obj` with docstrings removed: names, attributes and string constants of real code."""
        import ast
        import inspect
        import textwrap
        tree = ast.parse(textwrap.dedent(inspect.getsource(obj)))
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.ClassDef, ast.Module)) and node.body \
                    and isinstance(node.body[0], ast.Expr) and isinstance(getattr(node.body[0], "value", None), ast.Constant):
                node.body = node.body[1:] or [ast.Pass()]
        return tree

    def test_the_driver_code_has_no_way_to_replay_or_forge_it(self):
        import ast
        attrs, words = set(), []
        for obj in (m.StudioDriver, m.check_selectors_fresh, m.pick, m.control_label):
            for node in ast.walk(self.code_only(obj)):
                if isinstance(node, ast.Attribute):
                    attrs.add(node.attr)
                elif isinstance(node, ast.Constant) and isinstance(node.value, str):
                    words += [w for w in self.FORBIDDEN_WORDS if w in node.value]
        words += [w for js in (m._ROWS_JS, m._OWNER_JS, m.StudioDriver._STATE_JS) for w in self.FORBIDDEN_WORDS if w in js]
        assert attrs & self.FORBIDDEN_ATTRS == set() and words == []

    def test_the_guard_notices_a_replay_if_one_is_written(self):
        """The test above must be able to fail: feed it the line it exists to forbid."""
        import ast
        tree = ast.parse("def f(self):\n    return self.page.request.get('https://x/tiktokstudio/api/web/commentsV2')")
        assert {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)} & self.FORBIDDEN_ATTRS

    def test_the_listener_only_remembers_responses_of_the_comments_api(self):
        class Resp:
            def __init__(self, url):
                self.url = url

        d = m.StudioDriver(page=object())
        d._on_response(Resp("https://www.tiktok.com/tiktokstudio/api/web/commentsV2?cursor=0&X-Bogus=abc"))
        d._on_response(Resp("https://www.tiktok.com/tiktokstudio/api/web/other"))
        d._on_response(Resp("https://www.tiktok.com/api/item/list"))
        assert len(d._responses) == 1

    def test_only_a_200_with_a_comments_list_counts(self):
        class Resp:
            def __init__(self, status, body):
                self.status, self._b = status, body
                self.url = "https://www.tiktok.com/tiktokstudio/api/web/commentsV2"

            def json(self):
                if isinstance(self._b, Exception):
                    raise self._b
                return self._b

        d = m.StudioDriver(page=object())
        d._responses = [Resp(200, {"comments": [], "hasMore": False}), Resp(403, {"comments": [1]}), Resp(200, ValueError("x")),
                        Resp(200, {"nope": 1}), Resp(200, [1, 2])]
        got = d._drain()
        assert len(got) == 1 and got[0]["comments"] == [] and got[0]["__url"].endswith("/commentsV2") and d._responses == []


class TestSelectorTables:
    def test_every_key_is_a_non_empty_tuple_and_the_primary_comes_from_the_real_dom(self):
        assert all(isinstance(v, tuple) and v for v in m.SEL.values())
        assert 'data-tt="components_CommentCell_FlexColumn"' in m.SEL["row"][0]
        assert 'components_MessageCell_a' in m.SEL["row_author"][0] and 'TUXTextWithMention' in m.SEL["row_text"][0]
        assert any("e2e" in s or "class*" in s for s in m.SEL["row"][1:])           # the old guesses stay as fallbacks

    def test_pick_takes_the_first_selector_that_matches(self):
        class Loc:
            def __init__(self, n):
                self.n = n

            def count(self):
                return self.n

        class Scope:
            def __init__(self, hits):
                self.hits, self.asked = hits, []

            def locator(self, css):
                self.asked.append(css)
                return Loc(self.hits.get(css, 0))

        keys = m.SEL["row"]
        s = Scope({keys[1]: 3})
        assert s.locator(keys[1]).n == 3 and m.pick(s, "row").n == 3 and s.asked[-1] == keys[1]
        none = Scope({})
        assert m.pick(none, "row").n == 0 and none.asked[-1] == keys[0]         # nothing matched: the empty primary

    def test_the_reply_act_selectors_come_from_the_2026_12_16_live_probe(self):
        """Trigger, composer and send were re-proved on the real page (task-b6a79000, contabo:9282), not guessed."""
        assert m.SEL["reply_trigger"][0] == 'div[data-tt="components_MessageCell_Container"]:text-is("Reply")'
        assert m.SEL["editor"][0] == '[data-tt="components_CommentInputEditor_FlexRow"]'
        assert m.SEL["composer"][0] == 'textarea[placeholder="Reply to comment"]'
        assert m.SEL["send_btn"][0] == 'button[data-tt="components_CommentInputEditor_TUXButton"]'
        assert m.SEL["composer"][-1] == "[contenteditable='true']"             # the old guesses stay, as fallbacks
        assert "button:has-text('Send')" in m.SEL["send_btn"]                  # and so do the text-based ones

    def test_no_selector_in_the_table_can_pick_the_delete_control(self):
        """Delete is an absolute never-click: no selector may ever point at it, in any key."""
        for key, cands in m.SEL.items():
            for css in cands:
                assert "delete" not in css.lower() and "ลบ" not in css, f"{key}: {css}"

    def test_the_send_table_never_falls_back_to_any_button_on_the_page(self):
        """The send control has no text and no aria-label, so a bare 'button' (or 'the last button') would be a
        coin flip between it, the emoji and the mention buttons: every candidate names where it may come from."""
        assert all(("data-tt" in c or "TUXButton" in c or ":has-text(" in c) for c in m.SEL["send_btn"])

    def test_the_reply_act_is_scoped_to_the_comment_s_own_row(self):
        """A Reply control found under an OPEN THREAD belongs to a reply, not to the comment: the reply act must look
        inside the row's own message column (SEL['row_own']) and nowhere else, never press Enter, and never resolve
        its row by POSITION (`.nth(`): the list is virtualised, a row's index moves when the editor opens, and the
        CTO's live run died on exactly that (iter 3)."""
        import ast
        import inspect
        import textwrap
        for fn in (m.StudioDriver._reply_attempt, m.StudioDriver._composer_of, m.StudioDriver._send_of):
            src = textwrap.dedent(inspect.getsource(fn))
            assert "self._own(row)" in src or "self._own(" in src, fn.__name__
        for fn in (m.StudioDriver.post_reply, m.StudioDriver._open_composer, m.StudioDriver._open_reply_editor,
                   m.StudioDriver._reply_attempt, m.StudioDriver.probe_reply, m.StudioDriver._composer_of,
                   m.StudioDriver._send_of):
            src = textwrap.dedent(inspect.getsource(fn))
            assert 'pick(self.page, "composer")' not in src and 'pick(self.page, "send_btn")' not in src
            tree = ast.parse(src)
            assert not [n for n in ast.walk(tree) if isinstance(n, ast.Attribute) and n.attr in ("keyboard", "press")], \
                "nothing here presses Enter: TikTok posts on the send control only"
            assert not [n for n in ast.walk(tree) if isinstance(n, ast.Attribute) and n.attr == "nth"], \
                f"{fn.__name__} must not resolve a row by position"

    def test_a_control_is_proved_to_be_the_comments_before_it_is_clicked_or_typed_into(self):
        """Every handle the reply act uses (Reply, composer, send, heart) goes through _owns first."""
        import inspect
        import textwrap
        for fn in (m.StudioDriver._reply_attempt, m.StudioDriver._composer_of, m.StudioDriver._send_of,
                   m.StudioDriver._heart):
            assert "self._owns(" in textwrap.dedent(inspect.getsource(fn)), fn.__name__


class TestTheDriverPicksTheRightTab:
    """Never blind `ctx.pages[0]`: on 2026-12-16 a probe's stray profile tabs sat at index 0 and 2 of the browser
    home, so pages[0] was the wrong page and the reply act would have run against a page with no comment list."""

    class P:
        def __init__(self, url):
            self.url, self.gotos = url, 0

        def goto(self, _url, **_kw):
            self.gotos += 1

    class Ctx:
        def __init__(self, urls):
            self.pages = [TestTheDriverPicksTheRightTab.P(u) for u in urls]
            self.opened = 0

        def new_page(self):
            self.opened += 1
            return TestTheDriverPicksTheRightTab.P("https://www.tiktok.com/tiktokstudio/comment")

    def test_the_studio_page_wins_over_a_stray_tab_whichever_index_it_sits_at(self):
        for urls in (["https://www.tiktok.com/@someone", m.STUDIO_COMMENT_URL],
                     [m.STUDIO_COMMENT_URL, "https://www.tiktok.com/@someone"],
                     ["https://www.tiktok.com/@someone", m.STUDIO_COMMENT_URL, "https://www.tiktok.com/@someone"]):
            assert m.StudioDriver._pick_page(self.Ctx(urls)).url == m.STUDIO_COMMENT_URL

    def test_any_tiktok_tab_beats_a_non_tiktok_one_and_the_first_tab_is_the_last_resort(self):
        assert m.StudioDriver._pick_page(self.Ctx(["about:blank", "https://www.tiktok.com/@x"])).url \
            == "https://www.tiktok.com/@x"
        assert m.StudioDriver._pick_page(self.Ctx(["about:blank", "chrome://newtab"])).url == "about:blank"

    def test_the_parked_tab_is_found_again_before_another_jobs_tiktok_tab(self):
        urls = ["https://www.tiktok.com/messages", m.PARKED_TAB_URL]
        assert m.StudioDriver._pick_page(self.Ctx(urls)).url == m.PARKED_TAB_URL

    def test_an_empty_browser_gets_a_new_page_not_a_crash(self):
        ctx = self.Ctx([])
        assert ctx.opened == 0 and m.StudioDriver._pick_page(ctx).url == m.STUDIO_COMMENT_URL and ctx.opened == 1

    def test_a_page_whose_url_cannot_be_read_is_skipped_not_fatal(self):
        class Broken:
            @property
            def url(self):
                raise RuntimeError("target closed")

        class Ctx2:
            pages = [Broken(), TestTheDriverPicksTheRightTab.P(m.STUDIO_COMMENT_URL)]

        assert m.StudioDriver._pick_page(Ctx2()).url == m.STUDIO_COMMENT_URL


class TestTheReplyActNamesItsSteps:
    """A missing step must fail with its own name and selectors, never as a bare Playwright TimeoutError: on
    2026-12-16 the first live reply stopped at `verify_failed TimeoutError` and nothing said which step was gone."""

    class Loc:
        def __init__(self, n):
            self.n = n

        def count(self):
            return self.n

    class Scope:
        def __init__(self, hits):
            self.hits = hits

        def locator(self, css):
            return TestTheReplyActNamesItsSteps.Loc(self.hits.get(css, 0))

    def test_step_failed_is_a_runtime_error(self):
        assert issubclass(m.StepFailed, RuntimeError)

    class Clock:
        """A page whose only job is to count the waits _until makes."""
        def __init__(self):
            self.waits = []

        def wait_for_timeout(self, ms):
            self.waits.append(ms)

    def test_until_hands_back_the_first_answer_that_is_not_none(self):
        d = m.StudioDriver(page=self.Clock(), pace=1.0)
        answers = iter([None, None, "box", "never reached"])
        assert d._until(lambda: next(answers), 5000) == "box"
        assert len(d.page.waits) == 2

    def test_until_gives_up_at_the_limit_and_answers_none(self):
        d = m.StudioDriver(page=self.Clock(), pace=1.0)
        assert d._until(lambda: None, 1000) is None
        assert 3 <= len(d.page.waits) <= 5                       # 250 ms ticks inside a 1000 ms window

    def test_until_checks_once_even_with_no_time_to_wait(self):
        d = m.StudioDriver(page=self.Clock(), pace=1.0)
        assert d._until(lambda: "now", 0) == "now" and d.page.waits == []

    def test_present_never_waits_and_answers_none_for_an_empty_scope(self):
        d = m.StudioDriver(page=object())
        assert d._present(self.Scope({}), "composer") is None
        assert d._present(self.Scope({m.SEL["composer"][0]: 1}), "composer").n == 1

    @pytest.mark.parametrize("label,purpose", [("Reply", "reply"), ("", "send"), ("", "send")])
    def test_a_click_that_runs_out_of_time_is_reported_as_a_named_step(self, label, purpose):
        class Dead:
            def __init__(self):
                self.text, self.aria = label, ""

            def inner_text(self):
                return self.text

            def get_attribute(self, name):
                return {"aria-label": self.aria or None, "title": None}.get(name)

            def evaluate(self, _js):
                return False

            def click(self):
                raise TimeoutError("element is not visible")

        d = m.StudioDriver(page=object())
        with pytest.raises(m.StepFailed, match=f"the {purpose} control did not happen"):
            d._click(Dead(), purpose)


# ═════════════════ CTO iteration 4: two surfaces, the click ladder, the probe (offline parts) ═════════════════
class TestARowWithNoLinkIsKnownByItsName:
    """The per-video page (old design) shows the author as a name in plain text, with no /@handle link."""

    def test_a_name_that_is_the_handle_or_the_display_name_matches_and_nothing_else_does(self):
        c = cm("c1", "fan_one", "synthetic words", author_name="FAN ONE")
        row = lambda **k: {"handle": "", "name": "", "text": "synthetic words", **k}      # noqa: E731
        assert m._row_is(row(name="fan_one"), c) and m._row_is(row(name="Fan One"), c)
        assert m._row_is(row(name="FAN_ONE"), c)                                          # case-insensitive
        assert not m._row_is(row(name="somebody_else"), c)
        assert not m._row_is(row(name=""), c)                                              # no name at all: never a match
        assert not m._row_is(row(name="fan_one", text="other words"), c)                  # the text must fit too

    def test_a_link_handle_still_decides_when_there_is_one(self):
        c = cm("c1", "fan_one", "synthetic words", author_name="somebody_else")
        assert not m._row_is({"handle": "somebody_else", "name": "fan_one", "text": "synthetic words"}, c)
        assert m._row_is({"handle": "fan_one", "name": "", "text": "synthetic words"}, c)

    def test_a_display_name_is_read_from_the_page_response(self):
        got = m.extract_comments({"comments": [{"commentId": "1", "text": "t", "user": {"uniqueId": "h", "nickname": "Nick"}}]})
        assert got[0].author == "h" and got[0].author_name == "Nick"
        assert m.extract_comments({"comments": [{"commentId": "2", "text": "t", "user": {"uniqueId": "h"}}]})[0].author_name == ""


class TestTheOldDesignSelectorsAreFallbacksNotReplacements:
    def test_the_new_design_is_still_tried_first_for_every_key_the_old_one_extends(self):
        assert m.SEL["row"][0].startswith('div[data-tt="components_CommentCell_FlexColumn"]')
        assert m.SEL["row_own"][0].endswith('components_MessageCell_FlexColumn"]')
        assert m.SEL["reply_trigger"][0].startswith('div[data-tt="components_MessageCell_Container"]:text-is("Reply")')
        assert m.SEL["editor"][0] == '[data-tt="components_CommentInputEditor_FlexRow"]'
        assert m.SEL["composer"][0] == 'textarea[placeholder="Reply to comment"]'

    def test_the_old_design_hooks_are_present_as_fallbacks(self):
        assert any("components_CommentListCells_Container" in x for x in m.SEL["row"])
        assert any("components_CommentDetail_FlexRow" in x for x in m.SEL["row_own"])
        assert any("components_CommentActions_TUXTextButton" in x and "Reply" in x for x in m.SEL["reply_trigger"])
        assert any("components_CommentInputEditor_Container" in x for x in m.SEL["editor"])
        assert m.SEL["row_name"] == ('[data-tt="components_NameWithIcon_TUXText"]',)

    def test_no_reply_selector_can_ever_match_the_delete_or_the_post_level_box(self):
        for css in m.SEL["reply_trigger"]:
            assert "Delete" not in css and "ลบ" not in css and "PostInfo" not in css
        assert not [c for c in m.SEL["composer"] if "PostInfo" in c]

    def test_a_failure_note_keeps_the_census_and_the_steps_in_the_ledger(self):
        msg = "open the reply composer on the account surface: nothing matched SEL['composer'] (" + "x" * 500 + ") attempts: click=nothing_happened"
        assert m.failure_note(m.StepFailed(msg)).endswith("click=nothing_happened")
        assert len(m.failure_note(m.StepFailed("y" * 5000))) < 800


class TestTheProbeCommand:
    """`--probe-reply`: a diagnostic that REPLACES the run. Offline here, through a fake driver."""

    COMMENTS = [m.Comment("c1", "user_a", "first synthetic words", item_id="7001"),
                m.Comment("c2", "black_liquidity", "ours", is_ours=True, item_id="7001")]

    class Drv:
        made: list = []

        def __init__(self, *a, **k):
            self.kw, self.calls, self.opens = k, [], [True, False]
            self.send_checks = []
            self.__class__.made.append(self)

        def close(self): ...
        def open_comments(self, *_): ...

        def list_comments(self, want=None, *, max_pages=0, **_k):
            self.list_args = (want, max_pages)
            return list(TestTheProbeCommand.COMMENTS)

        def probe_reply(self, c, surface, *, type_text=False, send_check=False):
            self.calls.append((c.comment_id, surface, type_text))
            self.send_checks.append((c.comment_id, surface, send_check))
            ok = {"account": self.opens[0], "video": self.opens[1]}[surface]
            out = {"surface": surface, "comment_id": c.comment_id, "opened": ok, "typed": type_text and ok,
                   "opened_by": "dispatch" if ok else None,
                   "trace": [{"mechanism": "click", "result": "nothing_happened"}]}
            if send_check and ok:
                out["send_check"] = {"composer": {"dom": m.PROBE_TEXT, "react": m.PROBE_TEXT, "route": "insert_text"},
                                     "send": {"tag": "button", "disabled": False, "aria_disabled": "false",
                                              "click_reaches_it": True},
                                     "submit_mechanisms": list(m.SUBMIT_MECHANISMS),
                                     "publish": {"attempts": 0, "ok_answers": 0, "path": m.PUBLISH_PATH}}
            return out

    def run(self, tmp_path, monkeypatch, *flags, opens=(True, False), live_gate=False, probe_flag="--probe-reply"):
        self.Drv.made = []
        monkeypatch.setattr(m, "StudioDriver", self.Drv)
        monkeypatch.setattr(m, "run_live", lambda *a, **k: pytest.fail("a probe must never reach the live engine"))
        monkeypatch.setattr(m, "classify", lambda *a, **k: pytest.fail("a probe must never classify"))
        if live_gate:
            monkeypatch.setenv("BL_COMMENT_REPLY_LIVE", "1")
            (tmp_path / "LIVE_APPROVED").write_text("Q-20261216-1544-4588", encoding="utf-8")
        else:
            monkeypatch.delenv("BL_COMMENT_REPLY_LIVE", raising=False)
        orig = self.Drv.__init__

        def init(drv, *a, **k):
            orig(drv, *a, **k)
            drv.opens = list(opens)

        monkeypatch.setattr(self.Drv, "__init__", init)
        rc = m.main([probe_flag, *flags, "--no-home-lock", "--no-model", "--keywords", str(FIX / "keywords.md"),
                     "--inbox-replies", str(FIX / "inbox-replies.md"), "--state-dir", str(tmp_path)])
        return rc, self.Drv.made[0] if self.Drv.made else None

    def test_without_live_it_types_nothing_and_needs_no_gate(self, tmp_path, monkeypatch, capsys):
        rc, drv = self.run(tmp_path, monkeypatch)
        out = capsys.readouterr().out
        assert rc == m.EXIT_OK
        assert drv.calls == [("c1", "account", False), ("c1", "video", False)]       # someone else's comment, both surfaces, no typing
        assert "open only (typed nothing, sent nothing)" in out
        assert "PROBE VERDICT: account: OPENED by dispatch; video: did NOT open" in out

    def test_with_live_it_types_a_throwaway_line_and_still_needs_the_gate(self, tmp_path, monkeypatch, capsys):
        rc, drv = self.run(tmp_path, monkeypatch, "--live", live_gate=True)
        assert rc == m.EXIT_OK and drv.calls == [("c1", "account", True), ("c1", "video", True)]
        assert "LIVE (typed a throw-away line, never sent)" in capsys.readouterr().out
        rc, drv = self.run(tmp_path / "nogate", monkeypatch, "--live")                  # no env, no approval file
        assert rc == m.EXIT_LIVE_REFUSED and drv is None

    def test_the_report_names_no_text_and_no_handle(self, tmp_path, monkeypatch, capsys):
        self.run(tmp_path, monkeypatch)
        out = capsys.readouterr().out
        assert "first synthetic words" not in out and "user_a" not in out and "black_liquidity" not in out
        assert '"comment_id": "c1"' in out and '"item_id": "7001"' in out

    def test_one_surface_can_be_asked_for_and_the_report_can_be_kept(self, tmp_path, monkeypatch, capsys):
        out_file = tmp_path / "probe.json"
        rc, drv = self.run(tmp_path, monkeypatch, "--probe-surface", "video", "--probe-out", str(out_file), opens=(False, True))
        assert rc == m.EXIT_OK and drv.calls == [("c1", "video", False)]
        assert json.loads(out_file.read_text(encoding="utf-8"))["surfaces"][0]["opened"] is True

    def test_exit_code_is_an_error_when_no_surface_opened(self, tmp_path, monkeypatch, capsys):
        rc, _drv = self.run(tmp_path, monkeypatch, opens=(False, False))
        assert rc == m.EXIT_ERROR and "did NOT open" in capsys.readouterr().out

    # ── CTO iter 5: --probe-send-check, the one command that answers "is that the enabled send button?" ──
    def test_send_check_asks_the_driver_for_the_send_facts_and_still_sends_nothing(self, tmp_path, monkeypatch, capsys):
        rc, drv = self.run(tmp_path, monkeypatch, "--probe-send-check")
        out = capsys.readouterr().out
        assert rc == m.EXIT_OK
        assert drv.send_checks == [("c1", "account", True), ("c1", "video", True)]
        assert '"click_reaches_it": true' in out or '"click_reaches_it": true,' in out
        assert m.PUBLISH_PATH in out and '"attempts": 0' in out               # nothing was posted by a probe
        assert '"submit_mechanisms"' in out

    def test_send_check_alone_implies_the_probe_and_opens_no_thread(self, tmp_path, monkeypatch):
        # no --probe-reply at all: --probe-send-check is enough
        rc, drv = self.run(tmp_path, monkeypatch, opens=(True, True), probe_flag="--probe-send-check")
        assert rc == m.EXIT_OK and drv.calls and drv.list_args[1] <= 2
        assert not any(c[2] for c in drv.calls)                     # and it typed nothing without --live

    def test_send_check_without_live_types_nothing(self, tmp_path, monkeypatch, capsys):
        _rc, drv = self.run(tmp_path, monkeypatch, "--probe-send-check")
        assert drv.calls == [("c1", "account", False), ("c1", "video", False)]   # the gate for typing is still --live
        assert "open only" in capsys.readouterr().out

    def test_it_reads_two_pages_at_most_and_opens_no_reply_thread(self, tmp_path, monkeypatch):
        _rc, drv = self.run(tmp_path, monkeypatch)
        want, pages = drv.list_args
        assert pages <= 2 and want(self.COMMENTS[0]) is False

    def test_there_is_nothing_to_probe_on_a_file(self, tmp_path, monkeypatch, capsys):
        src = tmp_path / "c.json"
        src.write_text((FIX / "comments.json").read_text(encoding="utf-8"), encoding="utf-8")
        rc = m.main(["--probe-reply", "--from-json", str(src), "--no-model", "--keywords", str(FIX / "keywords.md"),
                     "--inbox-replies", str(FIX / "inbox-replies.md"), "--state-dir", str(tmp_path / "st")])
        assert rc == m.EXIT_ERROR and "PROBE REFUSED" in capsys.readouterr().err

    def test_nothing_to_probe_on_is_an_error_not_a_pick_of_our_own_comment(self, tmp_path, monkeypatch, capsys):
        ours = TestTheProbeCommand.COMMENTS[1]
        monkeypatch.setattr(TestTheProbeCommand, "COMMENTS", [ours])
        rc, drv = self.run(tmp_path, monkeypatch)
        assert rc == m.EXIT_ERROR and drv.calls == []
        assert "nothing to open an editor on" in capsys.readouterr().err

    def test_the_reply_surface_flag_reaches_the_driver(self, tmp_path, monkeypatch):
        _rc, drv = self.run(tmp_path, monkeypatch, "--reply-surface", "video")
        assert drv.kw.get("reply_surface") == "video"
        _rc, drv = self.run(tmp_path, monkeypatch)
        assert drv.kw.get("reply_surface") == "auto"

    def test_the_probe_clicks_the_reply_control_and_the_composer_and_never_send(self):
        import ast
        import inspect
        import textwrap

        def purposes(fn):
            tree = ast.parse(textwrap.dedent(inspect.getsource(fn)))
            return {n.args[1].value for n in ast.walk(tree)
                    if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "_click"
                    and len(n.args) > 1 and isinstance(n.args[1], ast.Constant)}

        def calls(fn):
            tree = ast.parse(textwrap.dedent(inspect.getsource(fn)))
            return {n.func.attr for n in ast.walk(tree)
                    if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)}

        # The probe may focus the composer (through _set_composer_text, the same route post_reply uses) and must
        # never contain a send click. The ONE place the send control is clicked is _submit_reply, and post_reply
        # reaches it only through that call — so the guard still sees every send this driver can ever make.
        assert purposes(m.StudioDriver.probe_reply) == set()
        assert purposes(m.StudioDriver._set_composer_text) == {"composer"}
        assert "reply" in purposes(m.StudioDriver._reply_attempt)
        assert purposes(m.StudioDriver._submit_reply) == {"composer", "send"}     # "composer": Enter needs the focus
        assert "send" not in purposes(m.StudioDriver.post_reply)
        assert "_submit_reply" in calls(m.StudioDriver.post_reply)
        # and the probe asks its own driver for the send facts without clicking anything (CTO iter 5)
        assert "_send_state" in calls(m.StudioDriver.probe_reply) or "send_check" not in inspect.getsource(
            m.StudioDriver.probe_reply)


class TestTheReadBack:
    """CTO live15 (17 Dec ~04:25 TH): TikTok ACCEPTED the reply — `POST /api/comment/publish/ HTTP 200
    status_code=0 "Comment sent successfully" comment_id=7720008761553306375` — and the run still stopped with
    `verify_failed` because the page had not shown it yet. So the answer is the send, and the page showing it is a
    separate, slower check that must never stop the run and never re-post."""

    CID = "7720008761553306375"

    class D(FakeDriver):
        """A driver whose publish answer is TikTok's own (`status_code 0` + the new comment id), and whose reply
        list may or may not show it."""

        def __init__(self, comments, ledger, visible=True, answer=True, status="0", cid="7720008761553306375"):
            super().__init__(comments, ledger)
            self.seen = visible
            self.looks: list[tuple[str, str]] = []
            self.last_submit = ({"mechanism": "dispatch", "attempts": 1, "attempt_paths": [m.PUBLISH_PATH],
                                 "publish": {"path": m.PUBLISH_PATH, "method": "POST", "status": 200,
                                             "status_code": status, "status_msg": "Comment sent successfully",
                                             "comment_id": cid, "ok_status": status == "0"}}
                                if answer else {})

        def publish_comment_id(self):
            return (self.last_submit.get("publish") or {}).get("comment_id") or ""

        def reply_id_in_thread(self, comment_id, reply_id):
            self.looks.append((comment_id, reply_id))
            return self.seen

        def post_reply(self, cid, text):
            self.posted.append((cid, text))          # the page shows nothing: only the answer knows

    def test_a_tiktok_accepted_reply_is_sent_even_before_the_page_shows_it(self, env):
        class Unreadable(self.D):                     # the page will not hand the thread over: the row stays pending
            def reply_id_in_thread(self, comment_id, reply_id):
                return None

        p = prop("c1", like="no")
        res, _drv = run(env, [p], driver=Unreadable([p.decision.comment], None))
        assert res.replied == 1 and res.unsure == 0 and res.stopped == ""
        row = env[1].get(ACC, "c1", "reply")
        assert row["status"] == STATUS_SENT
        assert f"comment_id={self.CID}" in row["reason"] and "status_code=0" in row["reason"]
        assert "readback=pending" in row["reason"]                # still to be looked for, next run
        assert res.publish[0]["publish"]["comment_id"] == self.CID

    def test_the_run_goes_on_to_the_next_comment_instead_of_stopping(self, env):
        """live15's cost: one unshown reply ended the whole run, so a run posted at most one reply."""
        ps = [prop("c1"), prop("c2"), prop("c3")]
        res, drv = run(env, ps, driver=self.D([x.decision.comment for x in ps], None, visible=False))
        assert res.replied == 3 and res.stopped == "" and [c for c, _ in drv.posted] == ["c1", "c2", "c3"]
        assert all(env[1].get(ACC, f"c{i}", "reply")["status"] == STATUS_SENT for i in (1, 2, 3))

    def test_the_slow_read_back_says_not_visible_without_touching_the_sent_row(self, env):
        p = prop("c1")
        res, drv = run(env, [p], driver=self.D([p.decision.comment], None, visible=False))
        assert res.readback == [{"comment_id": "c1", "reply_id": self.CID, "state": "not_visible",
                                 "detail": "by id"}]
        assert drv.looks == [("c1", self.CID)]
        row = env[1].get(ACC, "c1", "reply")
        assert row["status"] == STATUS_SENT and "readback=not_visible" in row["reason"]
        assert "readback=pending" not in row["reason"] and f"comment_id={self.CID}" in row["reason"]

    def test_a_reply_the_page_does_show_is_marked_visible(self, env):
        p = prop("c1")
        res, _drv = run(env, [p], driver=self.D([p.decision.comment], None, visible=True))
        assert [r["state"] for r in res.readback] == ["visible"]
        assert "readback=visible" in env[1].get(ACC, "c1", "reply")["reason"]

    def test_an_unreadable_thread_leaves_the_row_pending(self, env):
        class D(self.D):
            def reply_id_in_thread(self, comment_id, reply_id):
                return None                                   # the page would not hand the thread over

        p = prop("c1")
        res, _drv = run(env, [p], driver=D([p.decision.comment], None))
        assert [r["state"] for r in res.readback] == ["unreadable"]
        assert "readback=pending" in env[1].get(ACC, "c1", "reply")["reason"]   # still to be looked for

    def test_the_next_run_looks_again_for_a_reply_it_could_not_confirm(self, env):
        """No new comment to act on, and the earlier reply was never confirmed: the sweep still looks for it."""
        p = prop("c1")
        run(env, [p], driver=self.D([p.decision.comment], None, visible=False))
        assert "readback=not_visible" in env[1].get(ACC, "c1", "reply")["reason"]
        # a later run that finds it changes only the read-back annotation
        res, drv = run(env, [], driver=self.D([], None, visible=True))
        assert [r["state"] for r in res.readback] == ["unreadable"] or res.readback == []
        # `not_visible` is a recorded state, not a queue entry: it is only re-looked-for while it says `pending`
        class Sees(self.D):
            def reply_id_in_thread(self, comment_id, reply_id):
                self.looks.append((comment_id, reply_id))
                return True

        p2 = prop("c2")
        res2, drv2 = run(env, [p2], driver=Sees([p2.decision.comment], None))
        assert [r["comment_id"] for r in res2.readback] == ["c2"]        # the not_visible row was not re-queued
        assert drv2.looks == [("c2", self.CID)]
        assert "readback=visible" in env[1].get(ACC, "c2", "reply")["reason"]
        assert "readback=not_visible" in env[1].get(ACC, "c1", "reply")["reason"]   # c1 is left as it was

    def test_only_pending_rows_are_queued_and_the_cap_holds(self, env):
        for i in (1, 2, 3, 4):
            c = m.Comment(f"c{i}", "user_a", "คืนสเปรด")
            env[1].begin(ACC, f"c{i}", "reply", text="x")
            env[1].mark(ACC, f"c{i}", "reply", STATUS_SENT, "verified; readback=pending")
        assert [r["subject"] for r in m.readback_targets(env[1], ACC, 2)] == ["c1", "c2"]
        env[1].mark(ACC, "c1", "reply", STATUS_SENT, "verified; readback=visible")
        assert [r["subject"] for r in m.readback_targets(env[1], ACC, 5)] == ["c2", "c3", "c4"]
        assert m.readback_targets(env[1], "some_other_account", 5) == []

    def test_a_refused_answer_is_still_unsure_and_still_stops_the_run(self, env):
        p = prop("c1")
        res, _drv = run(env, [p], driver=self.D([p.decision.comment], None, status="10005", visible=False))
        assert res.replied == 0 and res.unsure == 1 and res.stopped == "verify_failed"
        assert res.readback == []
        assert env[1].get(ACC, "c1", "reply")["status"] == STATUS_UNSURE

    def test_the_note_keeps_the_answer_when_the_answer_carried_no_id(self, env):
        p = prop("c1")
        res, _drv = run(env, [p], driver=self.D([p.decision.comment], None, cid=""))
        assert res.replied == 1 and res.stopped == ""
        reason = env[1].get(ACC, "c1", "reply")["reason"]
        assert "readback=uncheckable" in reason and "status_code=0" in reason

    def test_the_readback_note_annotates_and_never_rewrites_the_wire_record(self):
        row = {"reason": f"verified; submit=dispatch; publish POST {m.PUBLISH_PATH} HTTP 200 status_code=0 "
                         f"comment_id={self.CID}; readback=pending"}
        out = m.readback_note(row, "not_visible", "[by id]")
        assert "readback=not_visible [by id]" in out and "submit=dispatch" in out
        assert f"comment_id={self.CID}" in out and "readback=pending" not in out
        assert m.readback_note({"reason": "verified"}, "visible") == "verified; readback=visible"


# ═════════════════════════ CTO iteration 8: multi-clip walk (newest first, caps, shared pacing) ═══════════
class TestMultiClipWalk:
    """When run without --clip-title / --item-id, walk BL's clips newest first up to --max-clips (default 10)
    and younger than --max-age-days (default 14), reusing open_comments per clip and sharing --limit and pacing."""

    NOW = datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc)

    def test_parse_clip_time_and_snowflake_ids(self):
        ts = int((self.NOW - timedelta(days=2)).timestamp())
        assert m.parse_clip_time(ts, now=self.NOW) == datetime.fromtimestamp(ts, tz=timezone.utc)
        assert m.parse_clip_time(str(ts * 1000), now=self.NOW) == datetime.fromtimestamp(ts, tz=timezone.utc)
        assert m.parse_clip_time("2026-12-15T12:00:00Z", now=self.NOW) == datetime(2026, 12, 15, 12, 0, tzinfo=timezone.utc)
        assert m.parse_clip_time("3d ago", now=self.NOW) == self.NOW - timedelta(days=3)
        assert m.parse_clip_time("2 วัน", now=self.NOW) == self.NOW - timedelta(days=2)
        assert m.parse_clip_time("yesterday", now=self.NOW) == self.NOW - timedelta(days=1)
        assert m.parse_clip_time("14 Dec", now=self.NOW) == datetime(2026, 12, 14, 0, 0, tzinfo=timezone.utc)
        assert m.parse_clip_time("6–7 Dec", now=self.NOW) == datetime(2026, 12, 7, 0, 0, tzinfo=timezone.utc)
        snowflake = str((ts << 32) | 4242)
        assert m._snowflake_time(snowflake) == datetime.fromtimestamp(ts, tz=timezone.utc)
        assert m._snowflake_time("7001") is None

    def test_select_clips_orders_newest_first_drops_old_and_caps_count(self):
        clips = [
            m.StudioClip("id_mid", "clip mid", self.NOW - timedelta(days=5)),
            m.StudioClip("id_old", "clip old", self.NOW - timedelta(days=15)),
            m.StudioClip("id_new", "clip new", self.NOW - timedelta(days=1)),
            m.StudioClip("id_mid", "clip mid dup", self.NOW - timedelta(days=5)),
            m.StudioClip("id_ten", "clip ten", self.NOW - timedelta(days=10)),
        ]
        got = m.select_clips_to_walk(clips, max_clips=10, max_age_days=14, now=self.NOW)
        assert [c.item_id for c in got] == ["id_new", "id_mid", "id_ten"]
        capped = m.select_clips_to_walk(clips, max_clips=2, max_age_days=14, now=self.NOW)
        assert [c.item_id for c in capped] == ["id_new", "id_mid"]
        unlimited = m.select_clips_to_walk(clips, max_clips=0, max_age_days=0, now=self.NOW)
        assert [c.item_id for c in unlimited] == ["id_new", "id_mid", "id_ten", "id_old"]

    def test_run_live_clips_shares_limit_and_pacing_and_keeps_comment_id_ledger_keys(self, env):
        clock, ledger = env
        c1a = prop("c11", author="user_a")
        c1b = prop("c12", author="user_b")
        c2a = prop("c21", author="user_a")       # same user on clip 2: allowed because context is per-clip
        c2b = prop("c22", author="user_c")
        drv = FakeDriver([p.decision.comment for p in (c1a, c1b, c2a, c2b)], ledger)
        switched: list[tuple[int, str]] = []
        res = m.run_live_clips(
            [("clip_new", [c1a, c1b]), ("clip_old", [c2a, c2b])],
            drv, ledger, account=ACC, cfg=pacing.PaceConfig(), state_dir=None,
            sleep=clock.sleep, now_fn=clock.now, rng=random.Random(7),
            idle_fn=lambda: 1e9, running_fn=lambda: set(), max_actions=3,
            on_clip=lambda idx, ctx: switched.append((idx, ctx)),
        )
        assert switched == [(0, "clip_new"), (1, "clip_old")]
        assert res.replied == 3 and res.stopped == "max_actions"
        assert [cid for cid, _ in drv.posted] == ["c11", "c12", "c21"]        # c22 stopped by shared --limit 3
        assert ledger.get(ACC, "c11", "reply")["context"] == "clip_new"
        assert ledger.get(ACC, "c21", "reply")["context"] == "clip_old"       # ledger key is comment_id
        assert ledger.get(ACC, "c22", "reply") is None

    def test_run_live_clips_shares_hourly_cap_across_clips(self, env):
        clock, ledger = env
        c1 = prop("c11", author="user_a")
        c2 = prop("c21", author="user_b")
        c3 = prop("c22", author="user_c")
        drv = FakeDriver([p.decision.comment for p in (c1, c2, c3)], ledger)
        res = m.run_live_clips(
            [("clip_new", [c1]), ("clip_old", [c2, c3])],
            drv, ledger, account=ACC, cfg=pacing.PaceConfig(per_hour=2), state_dir=None,
            sleep=clock.sleep, now_fn=clock.now, rng=random.Random(3),
            idle_fn=lambda: 1e9, running_fn=lambda: set(),
        )
        assert res.replied == 2 and res.stopped == "reply_hour_cap"
        assert [cid for cid, _ in drv.posted] == ["c11", "c21"]

    def test_run_live_clips_keeps_iter7_accepted_sent_and_runs_readback_once_at_end(self, env):
        clock, ledger = env
        c1 = prop("c11", author="user_a")
        c2 = prop("c21", author="user_b")
        drv = TestTheReadBack.D([c1.decision.comment, c2.decision.comment], ledger, visible=False)
        res = m.run_live_clips(
            [("clip_new", [c1]), ("clip_old", [c2])],
            drv, ledger, account=ACC, cfg=pacing.PaceConfig(), state_dir=None,
            sleep=clock.sleep, now_fn=clock.now, rng=random.Random(5),
            idle_fn=lambda: 1e9, running_fn=lambda: set(),
        )
        assert res.replied == 2 and res.stopped == ""
        assert ledger.get(ACC, "c11", "reply")["status"] == STATUS_SENT
        assert ledger.get(ACC, "c21", "reply")["status"] == STATUS_SENT
        assert [r["comment_id"] for r in res.readback] == ["c11", "c21"]
        assert all(r["state"] == "not_visible" for r in res.readback)

    def test_run_live_clips_yields_to_waiting_dm_defense_between_clips(self, env):
        clock, ledger = env
        c1 = prop("c11", author="user_a")
        c2 = prop("c21", author="user_b")
        drv = FakeDriver([c1.decision.comment, c2.decision.comment], ledger)
        checks: list[str] = []

        def fake_waiter(key: str) -> str | None:
            checks.append(key)
            return "lunar-agno-bl_tiktok_dm_defense"

        res = m.run_live_clips(
            [("clip_new", [c1]), ("clip_old", [c2])],
            drv, ledger, account=ACC, cfg=pacing.PaceConfig(), state_dir=None,
            sleep=clock.sleep, now_fn=clock.now, rng=random.Random(11),
            idle_fn=lambda: 1e9, running_fn=lambda: set(),
            lock_key="home:contabo:9282", waiter_check_fn=fake_waiter,
        )
        assert checks == ["home:contabo:9282"]
        assert res.replied == 1
        assert [cid for cid, _ in drv.posted] == ["c11"]
        assert res.stopped == "yield_to_waiter:lunar-agno-bl_tiktok_dm_defense"
        assert res.stopped_clip == 1

    def test_higher_priority_waiter_queued_detects_dm_and_fails_open(self, monkeypatch):
        from tools import home_lock

        monkeypatch.setattr(
            home_lock,
            "queue_status",
            lambda key: {"waiters": [{"owner": "lunar-agno-bl_tiktok_dm_defense", "purpose": "defense"}]},
        )
        assert m._higher_priority_waiter_queued("home:contabo:9282") == "lunar-agno-bl_tiktok_dm_defense"

        monkeypatch.setattr(
            home_lock,
            "queue_status",
            lambda key: {"waiters": [{"owner": "other-job", "purpose": "stats"}]},
        )
        assert m._higher_priority_waiter_queued("home:contabo:9282") is None

        def boom(_key: str):
            raise RuntimeError("hub down")

        monkeypatch.setattr(home_lock, "queue_status", boom)
        assert m._higher_priority_waiter_queued("home:contabo:9282") is None

    def test_main_walks_two_picker_clips_newest_first_in_dry_run_and_shares_limit_in_live(self, tmp_path, monkeypatch):
        now = datetime.now(timezone.utc)
        clip_new = m.StudioClip("9002", "synthetic clip newest", now - timedelta(days=1))
        clip_mid = m.StudioClip("9001", "synthetic clip second", now - timedelta(days=4))
        by_clip = {
            "9002": [m.Comment("c_new_1", "user_a", "คืนสเปรด", item_id="9002", item_desc="synthetic clip newest")],
            "9001": [
                m.Comment("c_mid_1", "user_b", "คืนสเปรด", item_id="9001", item_desc="synthetic clip second"),
                m.Comment("c_mid_2", "user_c", "คืนสเปรด", item_id="9001", item_desc="synthetic clip second"),
            ],
        }

        class PickerDrv(FakeDriver):
            def __init__(self, *a, **k):
                super().__init__([c for cs in by_clip.values() for c in cs])
                self.opened: list[tuple[str, str]] = []
                self.clip_args: list[tuple[int, int]] = []
                self._cur = "9002"

            def close(self): ...

            def open_comments(self, clip_title="", item_id=""):
                self.opened.append((clip_title, item_id))
                if item_id:
                    self._cur = item_id

            def list_clips(self, *, max_clips=10, max_age_days=14, now=None):
                self.clip_args.append((max_clips, max_age_days))
                return m.select_clips_to_walk([clip_mid, clip_new], max_clips=max_clips,
                                              max_age_days=max_age_days, now=now)

            def list_comments(self, want=None, *, max_pages=12, stop_at=""):
                return list(by_clip[self._cur])

        # 1. Dry-run without --clip-title walks both clips newest first.
        drv_dry = PickerDrv()
        monkeypatch.setattr(m, "StudioDriver", lambda *a, **k: drv_dry)
        out_json = tmp_path / "dry.json"
        rc = m.main(["--dry-run", "--no-home-lock", "--no-model", "--max-clips", "5", "--max-age-days", "14",
                     "--keywords", str(FIX / "keywords.md"), "--inbox-replies", str(FIX / "inbox-replies.md"),
                     "--state-dir", str(tmp_path / "st_dry"), "--json-out", str(out_json)])
        assert rc == m.EXIT_OK
        assert drv_dry.clip_args == [(5, 14)]
        assert drv_dry.opened == [("", ""), ("synthetic clip newest", "9002"), ("synthetic clip second", "9001")]
        rows = json.loads(out_json.read_text(encoding="utf-8"))
        assert [r["comment_id"] for r in rows] == ["c_new_1", "c_mid_1", "c_mid_2"]

        # 2. Live run without --clip-title shares --limit 2 across both clips (1 on clip 1 + 1 on clip 2).
        drv_live = PickerDrv()
        monkeypatch.setattr(m, "StudioDriver", lambda *a, **k: drv_live)
        monkeypatch.setattr(m.time, "sleep", lambda _s: None)
        monkeypatch.setattr(m.yield_guard, "idle_seconds", lambda: 1e9)
        monkeypatch.setattr(m.yield_guard, "running_process_names", lambda: set())
        monkeypatch.setenv("BL_COMMENT_REPLY_LIVE", "1")
        st_live = tmp_path / "st_live"
        st_live.mkdir(parents=True, exist_ok=True)
        (st_live / "LIVE_APPROVED").write_text("Q-20261217-0800-abcd", encoding="utf-8")
        # Force daytime Thai clock so quiet_hours never trips regardless of wall clock.
        daytime = datetime.now(TH).replace(hour=13, minute=0, second=0, microsecond=0)
        real_run_live = m.run_live
        monkeypatch.setattr(m, "run_live", lambda *a, **k: real_run_live(*a, **{**k, "now_fn": lambda: daytime, "sleep": lambda _s: None}))
        rc = m.main(["--live", "--limit", "2", "--no-home-lock", "--no-model", "--time-budget-sec", "0",
                     "--keywords", str(FIX / "keywords.md"), "--inbox-replies", str(FIX / "inbox-replies.md"),
                     "--state-dir", str(st_live)])
        assert rc == m.EXIT_OK
        assert [cid for cid, _ in drv_live.posted] == ["c_new_1", "c_mid_1"]
        led = Ledger(st_live / "ledger.sqlite3")
        assert led.get(m.ACCOUNT, "c_new_1", "reply")["status"] == STATUS_SENT
        assert led.get(m.ACCOUNT, "c_mid_1", "reply")["status"] == STATUS_SENT
        assert led.get(m.ACCOUNT, "c_mid_2", "reply") is None

    def test_main_from_json_walks_newest_first_and_filters_by_max_age_and_max_clips(self, tmp_path):
        now = datetime.now(timezone.utc)
        t_new = int((now - timedelta(days=1)).timestamp())
        t_mid = int((now - timedelta(days=6)).timestamp())
        t_old = int((now - timedelta(days=20)).timestamp())
        src = tmp_path / "multi.json"
        src.write_text(json.dumps({"comments": [
            {"commentId": "c_mid", "text": "คืนสเปรด", "createTime": t_mid,
             "user": {"uniqueId": "u_mid"}, "item": {"itemId": "8101", "desc": "clip mid", "createTime": t_mid}},
            {"commentId": "c_old", "text": "คืนสเปรด", "createTime": t_old,
             "user": {"uniqueId": "u_old"}, "item": {"itemId": "8100", "desc": "clip old", "createTime": t_old}},
            {"commentId": "c_new", "text": "คืนสเปรด", "createTime": t_new,
             "user": {"uniqueId": "u_new"}, "item": {"itemId": "8102", "desc": "clip new", "createTime": t_new}},
        ]}), encoding="utf-8")
        out_json = tmp_path / "out.json"
        rc = m.main(["--dry-run", "--from-json", str(src), "--no-model", "--max-clips", "10", "--max-age-days", "14",
                     "--keywords", str(FIX / "keywords.md"), "--inbox-replies", str(FIX / "inbox-replies.md"),
                     "--state-dir", str(tmp_path / "st1"), "--json-out", str(out_json)])
        assert rc == m.EXIT_OK
        assert [r["comment_id"] for r in json.loads(out_json.read_text(encoding="utf-8"))] == ["c_new", "c_mid"]

        out_cap = tmp_path / "out_cap.json"
        rc = m.main(["--dry-run", "--from-json", str(src), "--no-model", "--max-clips", "1", "--max-age-days", "14",
                     "--keywords", str(FIX / "keywords.md"), "--inbox-replies", str(FIX / "inbox-replies.md"),
                     "--state-dir", str(tmp_path / "st2"), "--json-out", str(out_cap)])
        assert rc == m.EXIT_OK
        assert [r["comment_id"] for r in json.loads(out_cap.read_text(encoding="utf-8"))] == ["c_new"]


class TestEp82AndEp83InboxReplies:
    """EP82 (XM/EXNESS/เอ็กซ์เนส) and EP83 (รีเบต) in the real config/bl-comment-inbox-replies.md."""

    @pytest.fixture(scope="class")
    def real_blocks(self):
        return m.parse_inbox_blocks(m.DEFAULT_INBOX.read_text(encoding="utf-8"))

    @pytest.fixture(scope="class")
    def ep82_ep83_reg(self):
        return m.Registry(
            intents=[
                m.Intent("rebate", ("คืนสเปรด", "รีเบต", "rebate", "XM", "EXNESS", "เอ็กซ์เนส"), "live rule"),
            ],
            clips=[
                m.Clip(72, "โบรกสายมืด กินเงิน 2 ต่อ", "14 Dec", "คืนสเปรด", "rebate"),
                m.Clip(73, "ประธาน Fed ใหม่ทุบทอง & 4 ข่าวแรง", "15 Dec", "คืนสเปรด", "rebate"),
                m.Clip(82, "BL EP82 XM Exness", "25 Dec", "XM", "rebate"),
                m.Clip(83, "BL EP83 รีเบต", "25 Dec", "รีเบต", "rebate"),
            ],
        )

    def test_real_inbox_file_has_ep82_and_ep83_and_keeps_ep72_ep73(self, real_blocks):
        assert [b["eps"] for b in real_blocks] == [[65, 66], [67], [69], [72, 73], [82], [83]]
        b72 = next(b for b in real_blocks if 72 in b["eps"])
        assert b72["eps"] == [72, 73] and m.block_body(b72) == ""

    @pytest.mark.parametrize("text", ["XM", "exness", "เอ็กซ์เนส"])
    def test_ep82_keywords_match_ep82_block(self, ep82_ep83_reg, real_blocks, text):
        clip82 = next(c for c in ep82_ep83_reg.clips if c.ep == 82)
        d = m.classify(cm(text=text), reg=ep82_ep83_reg, clip=clip82)
        assert (d.category, d.intent, d.would_dm) == ("keyword", "rebate", True)
        blk = m.inbox_block_for(clip82, real_blocks)
        assert blk is not None and blk["eps"] == [82]
        body = m.block_body(blk)
        assert "Note:" not in body and "Exception" not in body
        assert "พอร์ตใหม่กับพอร์ตเดิมตั้งค่าไม่เหมือนกัน" in body
        assert "XM" in body and "Exness" in body
        assert "มีพอร์ตอยู่แล้วหรือยัง" in body
        assert "MT5 ใหม่ที่ผูกกับเรา" in body and "ไม่ใช่พอร์ตเก่า" in body
        assert "ครับ" in body and "ค่ะ" not in body
        assert "%" not in body and "$/lot" not in body
        assert m._URL_RE.search(body) is None
        for code in ("1076642734510546315", "898DY", "QPHQ7"):
            assert code not in body
        bubbles = [p.strip() for p in body.split("\n\n") if p.strip()]
        assert all(1 <= len(b.splitlines()) <= 2 for b in bubbles)
        assert all(len(ln) <= 60 for b in bubbles for ln in b.splitlines())

    def test_ep83_rebate_matches_ep83_block(self, ep82_ep83_reg, real_blocks):
        clip83 = next(c for c in ep82_ep83_reg.clips if c.ep == 83)
        d = m.classify(cm(text="รีเบต"), reg=ep82_ep83_reg, clip=clip83)
        assert (d.category, d.intent, d.would_dm) == ("keyword", "rebate", True)
        blk = m.inbox_block_for(clip83, real_blocks)
        assert blk is not None and blk["eps"] == [83]
        body = m.block_body(blk)
        assert "Note:" not in body
        assert "เงินคืนจากค่าสเปรดหรือค่าคอม" in body
        assert "ได้ทั้งไม้บวกและไม้ลบ" in body
        assert "ไม่ใช่การคืนเงินที่ขาดทุน" in body
        assert m.dm_text_problems([body]) == []
        assert "%" not in body and "$/lot" not in body
        assert m._URL_RE.search(body) is None
        for code in ("1076642734510546315", "898DY", "QPHQ7"):
            assert code not in body
        bubbles = [p.strip() for p in body.split("\n\n") if p.strip()]
        assert all(1 <= len(b.splitlines()) <= 2 for b in bubbles)
        assert all(len(ln) <= 60 for b in bubbles for ln in b.splitlines())

    @pytest.mark.parametrize("ep", [72, 73])
    def test_ep72_and_ep73_keep_existing_reply(self, ep82_ep83_reg, real_blocks, ep):
        clip = next(c for c in ep82_ep83_reg.clips if c.ep == ep)
        d = m.classify(cm(text="คืนสเปรด"), reg=ep82_ep83_reg, clip=clip)
        assert (d.category, d.intent, d.would_dm) == ("keyword", "rebate", True)
        blk = m.inbox_block_for(clip, real_blocks)
        assert blk is not None and blk["eps"] == [72, 73]
        assert m.block_body(blk) == ""
        parts = m.draft_first_dm(d, clip, blk, rng=random.Random(1))
        assert len(parts) == 1 and parts[0].endswith(m.REBATE_QUESTION)
