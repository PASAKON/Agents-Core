"""The sweep's own time budget, page errors and stale "sending" rows. Fake clock, fake pages, made-up data."""
from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from tools import bl_comment_reply as m
from tools.desktop_ops.ledger import STATUS_RETRY_OK, STATUS_SENDING, STATUS_SENT, STATUS_UNSURE, Ledger

FIX = Path(__file__).resolve().parent / "fixtures" / "bl_comment_reply"
ACC = m.ACCOUNT
# CI has no playwright: the code knows its errors by the class's module name only.
PageTimeout = type("TimeoutError", (Exception,), {"__module__": "playwright._impl._errors"})
TEXT = "ยินดีครับ ทัก inbox มาได้เลยนะครับ"


@pytest.fixture(autouse=True)
def no_alerts(monkeypatch):
    monkeypatch.setattr(m, "notify_coo_tiktok_warning", lambda **_kw: True)


class Studio:
    """A page with five clips and no comment to act on. `cost` is what one clip read takes."""

    def __init__(self, clock, *, cost=0.0, broken=(), broken_start=False):
        self.clock, self.cost, self.broken, self.broken_start = clock, cost, set(broken), broken_start
        self.visited: list[str] = []
        self.cur = ""
        self.rows: dict[str, list] = {}

    def close(self):
        pass

    def open_comments(self, clip_title="", item_id=""):
        if self.broken_start:
            raise PageTimeout("Page.goto: Timeout 30000ms exceeded.")
        self.cur = item_id

    def list_clips(self, **_kw):
        now = datetime.now(timezone.utc)
        return [m.StudioClip(f"90{i}", f"synthetic clip {i}", now - timedelta(days=i + 1)) for i in range(5)]

    def list_comments(self, want=None, *, max_pages=12, stop_at=""):
        self.visited.append(self.cur)
        self.clock[0] += self.cost
        if self.cur in self.broken:
            raise PageTimeout("Page.inner_text: Timeout 30000ms exceeded.")
        return list(self.rows.get(self.cur, []))

    def limit_notice(self):
        return None


def live_args(tmp_path, monkeypatch, studio):
    state = tmp_path / "state"
    state.mkdir(exist_ok=True)
    (state / "LIVE_APPROVED").write_text("Q-20261217-0800-abcd", encoding="utf-8")
    monkeypatch.setenv("BL_COMMENT_REPLY_LIVE", "1")
    monkeypatch.setattr(m, "StudioDriver", lambda *_a, **_k: studio)
    monkeypatch.setattr(m.yield_guard, "idle_seconds", lambda: 1e9)
    monkeypatch.setattr(m.yield_guard, "running_process_names", lambda: set())
    return ["--live", "--no-home-lock", "--no-model", "--no-quiet-hours", "--max-clips", "5",
            "--keywords", str(FIX / "keywords.md"), "--inbox-replies", str(FIX / "inbox-replies.md"),
            "--state-dir", str(state)]


def test_a_slow_sweep_stops_itself_and_later_runs_reach_every_clip(tmp_path, monkeypatch, capsys):
    clock = [1000.0]
    monkeypatch.setattr(m, "_monotonic", lambda: clock[0], raising=False)
    visited = []
    for _ in range(3):
        studio = Studio(clock, cost=60.0)
        rc = m.main(live_args(tmp_path, monkeypatch, studio) + ["--time-budget-sec", "170"])
        assert rc == m.EXIT_OK and "stopped: time_budget" in capsys.readouterr().out
        assert len(studio.visited) == 2                         # it did not run on to the gateway's limit
        visited += studio.visited
    assert visited == ["900", "901", "902", "903", "904", "900"]


def test_one_clip_whose_page_times_out_does_not_kill_the_sweep(tmp_path, monkeypatch, capsys):
    studio = Studio([0.0], broken={"901"})
    studio.rows = {"900": [m.Comment("c1", "black_liquidity", TEXT, is_ours=True, item_id="900")]}   # nothing to answer
    rc = m.main(live_args(tmp_path, monkeypatch, studio))
    assert rc == m.EXIT_OK and studio.visited == ["900", "901", "902", "903", "904"]
    assert "next run retries it" in capsys.readouterr().out


@pytest.mark.parametrize("cut", [False, True])
def test_a_clip_with_unread_pages_gets_no_watermark(tmp_path, monkeypatch, capsys, cut):
    """A watermark says "all read": with one, --delta would skip the pages the time budget left unread."""
    studio = Studio([0.0])
    now = datetime.now(timezone.utc)
    studio.list_clips = lambda **_kw: [m.StudioClip("900", "synthetic clip", now, comment_count=40)]
    studio.rows = {"900": [m.Comment("c1", "black_liquidity", TEXT, is_ours=True, item_id="900",
                                     item_comment_count=40)]}
    studio.pages_cut = cut
    assert m.main(live_args(tmp_path, monkeypatch, studio) + ["--delta"]) == m.EXIT_OK
    assert ("900" in Ledger(tmp_path / "state" / "ledger.sqlite3").all_clip_watermarks(ACC)) is not cut


@pytest.mark.parametrize("stop, cut", [(None, False), (lambda: True, True)])
def test_paging_stopped_by_the_budget_is_reported(monkeypatch, stop, cut):
    driver = m.StudioDriver.__new__(m.StudioDriver)
    driver.our_handles, driver.stop_reading, driver.expand_rank, driver.deferred_ids = {"x"}, stop, None, set()
    monkeypatch.setattr(m, "check_selectors_fresh", lambda *_a: None)
    driver._poll = lambda _ms: [{"comments": [], "hasMore": True}]
    driver._wait_dom_rows = lambda _ms: []
    driver._scroll_for_more = lambda: []
    driver.list_comments()
    assert driver.pages_cut is cut


def test_a_page_that_never_loads_is_a_one_line_error_not_a_traceback(tmp_path, monkeypatch, capsys):
    rc = m.main(live_args(tmp_path, monkeypatch, Studio([0.0], broken_start=True)))
    assert rc == m.EXIT_ERROR and "PAGE ERROR" in capsys.readouterr().err


def test_a_page_that_stays_empty_is_not_called_stale_selectors(tmp_path, monkeypatch, capsys):
    studio = Studio([0.0])
    studio.wait_until_loaded = lambda _ms, _stop=None: False
    studio._guard_page = lambda: None
    rc = m.main(live_args(tmp_path, monkeypatch, studio))
    err = capsys.readouterr().err
    assert rc == m.EXIT_ERROR and "PAGE NOT READY" in err and "STALE" not in err and studio.visited == []


def test_a_blank_page_is_loaded_once_more_then_read(tmp_path, monkeypatch, capsys):
    studio = Studio([0.0])
    studio.rows = {"900": [m.Comment("c1", "black_liquidity", TEXT, is_ours=True, item_id="900")]}
    answers, opened = [False, True], []
    studio.wait_until_loaded = lambda _ms, _stop=None: answers.pop(0)
    studio._guard_page = lambda: None
    real_open = studio.open_comments
    studio.open_comments = lambda *a, **k: (opened.append(a), real_open(*a, **k))[1]
    rc = m.main(live_args(tmp_path, monkeypatch, studio))
    assert "NOT READY" not in capsys.readouterr().err and rc != m.EXIT_ERROR
    assert answers == [] and len(opened) >= 2 and studio.visited


def test_a_second_page_load_moves_the_reading_mark_but_never_the_action_reserve():
    now = [0.0]
    b = m.RunBudget(170, clock=lambda: now[0])
    now[0] = 80.0
    assert b.read_over()
    b.load_s = 40.0
    assert not b.read_over()
    now[0] = 170 - b.action_reserve_s
    b.load_s = 500.0
    assert b.read_over()


@pytest.mark.parametrize("ready_after, expected", [(0, True), (3, True), (10_000, False)])
def test_the_first_load_is_waited_for(monkeypatch, ready_after, expected):
    waits: list[int] = []

    class Page:
        def wait_for_timeout(self, ms):
            waits.append(ms)

    class Found:
        def count(self):
            return int(len(waits) >= ready_after)

    monkeypatch.setattr(m, "pick", lambda _page, key: Found())
    driver = m.StudioDriver.__new__(m.StudioDriver)
    driver.page, driver.pace = Page(), 1.0
    assert driver.wait_until_loaded(5000) is expected
    assert len(waits) == (ready_after if expected else 5)


def test_the_hard_stop_exits_zero_when_a_call_never_returns(monkeypatch, capsys):
    codes: list[int] = []
    monkeypatch.setattr(m, "_hard_exit", codes.append)
    monkeypatch.setattr(m, "TIME_BUDGET_HARD_GRACE_S", 0)
    m._start_hard_stop(m.RunBudget(0.01), "home:synthetic", use_home_lock=False)
    for _ in range(100):
        if codes:
            break
        time.sleep(0.05)
    assert codes == [m.EXIT_OK] and "stopped: time_budget" in capsys.readouterr().out


class Thread:
    """read_thread for one comment: `posted` says whether our reply is under it."""

    def __init__(self, *, posted=False, loaded=True, unreadable=False):
        self.posted, self.loaded, self.unreadable = posted, loaded, unreadable
        self.opened: list[str] = []

    def open_comments(self, clip_title="", item_id=""):
        self.opened.append(item_id)

    def read_thread(self, cid, parent_id=""):
        if self.unreadable:
            return None
        c = m.Comment(cid, "user_a", "คืนสเปรด")
        if self.posted:
            c.replies.append(m.Comment("ours", "black_liquidity", TEXT, parent_id=cid, is_ours=True))
        c.replies_loaded, c.reply_count = self.loaded, len(c.replies) if self.loaded else 3
        return c


def stale(tmp_path, *, attempts=1):
    at = datetime(2026, 12, 15, 5, 0, tzinfo=timezone.utc)
    led = Ledger(tmp_path / "l.db", clock=lambda: at)
    led.begin(ACC, "c1", "reply", text=TEXT, author="user_a", context="901")
    for _ in range(attempts - 1):
        led.mark(ACC, "c1", "reply", STATUS_RETRY_OK)
        led.begin(ACC, "c1", "reply", text=TEXT, author="user_a", context="901")
    return led, at


@pytest.mark.parametrize("page,age_min,attempts,status", [
    (Thread(posted=True), 1, 1, STATUS_SENT),            # it went out: never again
    (Thread(), 1, 1, STATUS_SENDING),                    # absent but young: look again later
    (Thread(), 60, 1, STATUS_RETRY_OK),                  # provably absent: may be tried once more
    (Thread(), 60, 2, STATUS_UNSURE),                    # died twice: a person looks
    (Thread(loaded=False), 60, 1, STATUS_UNSURE),        # replies not all loaded: cannot tell
    (Thread(unreadable=True), 60, 1, STATUS_UNSURE),
])
def test_a_stale_sending_row_is_settled_from_the_page(tmp_path, page, age_min, attempts, status):
    page.opened.clear()
    led, at = stale(tmp_path, attempts=attempts)
    m.recover_stale_sending(page, led, ACC, now=at + timedelta(minutes=age_min))
    row = led.get(ACC, "c1", "reply")
    assert row["status"] == status and page.opened[0] == "901"
    if status == STATUS_UNSURE:                          # no transient marker may bring it back by itself
        assert row["reason"] == m.NEEDS_PERSON_REASON
        assert not any(mark in row["reason"] for mark in m._TRANSIENT_UNSURE_MARKERS)
