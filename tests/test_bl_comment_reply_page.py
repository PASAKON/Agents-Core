"""StudioDriver against a FAKE Studio page in a real (headless) browser.

The page is tests/fixtures/bl_comment_reply/studio_page.html: made up by this test, with the SHAPE of the real
Studio comment list (the data-tt skeleton the CTO captured on 2026-12-15) and its BEHAVIOUR (the list asks the
server for the next page when its last cell scrolls into view; "View N replies" asks for a thread). Every
request the page makes is answered here or aborted: nothing reaches the network. Every name and text is synthetic.

Skipped when no Chromium is installed. On Contabo it needs an explicit executable_path and --no-sandbox.
"""
from __future__ import annotations

import json
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tools import bl_comment_reply as m                      # noqa: E402

pw_api = pytest.importorskip("playwright.sync_api")
FIX = Path(__file__).parent / "fixtures" / "bl_comment_reply"
HTML = (FIX / "studio_page.html").read_text(encoding="utf-8")
VIDEO_HTML = (FIX / "studio_video_page.html").read_text(encoding="utf-8")
PAGE_URL = "https://www.tiktok.com/tiktokstudio/comment"
API = "/tiktokstudio/api/web/commentsV2"
CLIP72 = "โบรกสายมืด กินเงิน 2 ต่อ"
PACE = 0.06                                                    # the driver's human waits, scaled down
PAGE_SIZE = 7


@pytest.fixture(scope="module")
def reg():
    return m.parse_registry((FIX / "keywords.md").read_text(encoding="utf-8"))


def find_chromium() -> str | None:
    import glob
    import os
    for pat in ("/root/.cache/ms-playwright/chromium-*/chrome-linux*/chrome",
                os.path.expanduser("~/.cache/ms-playwright/chromium-*/chrome-linux*/chrome"),
                os.path.expanduser("~/Library/Caches/ms-playwright/chromium-*/chrome-mac*/Chromium.app/Contents/MacOS/Chromium")):
        hits = sorted(glob.glob(pat))
        if hits:
            return hits[-1]
    return None


def v2(cid, handle, text, *, item="7001", desc="synthetic clip one", replies=0):
    return {"commentId": cid, "text": text, "createTime": 1765800000, "hasCreatorLiked": False, "likeCount": 0,
            "replyCount": replies, "user": {"uniqueId": handle, "nickname": handle.upper(), "uid": "u" + cid},
            "item": {"itemId": item, "desc": desc, "commentCount": 1}}


def world(n=18):
    """n top-level comments: two clips, a few with replies. Index 2 has a reply from US; index 5 a reply from a fan;
    index 8 has a reply count but a page that offers no 'view replies' control (hideReplies)."""
    out = []
    for i in range(n):
        c = v2(f"c{i:02d}", f"fan_{i:02d}", f"synthetic comment {i:02d}", item="7001" if i % 3 else "7002",
               desc="synthetic clip one" if i % 3 else "synthetic clip two")
        out.append(c)
    for i, count in ((2, 1), (5, 2), (8, 1)):
        if i < n:
            out[i]["replyCount"] = count
    if n > 8:
        out[8]["hideReplies"] = True
    return out


ECHO_ID = "7719929269111489999"          # the id the `sendecho` build's publish answer returns (made up)

REPLIES = {
    "c02": [v2("r1", "black_liquidity", "synthetic answer from us")],
    "c05": [v2("r2", "fan_x", "synthetic fan reply one"), v2("r3", "fan_y", "synthetic fan reply two")],
}


class Server:
    """Answers the fake page's requests; records them; aborts everything else."""

    def __init__(self, variant="ok", comments=None, replies=None, video="ok", video_up=True, clips=None):
        self.variant, self.comments = variant, world() if comments is None else comments
        self.replies = {k: list(v) for k, v in (REPLIES if replies is None else replies).items()}
        self.video, self.video_up, self.clips = video, video_up, clips or []
        self.calls: list[str] = []
        self.aborted: list[str] = []
        self.video_loads: list[str] = []                       # item ids whose per-video page was asked for
        self.published: list[tuple[str, str]] = []             # (comment id, text) the video page's send control posted
        self.publish_requests: list[tuple[str, str]] = []      # the same, for the page's own POST to the publish path
        self.publish_methods: list[str] = []                   # every method that hit the publish path (iter 6)

    def __call__(self, route):
        url = route.request.url
        u = urlsplit(url)
        if u.scheme == "https" and u.netloc == "www.tiktok.com" and u.path == "/tiktokstudio/comment":
            body = HTML.replace("__VARIANT__", self.variant).replace("__CLIPS__", json.dumps(self.clips))
            route.fulfill(status=200, content_type="text/html", body=body)
        elif u.netloc == "www.tiktok.com" and re.fullmatch(r"/tiktokstudio/comment/\d+", u.path) and self.video_up:
            item = u.path.rsplit("/", 1)[1]
            self.video_loads.append(item)
            mine = [x for x in self.comments if x["item"]["itemId"] == item]
            route.fulfill(status=200, content_type="text/html",
                          body=VIDEO_HTML.replace("__VARIANT__", self.video).replace("__COMMENTS__", json.dumps(mine)))
        elif u.netloc == "www.tiktok.com" and u.path == "/__test/publish":
            q = parse_qs(u.query)
            self.published.append((q["cid"][0], q["text"][0]))
            route.fulfill(status=204, body="")
        elif u.netloc == "www.tiktok.com" and u.path.startswith(m.PUBLISH_PATH):
            # the page's OWN reply submit (the fixture's send control). The driver only ever watches this: it must
            # never appear in `calls`/`aborted`, and a probe must never make it happen at all.
            q = parse_qs(u.query)
            self.publish_methods.append(route.request.method)
            if route.request.method == "POST":                 # only a POST is the submit (CTO iter 6)
                self.publish_requests.append((q.get("cid", [""])[0], q.get("text", [""])[0]))
            self.published.append((q.get("cid", [""])[0], q.get("text", [""])[0]))
            body = {"status_code": 0}
            if self.variant == "sendrefuse":
                body = {"status_code": 10005, "status_msg": "rate limited"}
            elif self.variant == "sendecho":              # an answer that carries the new comment's id
                cid, text = q.get("cid", [""])[0], q.get("text", [""])[0]
                body = {"status_code": 0, "comment": {"cid": ECHO_ID}}
                self.replies.setdefault(cid, []).append(v2(ECHO_ID, "black_liquidity", text))
                for c in self.comments:                   # the page's own reply count moves with it
                    if c.get("commentId") == cid:
                        c["replyCount"] = len(self.replies[cid])
            route.fulfill(status=200, content_type="application/json", body=json.dumps(body))
        elif u.netloc == "www.tiktok.com" and u.path == API:
            q = parse_qs(u.query)
            self.calls.append(u.query)
            if "parent" in q:
                body = {"comments": self.replies.get(q["parent"][0], []), "cursor": 0, "hasMore": False}
            else:
                pool = self.comments
                if "itemId" in q:
                    want_item = q["itemId"][0]
                    pool = [c for c in pool if (c.get("item") or {}).get("itemId") == want_item]
                cur = int(q.get("cursor", ["0"])[0])
                chunk = pool[cur:cur + PAGE_SIZE]
                body = {"comments": chunk, "cursor": cur + len(chunk), "hasMore": cur + PAGE_SIZE < len(pool)}
            route.fulfill(status=200, content_type="application/json", body=json.dumps(body))
        else:
            self.aborted.append(url)
            route.abort()


@pytest.fixture(scope="module")
def browser():
    exe = find_chromium()
    if not exe:
        pytest.skip("no Chromium installed")
    with pw_api.sync_playwright() as pw:
        try:
            b = pw.chromium.launch(executable_path=exe, headless=True, args=["--no-sandbox"])
        except Exception as exc:                              # pragma: no cover
            pytest.skip(f"chromium would not start: {type(exc).__name__}")
        yield b
        b.close()


@pytest.fixture
def make(browser):
    opened = []

    def go(variant="ok", surface="auto", **kw):
        ctx = browser.new_context()
        srv = Server(variant, **kw)
        ctx.route("**/*", srv)
        page = ctx.new_page()
        d = m.StudioDriver(page=page, pace=PACE, reply_surface=surface)
        d.open_comments()
        opened.append((ctx, d))
        return d, srv, page

    yield go
    for ctx, d in opened:
        d.close()
        ctx.close()


def names(cs):
    return [c.comment_id for c in cs]


class TestReadingThePage:
    def test_the_new_selectors_match_the_skeleton_and_the_page_is_read_to_the_end(self, make):
        d, srv, page = make()
        cs = d.list_comments(want=lambda c: False)                  # read the list, open no thread yet
        assert names(cs) == [f"c{i:02d}" for i in range(18)]
        assert (cs[0].author, cs[0].text, cs[0].item_id, cs[0].item_desc) == ("fan_00", "synthetic comment 00", "7002", "synthetic clip two")
        assert len(srv.calls) >= 3 and not any("parent=" in c for c in srv.calls[:3])        # three list pages, no more
        assert m.pick(page, "row").count() == 18                                              # one row per comment, none for the empty nested cells
        rows = d._dom_rows()
        assert [(r["handle"], r["text"]) for r in rows] == [(c.author, c.text) for c in cs]
        assert srv.aborted == []                                                               # nothing else was requested

    def test_an_opened_thread_adds_its_reply_rows_to_the_page(self, make):
        d, _srv, page = make()
        d.list_comments()                                                                      # the threads open: 1 + 2 reply rows join the list
        assert m.pick(page, "row").count() == 18 + 3

    def test_every_primary_selector_matches_exactly_what_the_skeleton_says(self, make):
        d, _srv, page = make()
        d.list_comments()
        assert m.pick(page, "row_author").count() >= 18 and m.pick(page, "row_text").count() >= 18
        assert page.locator(m.SEL["row_profile_link"][0]).count() >= 18
        one = m.pick(page, "row").first
        assert m.pick(one, "row_like").count() == 1                       # the heart; the more-menu button is not it
        assert m.pick(one, "row_more").count() == 1
        assert m.pick(one, "row_action").count() == 2                     # Reply and Delete share one hook
        assert one.get_by_text(m._REPLY_LABEL_RE).count() == 1            # told apart by text

    def test_paging_stops_at_max_pages(self, make):
        d, srv, _page = make()
        cs = d.list_comments(max_pages=2)
        assert len(cs) == 2 * PAGE_SIZE and len([c for c in srv.calls if "parent=" not in c]) == 2

    def test_paging_stops_when_the_server_says_there_is_no_more(self, make):
        d, srv, _ = make(comments=world(10))
        assert len(d.list_comments()) == 10
        assert len([c for c in srv.calls if "parent=" not in c]) == 2

    def test_stop_at_ends_the_paging_once_the_comment_is_seen(self, make):
        d, srv, _ = make()
        cs = d.list_comments(stop_at="c03", want=lambda c: False)
        assert "c03" in names(cs) and len(cs) == PAGE_SIZE and len(srv.calls) == 1

    def test_the_clip_filter_works_on_what_was_captured(self, make):
        d, _srv, _ = make()
        cs = d.list_comments()
        mine = m.select_by_clip(cs, item_ids=["7001"], clip_title="")
        assert mine and all(c.item_id == "7001" for c in mine) and len(mine) < len(cs)

    def test_the_driver_never_makes_the_signed_request_itself(self, make):
        d, srv, _ = make()
        d.list_comments()
        assert srv.aborted == [] and all("X-Bogus=FIXTUREONLY" in q for q in srv.calls)    # only the page's own call, unchanged

    def test_an_empty_account_is_stale_not_an_empty_table(self, make):
        d, _srv, _ = make(comments=[])
        with pytest.raises(m.SelectorsStale, match="0 comment rows"):
            d.list_comments()


class TestRepliesAreReadThroughThePagesOwnControl:
    def test_a_reply_from_us_is_read_so_the_comment_is_already_answered(self, make, reg):
        d, srv, _ = make()
        c2 = next(c for c in d.list_comments() if c.comment_id == "c02")
        assert c2.replies_loaded and [r.is_ours for r in c2.replies] == [True]
        assert any("parent=c02" in q for q in srv.calls)
        c2.text = "คืนสเปรด"                                                    # make it a keyword comment: it must still be skipped
        dec = m.classify(c2, reg=reg, clip=m.match_clip(CLIP72, reg))
        assert (dec.category, dec.reason) == ("skipped", "already_answered")

    def test_a_comment_whose_thread_could_not_be_loaded_is_unsure_not_answered_or_replied(self, make, reg):
        d, _srv, _ = make()
        c8 = next(c for c in d.list_comments() if c.comment_id == "c08")
        c8.text = "คืนสเปรด"
        dec = m.classify(c8, reg=reg, clip=m.match_clip(CLIP72, reg))
        assert (dec.category, dec.reason, dec.unsure) == ("skipped", "replies_not_loaded", True)

    def test_fan_replies_are_read_and_are_not_an_answer(self, make):
        d, _srv, _ = make()
        c5 = next(c for c in d.list_comments() if c.comment_id == "c05")
        assert c5.replies_loaded and [r.author for r in c5.replies] == ["fan_x", "fan_y"] and not any(r.is_ours for r in c5.replies)

    def test_a_list_page_that_arrives_while_a_thread_opens_is_never_attached_as_a_reply(self, make):
        d, srv, _ = make("noisy")
        cs = d.list_comments(max_pages=1)
        c5 = next(c for c in cs if c.comment_id == "c05")
        assert [r.author for r in c5.replies] == ["fan_x", "fan_y"]          # not fan_07 .. fan_13 from the stray list page
        c2 = next(c for c in cs if c.comment_id == "c02")
        assert [r.author for r in c2.replies] == ["black_liquidity"]
        assert any("cursor=7" in q for q in srv.calls)                       # the stray page really was requested and captured

    def test_a_reply_count_with_no_control_stays_not_loaded(self, make):
        d, _srv, _ = make()
        c8 = next(c for c in d.list_comments() if c.comment_id == "c08")
        assert c8.reply_count == 1 and not c8.replies_loaded and c8.replies == []

    def test_only_the_wanted_comments_have_their_threads_opened(self, make):
        d, srv, _ = make()
        cs = d.list_comments(want=lambda c: c.comment_id == "c05")
        assert [q for q in srv.calls if "parent=" in q] == [q for q in srv.calls if "parent=c05" in q] and len([q for q in srv.calls if "parent=" in q]) == 1
        assert next(c for c in cs if c.comment_id == "c02").replies_loaded is False

    def test_the_thread_open_never_clicked_reply_or_delete(self, make):
        d, _srv, page = make()
        d.list_comments()
        clicked = page.evaluate("window.__clicked")
        assert clicked and set(clicked) == {"expand"} and not page.evaluate("window.__deleted")


class TestStaleAndFallbackSelectors:
    def test_a_renamed_dom_raises_selectors_stale(self, make):
        d, _srv, _ = make("renamed")
        with pytest.raises(m.SelectorsStale, match="selectors stale: 0 comment rows"):
            d.list_comments()

    def test_the_old_guesses_still_work_as_fallbacks_when_the_new_hooks_are_gone(self, make):
        d, _srv, _ = make("legacy")
        cs = d.list_comments(max_pages=1)
        assert len(cs) == PAGE_SIZE and len(d._dom_rows()) >= PAGE_SIZE

    def test_rows_on_screen_but_no_response_seen_is_a_stale_capture(self, make):
        d, _srv, _ = make("silent")
        with pytest.raises(m.SelectorsStale, match="response capture stale"):
            d.list_comments()

    def test_main_exits_6_against_the_renamed_page_and_writes_no_table(self, browser, tmp_path, monkeypatch, capsys):
        ctx = browser.new_context()
        ctx.route("**/*", Server("renamed"))
        page = ctx.new_page()
        Real = m.StudioDriver

        class OnTheFakePage(Real):
            def __init__(self, *a, **k):
                super().__init__(page=page, pace=PACE)

        monkeypatch.setattr(m, "StudioDriver", OnTheFakePage)
        out = tmp_path / "out.md"
        try:
            rc = m.main(["--dry-run", "--no-home-lock", "--no-model", "--keywords", str(FIX / "keywords.md"),
                         "--inbox-replies", str(FIX / "inbox-replies.md"), "--state-dir", str(tmp_path / "st"), "--out", str(out)])
        finally:
            ctx.close()
        err = capsys.readouterr().err
        assert rc == m.EXIT_SELECTORS_STALE == 6 and "SELECTORS STALE" in err and not out.exists()


class TestDeleteOnARealDom:
    def test_delete_is_refused_whatever_the_purpose_and_never_clicked(self, make):
        d, _srv, page = make()
        d.list_comments(max_pages=1)
        row = m.pick(page, "row").first
        delete = row.get_by_text("Delete", exact=True)
        assert delete.count() == 1
        for purpose in ("reply", "like", "send", "nav", "composer"):
            with pytest.raises(m.NeverClick):
                d._click(delete, purpose)
        with pytest.raises(m.NeverClick):
            d.click_nav(delete)
        with pytest.raises(m.NeverClick):
            d.click_nav(delete, expand=True)
        assert "delete" not in page.evaluate("window.__clicked") and page.evaluate("window.__deleted") is False

    def test_the_container_around_delete_is_refused_too(self, make):
        d, _srv, page = make()
        d.list_comments(max_pages=1)
        containers = m.pick(m.pick(page, "row").first, "row_action")
        labels = [containers.nth(i).inner_text().strip() for i in range(containers.count())]
        assert labels == ["Reply", "Delete"]
        with pytest.raises(m.NeverClick):
            d._click(containers.nth(1), "reply")
        assert page.evaluate("window.__deleted") is False

    def test_the_more_menu_button_is_refused(self, make):
        d, _srv, page = make()
        d.list_comments(max_pages=1)
        more = m.pick(m.pick(page, "row").first, "row_more").first
        with pytest.raises(m.NeverClick, match="more-menu"):
            d._click(more, "nav")
        assert "more" not in page.evaluate("window.__clicked")

    def test_a_reply_clicks_reply_and_post_and_nothing_else(self, make):
        d, _srv, page = make()
        d.list_comments(max_pages=1, want=lambda c: False)
        d.post_reply("c01", "synthetic reply text")
        assert page.evaluate("window.__clicked") == ["reply", "post"]
        assert page.evaluate("window.__posted") == ["synthetic reply text"] and page.evaluate("window.__deleted") is False

    def test_a_row_with_an_open_thread_still_has_one_reply_control(self, make):
        d, _srv, page = make()
        d.list_comments()                                                                   # opens c05's thread: two nested reply rows
        row = d._row_for(next(c for c in d._known.values() if c.comment_id == "c05"))
        assert row.get_by_text(m._REPLY_LABEL_RE).count() == 3                              # the row plus its two nested replies...
        assert d._own(row).get_by_text(m._REPLY_LABEL_RE).count() == 1                      # ...but the comment's own part has one
        page.evaluate("window.__clicked.length = 0")
        d.post_reply("c05", "synthetic reply text")
        assert page.evaluate("window.__clicked") == ["reply", "post"] and page.evaluate("window.__deleted") is False

    def test_a_like_clicks_the_heart_and_never_the_more_menu(self, make):
        d, _srv, page = make()
        d.list_comments(max_pages=1, want=lambda c: False)
        assert d.is_liked("c01") is None                                                    # no aria-pressed in the skeleton: unknown
        d.click_like("c01")
        assert page.evaluate("window.__clicked") == ["like"]

    def test_two_rows_with_the_same_author_and_text_refuse_to_act(self, make):
        cs = world(7)
        cs[4] = v2("c04", cs[3]["user"]["uniqueId"], cs[3]["text"])
        d, _srv, page = make(comments=cs)
        d.list_comments(want=lambda c: False)
        with pytest.raises(RuntimeError, match="missing or ambiguous"):
            d.post_reply("c03", "synthetic reply text")
        assert page.evaluate("window.__clicked") == []


class TestPagingSurvivesAnUnstableRow:
    def test_a_row_that_never_settles_does_not_crash_the_read(self, make, monkeypatch):
        """Seen live on 2026-12-16 (1 run in 9): scroll_into_view_if_needed timed out on "waiting for element to be
        stable" and the whole read died with a bare TimeoutError. The read now falls back to the wheel nudge."""
        d, _srv, _page = make()
        calls = []

        def never_stable(self, **kw):
            calls.append(kw)
            raise pw_api.TimeoutError("Locator.scroll_into_view_if_needed: waiting for element to be stable")

        monkeypatch.setattr(pw_api.Locator, "scroll_into_view_if_needed", never_stable)
        got = d.list_comments(max_pages=3, want=lambda c: False)
        assert calls and len(got) >= PAGE_SIZE


class TestTheEditorOpensWhateverTheListDoes:
    """CTO iter 3 (2026-12-16): the live run stopped at "open the reply composer: nothing on the page matched
    SEL['composer']" although nothing was wrong with the selectors. Measured on the real page in a tab of our own: the
    comment list is VIRTUALISED, so opening the editor re-renders it and the row's index moves (9 -> 8, rows rendered
    12 -> 17) while the editor sits in the right row; the old code looked in `rows.nth(9)`, a different row.
    The fake page models that (`drift`), a late editor (`slow`), a swallowed first click (`lostfirst`) and a list
    that draws only a window of its rows (`virtual`)."""

    ROW = 'div[data-tt="components_CommentCell_FlexColumn"]:has(> div[data-tt="components_MessageCell_FlexColumn"])'

    def test_the_editor_is_found_in_its_own_row_after_the_list_re_rendered_under_us(self, make):
        d, _srv, page = make("drift")
        d.list_comments(max_pages=1, want=lambda c: False)
        d.post_reply("c05", "synthetic reply text")
        assert page.evaluate("window.__drifted") == 2                     # the list really did re-render under us
        assert page.evaluate("window.__postedFor") == ["c05"]             # the text went to c05's editor, no other
        assert page.evaluate("window.__posted") == ["synthetic reply text"]
        assert page.evaluate("window.__clicked") == ["reply", "post"]     # one Reply click, one send click
        assert page.evaluate("window.__deleted") is False

    def test_the_old_positional_lookup_would_have_missed_it(self, make):
        """The measured failure, kept as a test of the fake page itself: after the re-render the index the row had
        before the click points at another row, which holds no textarea."""
        d, _srv, page = make("drift")
        d.list_comments(max_pages=1, want=lambda c: False)
        c = d._known["c05"]
        i = d._row_index(c)
        d._click(d._element(m.pick(d._own(d._row_for(c)), "reply_trigger").first), "reply")
        page.wait_for_function("document.querySelectorAll('textarea').length === 1")
        assert d._row_index(c) == i - 2                                    # the row moved
        positional = m.pick(page, "row").nth(i)
        assert positional.locator("textarea").count() == 0                 # what the old code looked at
        assert d._composer_of(c) is not None                               # what the new code finds

    def test_a_slow_editor_is_waited_for_not_clicked_again(self, make):
        d, _srv, page = make("slow")
        d.list_comments(max_pages=1, want=lambda c: False)
        d.post_reply("c03", "synthetic reply text")
        assert page.evaluate("window.__clicked") == ["reply", "post"]     # a second Reply click would have closed it
        assert page.evaluate("window.__postedFor") == ["c03"]

    def test_a_swallowed_first_click_is_followed_by_exactly_one_more(self, make):
        d, _srv, page = make("lostfirst")
        d.list_comments(max_pages=1, want=lambda c: False)
        d.post_reply("c03", "synthetic reply text")
        assert page.evaluate("window.__clicked") == ["reply", "reply", "post"]
        assert page.evaluate("window.__posted") == ["synthetic reply text"]
        assert page.evaluate("window.__deleted") is False

    def test_an_editor_that_never_opens_tries_every_mechanism_and_puts_the_census_first(self, make):
        d, _srv, page = make("noeditor", surface="account")
        d.list_comments(max_pages=1, want=lambda c: False)
        with pytest.raises(m.StepFailed) as exc:
            d.post_reply("c03", "synthetic reply text")
        msg = str(exc.value)
        assert msg.startswith("open the reply composer on the account surface: nothing matched SEL['composer']")
        assert "textareas on the page: 0" in msg and "row found: True" in msg
        # the census and what each step did come BEFORE the long selector list (the ledger keeps the first 700 chars)
        assert msg.index("attempts:") < msg.index("SEL['composer'] =", msg.index("attempts:"))
        for mech in m.REPLY_MECHANISMS:
            assert f"{mech}=nothing_happened" in msg
        assert [e["mechanism"] for e in d.reply_trace] == list(m.REPLY_MECHANISMS)
        assert page.evaluate("window.__posted") == []

    def test_an_editor_open_in_another_row_is_left_alone_and_our_own_is_opened(self, make):
        d, _srv, page = make("prefilled")                                  # c00's editor is open with a draft in it
        d.list_comments(max_pages=1, want=lambda c: False)
        d.post_reply("c05", "synthetic reply text")
        assert page.evaluate("window.__postedFor") == ["c05"]
        assert page.evaluate("window.__clicked").count("reply") == 1
        assert page.locator("textarea").count() == 1                       # c05's editor closed itself on send
        assert page.locator("textarea").input_value() == "leftover draft"  # c00's draft was never touched

    def test_the_composer_is_looked_for_again_just_before_the_second_click(self, make):
        """A late editor must not be clicked shut: the second Reply click happens only if a fresh look, taken after
        the first wait ran out, still finds no composer (Reply is a toggle)."""
        d, _srv, page = make("noeditor")                                   # the page itself never opens one
        d.list_comments(max_pages=1, want=lambda c: False)
        state = {"waited": False}
        real_until = d._until

        def until(fn, ms):
            out = real_until(fn, ms)
            state["waited"] = True                                         # the first wait has now run out
            return out

        d._until = until
        d._composer_of = lambda c: "LATE-BOX" if state["waited"] else None  # ...and the editor shows up right then
        assert d._open_reply_editor(d._known["c03"]) == "LATE-BOX"
        assert page.evaluate("window.__clicked") == ["reply"]              # one click only: no second one to close it

    def test_a_composer_in_another_row_is_not_this_comments_composer(self, make):
        d, _srv, page = make("prefilled")
        d.list_comments(max_pages=1, want=lambda c: False)
        theirs = d._composer_of(d._known["c00"])
        assert theirs is not None and d._owns(theirs, d._known["c00"])
        assert not d._owns(theirs, d._known["c05"])
        assert d._composer_of(d._known["c05"]) is None                     # c05 has no editor: c00's is not offered

    def test_a_row_the_list_has_not_drawn_is_scrolled_into_the_dom_then_replied_to(self, make):
        d, _srv, page = make("virtual")
        d.list_comments(max_pages=1, want=lambda c: False)
        assert page.locator(self.ROW).count() == 5                         # only a window of the 7 loaded rows is drawn
        assert d._row_for(d._known["c06"]) is None
        d.post_reply("c06", "synthetic reply text")
        assert page.evaluate("window.__postedFor") == ["c06"]

    def test_a_comment_that_is_nowhere_on_the_page_is_a_refusal_not_a_guess(self, make, monkeypatch):
        monkeypatch.setattr(m, "FIND_ROW_SCROLL_STEPS", 2)
        d, _srv, page = make("virtual")
        d.list_comments(max_pages=1, want=lambda c: False)
        ghost = m.Comment(**{**d._known["c06"].__dict__, "comment_id": "ghost", "author": "nobody_here"})
        d._known["ghost"] = ghost
        assert d._find_row(ghost) is None
        with pytest.raises(RuntimeError, match="refusing to reply"):
            d.post_reply("ghost", "synthetic reply text")
        assert page.evaluate("window.__clicked") == [] and page.evaluate("window.__posted") == []

    def test_the_heart_is_one_element_proved_to_be_the_comments_own(self, make):
        d, _srv, page = make("drift")
        d.list_comments(max_pages=1, want=lambda c: False)
        h = d._heart("c05")
        assert h is not None and d._owns(h, d._known["c05"]) and not d._owns(h, d._known["c04"])


class TestTheReplyActOnTheRealShape:
    """The reply act against the shape proved on the REAL page on 2026-12-16 (task-b6a79000, contabo:9282):
    the Reply cell TOGGLES an inline editor; the composer is a plain textarea[placeholder="Reply to comment"];
    the send control (components_CommentInputEditor_TUXButton) EXISTS ONLY ONCE THE BOX HOLDS TEXT."""

    def test_the_reply_trigger_is_the_reply_cell_and_never_the_delete_cell(self, make):
        d, _srv, page = make()
        d.list_comments(max_pages=1, want=lambda c: False)
        own = m.StudioDriver._own(m.pick(page, "row").first)               # the row's own message column
        trig = m.pick(own, "reply_trigger")
        assert trig.count() == 1 and trig.first.inner_text().strip() == "Reply"
        for css in m.SEL["reply_trigger"]:
            hits = own.locator(css)
            assert all("delete" not in (hits.nth(i).inner_text() or "").lower() for i in range(hits.count()))

    def test_the_composer_and_the_send_control_are_both_absent_until_reply_is_clicked(self, make):
        d, _srv, page = make()
        d.list_comments(max_pages=1, want=lambda c: False)
        assert page.locator(m.SEL["editor"][0]).count() == 0 and page.locator(m.SEL["composer"][0]).count() == 0
        assert page.locator("textarea").count() == 0                       # the real page holds no textarea at rest
        d.post_reply("c01", "synthetic reply text")
        assert page.evaluate("window.__clicked") == ["reply", "post"]
        assert page.evaluate("window.__posted") == ["synthetic reply text"]

    def test_the_send_control_is_waited_for_because_it_does_not_exist_until_the_text_lands(self, make):
        d, _srv, page = make()
        d.list_comments(max_pages=1, want=lambda c: False)
        seen, real = [], d._click

        def spy(loc, purpose, **kw):
            seen.append((purpose, page.locator(m.SEL["send_btn"][0]).count()))
            return real(loc, purpose, **kw)

        d._click = spy
        d.post_reply("c01", "synthetic reply text")
        assert seen == [("reply", 0), ("composer", 0), ("send", 1)]

    def test_reply_is_clicked_exactly_once_because_a_second_click_would_close_the_editor(self, make):
        d, _srv, page = make()
        d.list_comments(max_pages=1, want=lambda c: False)
        d.post_reply("c01", "synthetic reply text")
        assert page.evaluate("window.__clicked").count("reply") == 1
        assert page.evaluate("window.__deleted") is False

    def test_an_editor_already_open_is_used_as_it_is_and_its_leftover_draft_is_cleared(self, make):
        d, _srv, page = make("prefilled")
        d.list_comments(max_pages=1, want=lambda c: False)
        assert page.locator(m.SEL["composer"][0]).count() == 1             # c00's editor is open before we act
        d.post_reply("c00", "synthetic reply text")
        assert "reply" not in page.evaluate("window.__clicked")            # NOT clicked: that would toggle it shut
        assert page.evaluate("window.__posted") == ["synthetic reply text"]  # the leftover draft was not posted

    def test_a_trigger_that_opens_no_editor_names_the_composer_step(self, make):
        d, _srv, page = make("noeditor", surface="account")
        d.list_comments(max_pages=1, want=lambda c: False)
        with pytest.raises(m.StepFailed, match="open the reply composer"):
            d.post_reply("c01", "synthetic reply text")
        assert page.evaluate("window.__posted") == []                      # nothing was typed, nothing was sent

    def test_a_send_control_that_never_appears_names_the_send_step(self, make):
        d, _srv, page = make("nosend")
        d.list_comments(max_pages=1, want=lambda c: False)
        with pytest.raises(m.StepFailed, match="the send control after the composer took"):
            d.post_reply("c01", "synthetic reply text")
        assert page.evaluate("window.__clicked") == ["reply"]              # never "post"
        assert page.evaluate("window.__posted") == []

    def test_no_step_of_the_reply_act_ever_reaches_a_bare_timeout_error(self, make):
        """What the CTO's run printed: `verify_failed TimeoutError`, with no word about which step was missing."""
        for variant in ("noeditor", "nosend"):
            d, _srv, _page = make(variant, surface="account")
            d.list_comments(max_pages=1, want=lambda c: False)
            with pytest.raises(m.StepFailed) as exc:
                d.post_reply("c01", "synthetic reply text")
            assert isinstance(exc.value, RuntimeError) and "TimeoutError" not in str(exc.value)
            assert "SEL[" in str(exc.value)


# ═════════════════════════════ CTO iteration 4: the Reply click that did nothing ═════════════════════════════
def reply_clicks(page):
    return [x for x in page.evaluate("window.__clicked") if x == "reply"]


class TestTheLadderPastAReplyClickThatDoesNothing:
    """On 2026-12-16 the CTO's own tab ignored every Reply click on /tiktokstudio/comment: no editor, an identical
    page. The cause is not known, so the act does not bet on one click: real click, then the page's own handler
    fired without the mouse (past a cover), then both again after a fresh load (a stale tab). It looks BEFORE
    every step because Reply is a toggle, and it writes down what each step did."""

    def test_a_cover_over_reply_is_passed_by_firing_the_handler_without_the_mouse(self, make):
        d, _srv, page = make("covered", surface="account")
        d.list_comments(max_pages=1, want=lambda c: False)
        d.post_reply("c03", "synthetic reply text")
        assert page.evaluate("window.__postedFor") == ["c03"]
        assert page.evaluate("window.__clicked") == ["reply", "post"]       # the mouse click never reached the handler
        click, dispatch = d.reply_trace
        assert (click["mechanism"], dispatch["mechanism"]) == ("click", "dispatch")
        assert click["result"].startswith("click_failed") and dispatch["result"] == "opened"
        assert click["before"]["top_is_control"] is False                   # the evidence: something else was on top
        assert click["before"]["top"] == "div"

    def test_a_dead_first_load_is_passed_by_a_fresh_load(self, make):
        d, _srv, page = make("stale", surface="account")
        d.list_comments(max_pages=1, want=lambda c: False)
        d.post_reply("c03", "synthetic reply text")
        assert [e["mechanism"] for e in d.reply_trace] == ["click", "dispatch", "reload_click"]
        assert [e["result"] for e in d.reply_trace] == ["nothing_happened", "nothing_happened", "opened"]
        assert d.reply_trace[2]["reloaded"] is True
        assert page.evaluate("window.__postedFor") == ["c03"] and page.evaluate("window.__posted") == ["synthetic reply text"]

    def test_the_first_mechanism_that_works_ends_the_ladder(self, make):
        d, _srv, page = make("ok", surface="account")
        d.list_comments(max_pages=1, want=lambda c: False)
        d.post_reply("c01", "synthetic reply text")
        assert [e["mechanism"] for e in d.reply_trace] == ["click"] and len(reply_clicks(page)) == 1

    def test_the_trace_names_what_the_page_looked_like_when_it_did_not_react(self, make):
        d, _srv, _page = make("covered", surface="account")
        d.list_comments(max_pages=1, want=lambda c: False)
        d.post_reply("c03", "synthetic reply text")
        # a failure message built from the same trace says it in words
        text = d._trace_text()
        assert "click=click_failed" in text and "covered by div" in text and "dispatch=opened" in text
        for key in ("visible", "focus", "size", "top", "top_is_control", "react_onclick", "editors", "textareas"):
            assert key in d.reply_trace[0]["before"], key

    def test_the_pages_own_errors_are_kept_and_reported_with_the_step_that_saw_them(self, make):
        d, _srv, page = make("noeditor", surface="account")
        d.list_comments(max_pages=1, want=lambda c: False)
        real = d._reply_state

        def noisy(ctl):                                                     # a render that throws, right after our click
            page.evaluate("setTimeout(() => { throw new Error('synthetic render failure'); }, 0)")
            return real(ctl)

        d._reply_state = noisy
        with pytest.raises(m.StepFailed) as exc:
            d.post_reply("c03", "synthetic reply text")
        assert "page error" in str(exc.value) and any("synthetic render failure" in e for e in d._page_errors)

    def test_an_open_editor_is_never_clicked_shut_by_a_later_mechanism(self, make):
        """The toggle: if the editor shows up late, after the first wait, the next mechanism must not run."""
        d, _srv, page = make("slow", surface="account")                    # the editor renders 150 ms after the click
        d.list_comments(max_pages=1, want=lambda c: False)
        d.post_reply("c03", "synthetic reply text")
        assert page.evaluate("window.__clicked") == ["reply", "post"]
        assert [e["mechanism"] for e in d.reply_trace] == ["click"]

    def test_a_dispatch_is_vetoed_on_delete_exactly_like_a_click(self, make):
        d, _srv, page = make("ok", surface="account")
        d.list_comments(max_pages=1, want=lambda c: False)
        delete = m.pick(page, "row").first.get_by_text("Delete", exact=True)
        assert delete.count() == 1
        with pytest.raises(m.NeverClick):
            d._click(delete, "reply", how="dispatch")
        assert page.evaluate("window.__deleted") is False and "delete" not in page.evaluate("window.__clicked")


class TestTheVideoSurface:
    """/tiktokstudio/comment/<item_id> is the OLD design: a row is CommentListCells_Container, the author is a name in
    plain text (no /@handle link), Reply is a TUX text button, the editor is CommentInputEditor_Container. The fake
    page (studio_video_page.html) has that shape; the data-tt names were read from Studio's own bundle."""

    def test_the_video_page_opens_the_right_comments_editor_and_posts(self, make):
        d, srv, page = make("noeditor", surface="video")
        d.list_comments(max_pages=1, want=lambda c: False)
        c = d._known["c03"]
        d.post_reply("c03", "synthetic reply text")
        assert srv.video_loads == [c.item_id] and srv.published == [("c03", "synthetic reply text")]
        assert page.evaluate("window.__clicked") == ["reply", "post"] and page.evaluate("window.__deleted") is False
        assert urlsplit(page.url).path == f"/tiktokstudio/comment/{c.item_id}"
        assert d._expected_url == page.url and d.page_changed_under_us() is False     # our own navigation, not someone's
        assert page.locator("#postbox").input_value() == ""                           # the post-level box was never used

    def test_the_post_level_comment_box_is_never_touched(self, make):
        d, _srv, page = make("noeditor", surface="video")
        d.list_comments(max_pages=1, want=lambda c: False)
        d.post_reply("c03", "synthetic reply text")
        assert not [x for x in page.evaluate("window.__clicked") if x.startswith("POSTBOX")]
        assert page.locator("#postbox").input_value() == ""

    def test_the_old_designs_selectors_match_the_old_page_and_the_new_ones_do_not(self, make):
        d, _srv, page = make("noeditor", surface="video")
        d.list_comments(max_pages=1, want=lambda c: False)
        d._goto_video(d._known["c03"])
        rows = m.pick(page, "row")
        assert rows.count() == 6 and "CommentListCells_Container" in m.SEL["row"][1]    # item 7002: c00 c03 c06 c09 c12 c15
        assert page.locator(m.SEL["row"][0]).count() == 0                               # the new design's row: none here
        own = m.StudioDriver._own(rows.first)
        trig = m.StudioDriver._reply_trigger(d, own)
        assert trig.count() == 1 and trig.first.inner_text().strip() == "Reply"
        assert m.pick(own, "row_name").count() == 1 and m.pick(page, "row_profile_link").count() == 0

    def test_a_row_is_known_by_its_displayed_name_and_text_when_the_page_has_no_link(self, make):
        d, _srv, page = make("noeditor", surface="video")
        d.list_comments(max_pages=1, want=lambda c: False)
        c = d._known["c03"]
        d._goto_video(c)
        got = d._dom_rows()
        assert got[1] == {"handle": "", "name": "fan_03", "text": "synthetic comment 03"} and m._row_is(got[1], c)
        assert not m._row_is(got[1], d._known["c06"]) and not m._row_is(got[2], c)

    def test_the_display_name_stands_in_for_the_handle_when_that_is_what_the_page_shows(self, make):
        d, srv, page = make("noeditor", surface="video", video="nickname")
        d.list_comments(max_pages=1, want=lambda c: False)
        assert d._known["c03"].author_name == "FAN_03"
        d.post_reply("c03", "synthetic reply text")
        assert srv.published == [("c03", "synthetic reply text")]

    def test_two_rows_that_fit_are_ambiguous_and_nothing_is_clicked(self, make):
        twins = [v2("d1", "dup_user", "same words", item="7003"), v2("d2", "dup_user", "same words", item="7003")]
        d, srv, page = make("noeditor", surface="video", comments=twins)
        d.list_comments(max_pages=1, want=lambda c: False)
        with pytest.raises(m.StepFailed, match="row is not on the page"):
            d.post_reply("d1", "synthetic reply text")
        assert page.evaluate("window.__clicked") == [] and srv.published == []

    def test_a_comment_with_no_item_id_never_leaves_the_account_page(self, make):
        d, srv, page = make("noeditor", surface="video", comments=[v2("n1", "no_item", "synthetic words", item="")])
        d.list_comments(max_pages=1, want=lambda c: False)
        with pytest.raises(m.StepFailed, match="no usable item id"):
            d.post_reply("n1", "synthetic reply text")
        assert urlsplit(page.url).path == "/tiktokstudio/comment" and srv.video_loads == []

    def test_an_item_id_that_is_not_digits_is_never_put_in_a_url(self, make):
        d, srv, page = make("noeditor", surface="video")
        d.list_comments(max_pages=1, want=lambda c: False)
        d._known["c03"].item_id = "../../login"
        with pytest.raises(m.StepFailed, match="no usable item id"):
            d.post_reply("c03", "synthetic reply text")
        assert srv.video_loads == [] and urlsplit(page.url).path == "/tiktokstudio/comment"

    def test_a_video_page_that_will_not_load_is_a_failed_step_not_a_crash(self, make):
        d, _srv, page = make("noeditor", surface="video", video_up=False)
        d.list_comments(max_pages=1, want=lambda c: False)
        with pytest.raises(m.StepFailed, match="would not load"):
            d.post_reply("c03", "synthetic reply text")

    def test_a_video_page_whose_reply_does_nothing_names_the_surface_and_every_step(self, make):
        d, srv, _page = make("noeditor", surface="video", video="dead")
        d.list_comments(max_pages=1, want=lambda c: False)
        with pytest.raises(m.StepFailed) as exc:
            d.post_reply("c03", "synthetic reply text")
        msg = str(exc.value)
        assert msg.startswith("open the reply composer on the video surface") and "attempts:" in msg
        assert [e["mechanism"] for e in d.reply_trace] == list(m.REPLY_MECHANISMS)
        assert srv.published == []


class TestChoosingTheSurface:
    def test_auto_falls_back_to_the_video_page_when_no_mechanism_opens_the_account_editor(self, make):
        d, srv, page = make("noeditor", surface="auto")
        d.list_comments(max_pages=1, want=lambda c: False)
        d.post_reply("c03", "synthetic reply text")
        assert srv.published == [("c03", "synthetic reply text")]
        assert d._surface_ok == "video" and d._surface_order() == ("video", "account")   # remembered for the next reply

    def test_auto_stays_on_the_account_page_when_it_works(self, make):
        d, srv, page = make("ok", surface="auto")
        d.list_comments(max_pages=1, want=lambda c: False)
        d.post_reply("c01", "synthetic reply text")
        assert srv.video_loads == [] and d._surface_ok == "account"
        assert page.evaluate("window.__postedFor") == ["c01"]

    def test_a_pinned_surface_is_the_only_one_tried(self, make):
        d, srv, _page = make("noeditor", surface="account")
        d.list_comments(max_pages=1, want=lambda c: False)
        with pytest.raises(m.StepFailed):
            d.post_reply("c03", "synthetic reply text")
        assert srv.video_loads == []                                         # never left the account page

    def test_when_both_surfaces_fail_one_error_names_both_and_nothing_was_typed(self, make):
        d, srv, _page = make("noeditor", surface="auto", video="dead")
        d.list_comments(max_pages=1, want=lambda c: False)
        with pytest.raises(m.StepFailed) as exc:
            d.post_reply("c03", "synthetic reply text")
        msg = str(exc.value)
        assert "on the account surface" in msg and "on the video surface" in msg and " || " in msg
        assert srv.published == [] and d._surface_ok == ""

    def test_an_unknown_surface_is_refused_at_construction(self):
        with pytest.raises(ValueError):
            m.StudioDriver(page=object(), reply_surface="inbox")

    def test_a_reply_posted_on_the_video_page_leaves_the_driver_where_the_next_read_expects(self, make):
        d, srv, page = make("noeditor", surface="video")
        d.list_comments(max_pages=1, want=lambda c: False)
        d.post_reply("c03", "synthetic reply text")
        assert d.page_changed_under_us() is False
        d._back_to_comments()                                                # the engine's next step: back to the list
        assert urlsplit(page.url).path == "/tiktokstudio/comment"


class TestTheProbeNeverSends:
    def comment(self, d):
        return next(c for c in d._known.values() if not c.is_ours)

    def test_the_default_probe_opens_both_surfaces_and_types_nothing(self, make):
        d, srv, page = make("ok")
        d.list_comments(max_pages=1, want=lambda c: False)
        seen, real = [], d._click
        d._click = lambda loc, purpose, **kw: (seen.append(purpose), real(loc, purpose, **kw))[1]
        reports = [d.probe_reply(self.comment(d), sf) for sf in ("account", "video")]
        assert [r["opened"] for r in reports] == [True, True]
        assert [r["typed"] for r in reports] == [False, False] and srv.published == []
        assert set(seen) == {"reply"}                                        # no composer click, no send click
        assert reports[0]["opened_by"] == "click" and reports[0]["trace"][0]["before"]["top_is_control"] is True
        assert page.locator("textarea").count() == 0                         # a fresh load: no editor left behind

    def test_with_live_the_probe_types_a_throwaway_line_looks_for_send_and_empties_the_box(self, make):
        d, srv, page = make("ok")
        d.list_comments(max_pages=1, want=lambda c: False)
        seen, real = [], d._click
        d._click = lambda loc, purpose, **kw: (seen.append(purpose), real(loc, purpose, **kw))[1]
        for sf in ("account", "video"):
            r = d.probe_reply(self.comment(d), sf, type_text=True)
            assert r["opened"] and r["typed"] is True and r["send_control_present"] is True and r["box_emptied"] is True
        assert "send" not in seen and srv.published == []                    # the send control was only LOOKED for

    def test_the_probe_reports_a_surface_that_did_not_open_and_why(self, make):
        d, _srv, _page = make("noeditor", video="dead")
        d.list_comments(max_pages=1, want=lambda c: False)
        a, v = (d.probe_reply(self.comment(d), sf) for sf in ("account", "video"))
        assert not a["opened"] and not v["opened"]
        assert "account surface" in a["error"] and "video surface" in v["error"]
        assert [e["mechanism"] for e in a["trace"]] == list(m.REPLY_MECHANISMS)


# ═════════════════════════ CTO iteration 5: the send click that posted nothing ═════════════════════════════
class TestTheSubmitIsProvedOnTheWire:
    """On 2026-12-17 (CTO iter 5) live12/live13 typed the whole reply, clicked SEL['send_btn'], watched the box
    empty — and TikTok had been sent NOTHING: no request with "comment" in it ever left the page, and the CEO
    could not see a reply in the app. So a submit is now believed only when the page's own POST to the publish
    path is on the wire (`api_comment_publish` in the Studio bundle), and the click itself is tried in turn.
    Every variant below is synthetic; none of them is real page data."""

    def post(self, make, variant, cid="c01", text="synthetic reply text"):
        d, srv, page = make(variant, surface="account")
        d.list_comments(max_pages=1, want=lambda c: False)
        d.post_reply(cid, text)
        return d, srv, page

    def test_the_submit_is_the_pages_own_publish_request_and_only_one_is_made(self, make):
        d, srv, page = self.post(make, "ok")
        assert srv.publish_requests == [("c01", "synthetic reply text")]
        assert [e["mechanism"] for e in d.submit_trace] == ["dispatch"]          # the first mechanism answered
        assert d.last_submit["mechanism"] == "dispatch" and d.last_submit["ok"] is True
        assert d.last_submit["publish"]["status"] == 200 and d.last_submit["publish"]["status_code"] == "0"
        assert d.publish_seen()["ok_answers"] == 1 and d.publish_seen()["attempts"] == 1
        assert page.evaluate("window.__posted") == ["synthetic reply text"]
        assert srv.aborted == []                                            # nothing was refused or left hanging
        assert not any("publish" in c for c in srv.calls)                    # and the driver never makes it itself

    def test_a_real_mouse_click_the_page_swallows_is_followed_by_the_next_mechanism(self, make):
        """`senddispatch`: the handler fired from the DOM works, a real mouse click reaches nothing (the live Reply
        cell behaved this way on 2026-12-16). The ladder still submits, exactly once."""
        d, srv, page = self.post(make, "senddispatch")
        assert [e["mechanism"] for e in d.submit_trace] == ["dispatch"]
        assert srv.publish_requests == [("c01", "synthetic reply text")]

    def test_a_page_that_needs_a_real_click_gets_one(self, make):
        """`sendmouse`: the opposite build. The dispatched click is ignored, the real mouse click submits."""
        d, srv, page = self.post(make, "sendmouse")
        assert [e["mechanism"] for e in d.submit_trace] == ["dispatch", "click"]
        assert d.last_submit["mechanism"] == "click"
        assert srv.publish_requests == [("c01", "synthetic reply text")]         # once, not twice

    def test_when_no_click_submits_the_composer_enter_does(self, make):
        """`sendenter`: the page's own onKeyDown posts on ENTER (`case m.ENTER: e.preventDefault(); ... x?.()`)."""
        d, srv, page = self.post(make, "sendenter")
        assert [e["mechanism"] for e in d.submit_trace] == ["dispatch", "click", "enter"]
        assert d.last_submit["mechanism"] == "enter"
        assert srv.publish_requests == [("c01", "synthetic reply text")]

    def test_a_submit_that_sends_nothing_names_the_step_the_path_and_the_send_control(self, make):
        """`senddead`: the silent no-op of live12/live13. It must NEVER come back as a bare TimeoutError, and it
        must never be reported as sent."""
        d, srv, page = make("senddead", surface="account")
        d.list_comments(max_pages=1, want=lambda c: False)
        with pytest.raises(m.StepFailed) as exc:
            d.post_reply("c01", "synthetic reply text")
        msg = str(exc.value)
        assert "submit the reply" in msg and m.PUBLISH_PATH in msg
        for mech in m.SUBMIT_MECHANISMS:
            assert mech in msg
        assert "send control:" in msg and "disabled=False" in msg and "click reaches it=True" in msg
        assert srv.publish_requests == [] and page.evaluate("window.__posted") == []
        assert d.last_submit["ok"] is False and d.publish_seen()["attempts"] == 0

    def test_a_page_whose_own_state_never_took_the_text_is_caught_before_it_submits(self, make):
        """`sendstatestale`: the submit reads the page's OWN copy of the text (`getInputStatus(id).inputState`), so
        a box whose state stayed empty would post an empty comment. That is caught before anything is submitted."""
        d, srv, page = make("sendstatestale", surface="account")
        d.list_comments(max_pages=1, want=lambda c: False)
        with pytest.raises(m.StepFailed) as exc:
            d.post_reply("c01", "synthetic reply text")
        assert "the page's own state" in str(exc.value) and "nothing was sent" in str(exc.value)
        assert srv.publish_requests == [] and page.evaluate("window.__posted") == []

    # ---- CTO iter 6: the answer itself, and a response on that path that is NOT a submit ------------------
    def test_a_get_on_the_publish_path_is_not_a_submit_and_the_ladder_keeps_going(self, make):
        """`sendget`: the click hits the publish path with GET, so a response IS recorded for that path while
        nothing was submitted. On live14 exactly one such record made the ladder report "it went" and the run
        stopped. A publish is a POST: the ladder must ignore the GET, try every mechanism and fail closed."""
        d, srv, page = make("sendget", surface="account")
        d.list_comments(max_pages=1, want=lambda c: False)
        with pytest.raises(m.StepFailed) as exc:
            d.post_reply("c01", "synthetic reply text")
        assert [e["mechanism"] for e in d.submit_trace] == list(m.SUBMIT_MECHANISMS)
        assert set(srv.publish_methods) == {"GET"} and srv.publish_requests == []   # never a POST
        assert d.last_submit["ok"] is False and d.publish_seen()["answers"] == []
        assert "made NO POST" in str(exc.value) and m.PUBLISH_PATH in str(exc.value)
        assert page.evaluate("window.__posted") == []                    # the page never submitted anything

    def test_a_publish_tiktok_refuses_stops_the_ladder_and_says_so(self, make):
        """`sendrefuse`: the POST goes out and TikTok answers status_code 10005. The refusal is recorded, the
        other mechanisms are never tried (they would be refused the same way) and the failure quotes TikTok."""
        d, srv, page = make("sendrefuse", surface="account")
        d.list_comments(max_pages=1, want=lambda c: False)
        with pytest.raises(m.StepFailed) as exc:
            d.post_reply("c01", "synthetic reply text")
        msg = str(exc.value)
        assert "refused" in msg and "status_code=10005" in msg and "status_msg=rate limited" in msg
        assert [e["mechanism"] for e in d.submit_trace] == ["dispatch"]   # stopped at the refusal, never retried
        assert srv.publish_requests == [("c01", "synthetic reply text")]
        assert d.last_submit["ok"] is False and d.last_submit["refused"]["ok_status"] is False
        assert m.submit_evidence(d) == (f"submit=dispatch; publish_posts=1; publish POST {m.PUBLISH_PATH}/ "
                                        f"HTTP 200 status_code=10005 status_msg=rate limited; "
                                        f"tiktok REFUSED the publish")

    def test_the_id_the_publish_answer_returns_is_what_proves_the_reply(self, make):
        """iter 6 ask 2: when TikTok's answer returns the new comment's id, that id is the proof. `sendecho` is a
        build whose answer carries one and whose reply list then holds it — so the proof is read out of the
        page's own list, by id, instead of matching our text on screen."""
        d, srv, page = make("sendecho", surface="account")
        d.list_comments(max_pages=1, want=lambda c: False)
        d.post_reply("c05", "synthetic reply text")
        assert d.publish_comment_id() == ECHO_ID
        assert d.last_submit["publish"]["comment_id"] == ECHO_ID and d.last_submit["publish"]["ok_status"] is True
        assert d.reply_id_in_thread("c05", ECHO_ID) is True               # the page's own reply list has it
        assert d.reply_id_in_thread("c05", "7719929269111480000") is False
        assert srv.publish_requests == [("c05", "synthetic reply text")]

    def test_the_send_check_reports_the_send_control_and_clicks_nothing(self, make):
        d, srv, page = make("ok", surface="account")
        d.list_comments(max_pages=1, want=lambda c: False)
        target = next(c for c in d._known.values() if not c.is_ours)
        seen, real = [], d._click
        d._click = lambda loc, purpose, **kw: (seen.append(purpose), real(loc, purpose, **kw))[1]
        r = d.probe_reply(target, "account", type_text=True, send_check=True)
        assert r["opened"] and r["typed"] is True and r["send_control_present"] is True and r["box_emptied"] is True
        sc = r["send_check"]
        assert sc["composer"]["dom"] == m.PROBE_TEXT and sc["composer"]["route"] == "insert_text"
        assert sc["send"]["tag"] == "button" and sc["send"]["data_tt"] == "components_CommentInputEditor_TUXButton"
        assert sc["send"]["disabled"] is False and sc["send"]["aria_disabled"] == "false"
        assert sc["send"]["click_reaches_it"] is True                     # its own icon sits inside it, as live
        assert sc["submit_mechanisms"] == list(m.SUBMIT_MECHANISMS)
        assert sc["publish"] == {"attempts": 0, "attempt_paths": [], "answers": [], "ok_answers": 0,
                                 "path": m.PUBLISH_PATH}
        assert "send" not in seen and srv.publish_requests == []          # looked at, never clicked

    def test_a_send_check_without_live_says_so_instead_of_looking_like_a_clean_check(self, make):
        """The send control does not exist until the box holds text, so a check that typed nothing checked
        nothing. A silent empty report would be the same class of bug as the click that posted nothing."""
        d, srv, page = make("ok", surface="account")
        d.list_comments(max_pages=1, want=lambda c: False)
        target = next(c for c in d._known.values() if not c.is_ours)
        r = d.probe_reply(target, "account", type_text=False, send_check=True)
        assert "needs_live" in r["send_check"] and "--live" in r["send_check"]["needs_live"]
        assert r["typed"] is False and srv.publish_requests == []


# ═════════════════════════ CTO iteration 8: multi-clip walk via the Studio clip picker ═══════════════════
class TestMultiClipPicker:
    """When `/tiktokstudio/comment` has a clip picker, initial load only shows the newest clip's comments.
    `list_clips()` reads the picker, orders newest first, filters by `--max-age-days` and `--max-clips`,
    and `open_comments(clip_title, item_id)` switches clips so every clip is walked in turn."""

    NOW = datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc)

    @classmethod
    def fixture_two_clips(cls):
        t_new = int((cls.NOW - timedelta(days=1)).timestamp())
        t_mid = int((cls.NOW - timedelta(days=5)).timestamp())
        t_old = int((cls.NOW - timedelta(days=25)).timestamp())
        clips = [
            {"itemId": "8002", "desc": "synthetic clip newest", "createTime": t_new},
            {"itemId": "8001", "desc": "synthetic clip second", "createTime": t_mid},
            {"itemId": "8000", "desc": "synthetic clip too old", "createTime": t_old},
        ]
        comments = [
            v2("c_new_1", "fan_a", "คืนสเปรด", item="8002", desc="synthetic clip newest"),
            v2("c_new_2", "fan_b", "synthetic comment new 2", item="8002", desc="synthetic clip newest"),
            v2("c_mid_1", "fan_c", "คืนสเปรด", item="8001", desc="synthetic clip second"),
            v2("c_mid_2", "fan_d", "synthetic comment mid 2", item="8001", desc="synthetic clip second"),
            v2("c_old_1", "fan_e", "คืนสเปรด", item="8000", desc="synthetic clip too old"),
        ]
        return clips, comments

    def test_page_without_picker_returns_no_picker_clips(self, make):
        d, _srv, _page = make("ok")
        assert d.list_clips(now=self.NOW) == []

    def test_initial_load_reads_only_newest_clip_and_picker_walks_both_recent_clips(self, make):
        clips, comments = self.fixture_two_clips()
        d, srv, _page = make("picker", comments=comments, clips=clips)

        # Initial load shows ONLY the first clip's comments (mirroring the CTO's finding).
        first_only = d.list_comments(want=lambda c: False)
        assert names(first_only) == ["c_new_1", "c_new_2"]

        # list_clips() reads all 3 picker options, drops the 25-day-old clip, keeps newest-first order.
        found = d.list_clips(max_clips=10, max_age_days=14, now=self.NOW)
        assert [sc.item_id for sc in found] == ["8002", "8001"]
        assert [sc.title for sc in found] == ["synthetic clip newest", "synthetic clip second"]

        # Walking each clip via open_comments() reaches both clips' comments.
        seen: dict[str, list[str]] = {}
        for sc in found:
            d.open_comments(sc.title, sc.item_id)
            seen[sc.item_id] = names(d.list_comments(want=lambda c: False))
        assert seen == {"8002": ["c_new_1", "c_new_2"], "8001": ["c_mid_1", "c_mid_2"]}
        assert srv.aborted == []

    def test_max_clips_caps_how_many_clips_the_picker_returns(self, make):
        clips, comments = self.fixture_two_clips()
        d, _srv, _page = make("picker", comments=comments, clips=clips)
        found = d.list_clips(max_clips=1, max_age_days=14, now=self.NOW)
        assert [sc.item_id for sc in found] == ["8002"]

    def test_replying_on_the_second_clip_stays_on_that_clip_across_reload(self, make):
        """read_thread reloads the page before post_reply; open_comments must re-select clip 2 in the picker."""
        clips, comments = self.fixture_two_clips()
        d, srv, _page = make("picker", comments=comments, clips=clips, surface="account")
        d.open_comments("synthetic clip second", "8001")
        cs = d.list_comments(want=lambda c: False)
        assert names(cs) == ["c_mid_1", "c_mid_2"]
        th = d.read_thread("c_mid_1")
        assert th is not None and th.comment_id == "c_mid_1"
        d.post_reply("c_mid_1", "synthetic reply on clip two")
        assert srv.publish_requests == [("c_mid_1", "synthetic reply on clip two")]
