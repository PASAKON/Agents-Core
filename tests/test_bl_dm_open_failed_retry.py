"""Tests for run_defense StepFailed open_failed isolation, 2-in-a-row abort, 3-run escalation, and 10s goto retry.

100% synthetic handles, conversation IDs, and messages (zero real customer data).
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys
from unittest.mock import patch

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tools.bl_dm import browser as dm_browser  # noqa: E402
from tools.bl_dm import cli as dm_cli  # noqa: E402
from tools.bl_dm.ledger import DMLedger  # noqa: E402


class _StubBrowser:
    def __init__(self, responses: dict[str, object]) -> None:
        self._responses = responses
        self.calls: list[str] = []
        self.channel = dm_cli.DEFAULT_CHANNEL
        self.dry_run = False

    def read_conversation(self, conv_id: str, **_kw):
        self.calls.append(conv_id)
        item = self._responses[conv_id]
        if isinstance(item, Exception):
            raise item
        return item

    def read_inbox(self, *_a, **_kw):
        return [{"conv_id": cid, "folder": "inbox", "unread": True, "preview": "hi"} for cid in self._responses]

    def close(self) -> None:
        return None


def _ok_state(conv_id: str) -> dm_browser.ThreadState:
    return dm_browser.ThreadState(
        handle=f"user_{conv_id}",
        exists=True,
        messages=[],
        detail="ok",
    )


def test_single_open_failed_continues_and_two_in_a_row_stops_nonzero(tmp_path: Path) -> None:
    with DMLedger(tmp_path / "s1") as ledger:
        alerts: list[str] = []
        b1 = _StubBrowser({
            "c1": dm_browser.StepFailed("click did not open chat"),
            "c2": _ok_state("c2"),
            "c3": dm_browser.StepFailed("click did not open chat"),
        })
        out1 = dm_cli.run_defense(
            [],
            ledger=ledger,
            config={},
            browser=b1,
            private_vars={},
            live=True,
            conv_targets=["c1", "c2", "c3"],
            coo_notifier=lambda msg: (alerts.append(msg) or {"ok": True}),
        )
        # Success on c2 resets consecutive failure counter -> finishes all 3 rows, exit_nonzero not set.
        assert b1.calls == ["c1", "c2", "c3"]
        assert not out1.get("exit_nonzero")
        assert alerts == []
        by_cid = {h["conv_id"]: h for h in out1["handled"]}
        assert by_cid["c1"]["action"] == "none" and by_cid["c1"]["reason"] == "open_failed"
        assert by_cid["c3"]["action"] == "none" and by_cid["c3"]["reason"] == "open_failed"

        b2 = _StubBrowser({
            "x1": dm_browser.StepFailed("open failed 1"),
            "x2": dm_browser.StepFailed("open failed 2"),
            "x3": _ok_state("x3"),
        })
        out2 = dm_cli.run_defense(
            [],
            ledger=ledger,
            config={},
            browser=b2,
            private_vars={},
            live=True,
            conv_targets=["x1", "x2", "x3"],
        )
        # Two failures in a row stop cleanly BEFORE opening x3 and mark exit_nonzero=True.
        assert b2.calls == ["x1", "x2"]
        assert out2.get("exit_nonzero") is True
        assert out2.get("stopped_reason") == "consecutive_open_failures"


@pytest.mark.parametrize(
    "fatal_exc",
    [
        dm_browser.LiveGateBlocked("blocked"),
        dm_browser.SignedOut("login"),
        dm_browser.VerificationWall("captcha"),
        dm_browser.NeverClick("forbidden"),
    ],
)
def test_fatal_exceptions_from_read_conversation_are_never_swallowed(
    tmp_path: Path, fatal_exc: Exception
) -> None:
    with DMLedger(tmp_path / "fatal") as ledger:
        b = _StubBrowser({"c1": fatal_exc, "c2": _ok_state("c2")})
        with pytest.raises(type(fatal_exc)):
            dm_cli.run_defense(
                [],
                ledger=ledger,
                config={},
                browser=b,
                private_vars={},
                live=True,
                conv_targets=["c1", "c2"],
            )
        assert b.calls == ["c1"]


def test_step_failed_after_open_inside_handler_is_never_swallowed(tmp_path: Path) -> None:
    with DMLedger(tmp_path / "post_send") as ledger:
        b = _StubBrowser({"c1": _ok_state("c1"), "c2": _ok_state("c2")})
        with patch.object(
            dm_cli,
            "_handle_opened_defense_thread",
            side_effect=dm_browser.StepFailed("post-send confirm failed"),
        ):
            with pytest.raises(dm_browser.StepFailed, match="post-send"):
                dm_cli.run_defense(
                    [],
                    ledger=ledger,
                    config={},
                    browser=b,
                    private_vars={},
                    live=True,
                    conv_targets=["c1", "c2"],
                )
        assert b.calls == ["c1"]


def test_same_conv_failing_3_runs_raises_one_needs_human_and_gear2_counts_once_per_run(
    tmp_path: Path,
) -> None:
    with DMLedger(tmp_path / "streak") as ledger:
        conv = ledger.upsert_conversation("@synth_cust", external_id="cid_9", stage="replied")
        alerts: list[str] = []
        notify = lambda msg: (alerts.append(msg) or {"ok": True})

        # Run 1: fails in Gear 1 AND Gear 2 tick with the SAME per-run seen set -> streak == 1 (NOT 2).
        seen_run1: set[str] = set()
        b_err = _StubBrowser({"cid_9": dm_browser.StepFailed("timeout")})
        r1a = dm_cli.run_defense(
            [], ledger=ledger, config={}, browser=b_err, private_vars={}, live=True,
            conv_targets=["cid_9"], coo_notifier=notify, open_failed_counted_cids=seen_run1,
        )
        r1b = dm_cli.run_defense(
            [], ledger=ledger, config={}, browser=b_err, private_vars={}, live=True,
            conv_targets=["cid_9"], coo_notifier=notify, open_failed_counted_cids=seen_run1,
        )
        assert r1a["handled"][0]["open_failed_streak"] == 1
        assert r1b["handled"][0]["open_failed_streak"] == 1
        assert alerts == []

        # Run 2: streak == 2, still no needs_human.
        r2 = dm_cli.run_defense(
            [], ledger=ledger, config={}, browser=b_err, private_vars={}, live=True,
            conv_targets=["cid_9"], coo_notifier=notify, open_failed_counted_cids=set(),
        )
        assert r2["handled"][0]["action"] == "none" and r2["handled"][0]["open_failed_streak"] == 2
        assert alerts == []

        # Run 3: streak == 3 -> raises EXACTLY ONE needs_human.
        r3 = dm_cli.run_defense(
            [], ledger=ledger, config={}, browser=b_err, private_vars={}, live=True,
            conv_targets=["cid_9"], coo_notifier=notify, open_failed_counted_cids=set(),
        )
        assert r3["handled"][0]["action"] == "needs_human"
        assert r3["handled"][0]["reason"] == "open_failed_3_runs"
        assert len(alerts) == 1
        refreshed = ledger.get_conversation(user_handle=conv["user_handle"])
        assert refreshed is not None and refreshed["needs_human"] == 1

        # Run 4: streak == 4 -> NO duplicate needs_human alert.
        r4 = dm_cli.run_defense(
            [], ledger=ledger, config={}, browser=b_err, private_vars={}, live=True,
            conv_targets=["cid_9"], coo_notifier=notify, open_failed_counted_cids=set(),
        )
        assert r4["handled"][0]["action"] == "none"
        assert len(alerts) == 1

        # Successful open clears streak back to empty.
        b_ok = _StubBrowser({"cid_9": _ok_state("cid_9")})
        dm_cli.run_defense(
            [], ledger=ledger, config={}, browser=b_ok, private_vars={}, live=True,
            conv_targets=["cid_9"], coo_notifier=notify, open_failed_counted_cids=set(),
        )
        assert ledger.get_meta("open_failed_streak:cid_9") == ""


def test_gear2_stops_and_propagates_exit_nonzero_on_two_open_failures(tmp_path: Path) -> None:
    with DMLedger(tmp_path / "g2") as ledger:
        ledger.upsert_conversation("@synth_g2", external_id="g1", stage="replied")
        ledger.mark_standby("@synth_g2", external_id="g1", duration_s=1200)
        b_fail = _StubBrowser({
            "g1": dm_browser.StepFailed("fail 1"),
            "g2": dm_browser.StepFailed("fail 2"),
        })
        now = datetime.now(timezone.utc)
        out = dm_cli.run_two_gear_defense_loop(
            ledger=ledger,
            config={},
            browser_factory=lambda: b_fail,
            private_vars={},
            live=True,
            gear2_seconds=1200,
            gear2_interval_s=1.0,
            max_gear2_ticks=5,
            clock_fn=lambda: now + timedelta(seconds=1),
            sleep_fn=lambda _s: None,
        )
        assert out["gear2_ticks"] == 1
        assert out.get("exit_nonzero") is True
        assert out.get("stopped_reason") == "consecutive_open_failures"


def test_open_thread_polls_25s_for_message_button_and_keeps_follow_refusal() -> None:
    class _FakeBtn:
        def __init__(self, count_fn, label="Message", e2e="message-button") -> None:
            self._count_fn = count_fn
            self._label = label
            self._e2e = e2e
            self.first = self

        def count(self) -> int:
            return self._count_fn()

        def inner_text(self, timeout=None) -> str:
            return self._label

        def text_content(self, timeout=None) -> str:
            return self._label

        def get_attribute(self, name: str) -> str:
            if name == "data-e2e":
                return self._e2e
            if name == "aria-label":
                return self._label
            return ""

    def _make_browser(btn, *, hydrated: bool = False):
        b = dm_browser.BlDmBrowser.__new__(dm_browser.BlDmBrowser)
        b._open_thread_handle = ""
        b._pumped_urls = set()
        b._chat = {}
        b._ctx = None
        b.pace = 0.0
        b.clicked = 0
        b._goto = lambda _url: None
        b._wait = lambda *_a, **_kw: None
        b._click = lambda *_a, **_kw: setattr(b, "clicked", b.clicked + 1)
        b._profile_header_hydrated = lambda: hydrated
        b.page = type("_P", (), {"url": "https://www.tiktok.com/@x", "wait_for_timeout": lambda _s, _ms: None})()
        return b

    # 1. Button appears on the 3rd poll -> opens and clicks Message.
    polls = {"n": 0}

    def _appears_3rd():
        polls["n"] += 1
        return 1 if polls["n"] >= 3 else 0

    btn_ok = _FakeBtn(_appears_3rd, label="Message", e2e="message-button")
    b1 = _make_browser(btn_ok)
    with patch.object(dm_browser, "pick", return_value=btn_ok):
        b1._open_thread("synth_target")
    assert b1.clicked == 1 and polls["n"] >= 3

    # 2. Never appears after full 75s wait on a hydrated profile -> DmRefused('blocked').
    btn_none = _FakeBtn(lambda: 0)
    b2 = _make_browser(btn_none, hydrated=True)
    with patch.object(dm_browser, "pick", return_value=btn_none):
        with pytest.raises(dm_browser.DmRefused) as exc_none:
            b2._open_thread("synth_target")
    assert exc_none.value.kind == "blocked" and b2.clicked == 0

    # 3. Follow-labelled control is still refused (0-Follow Iron Rule).
    btn_follow = _FakeBtn(lambda: 1, label="Follow", e2e="follow-button")
    b3 = _make_browser(btn_follow)
    with patch.object(dm_browser, "pick", return_value=btn_follow):
        with pytest.raises(dm_browser.DmRefused) as exc_fol:
            b3._open_thread("synth_target")
    assert exc_fol.value.kind == "follow_forbidden" and b3.clicked == 0


def test_open_thread_waits_for_57s_button_complete_plus_10s_and_page_slow_cap() -> None:
    class _FakeBtn:
        def __init__(self, count_fn, label="Message", e2e="message-button") -> None:
            self._count_fn = count_fn
            self._label = label
            self._e2e = e2e
            self.first = self

        def count(self) -> int:
            return self._count_fn()

        def inner_text(self, timeout=None) -> str:
            return self._label

        def text_content(self, timeout=None) -> str:
            return self._label

        def get_attribute(self, name: str) -> str:
            return self._e2e if name == "data-e2e" else self._label

    class _Clock:
        def __init__(self) -> None:
            self.t = 0.0

        def now(self) -> float:
            return self.t

        def wait_ms(self, ms: int) -> None:
            self.t += ms / 1000.0

    def _make_browser(clk: _Clock, hydrated_fn, ready_fn):
        b = dm_browser.BlDmBrowser.__new__(dm_browser.BlDmBrowser)
        b._open_thread_handle = ""
        b._pumped_urls = set()
        b._chat = {}
        b._ctx = None
        b.pace = 1.0
        b.clicked = 0
        b._ensure_page = lambda: None
        b._goto = lambda _url: None
        b._wait = lambda *_a, **_kw: None
        b._click = lambda *_a, **_kw: setattr(b, "clicked", b.clicked + 1)
        b._profile_header_hydrated = lambda: hydrated_fn(clk.t)
        b.self_handle = "synth_viewer"
        b.page = type(
            "_P",
            (),
            {
                "url": "https://www.tiktok.com/@x",
                "wait_for_timeout": lambda _s, ms: clk.wait_ms(ms),
                "evaluate": lambda _s, _js: ready_fn(clk.t),
            },
        )()
        return b

    # 1. readyState=='complete' at 5s and user-title at 31s, button at 57s -> MUST NOT exit early at 15s or 41s!
    clk1 = _Clock()
    btn1 = _FakeBtn(lambda: 1 if clk1.t >= 57.0 else 0)
    b1 = _make_browser(clk1, lambda t: t >= 31.0, lambda t: "complete" if t >= 5.0 else "interactive")
    with patch.object(dm_browser, "pick", return_value=btn1):
        b1._open_thread("synth_target", monotonic_fn=clk1.now)
    assert b1.clicked == 1 and 57.0 <= clk1.t < 75.0

    # 2. Hydrated profile header with no button after FULL 75s -> DmRefused('blocked').
    clk2 = _Clock()
    btn2 = _FakeBtn(lambda: 0)
    b2 = _make_browser(clk2, lambda t: t >= 31.0, lambda t: "complete" if t >= 5.0 else "interactive")
    with patch.object(dm_browser, "pick", return_value=btn2):
        with pytest.raises(dm_browser.DmRefused) as exc2:
            b2._open_thread("synth_target", monotonic_fn=clk2.now)
    assert exc2.value.kind == "blocked" and abs(clk2.t - 75.0) <= 0.1

    # 3. Cap (75s) reached while readyState=='complete' but profile header NOT hydrated -> StepFailed('page_slow...').
    clk3 = _Clock()
    btn3 = _FakeBtn(lambda: 0)
    b3 = _make_browser(clk3, lambda _t: False, lambda _t: "complete")
    with patch.object(dm_browser, "pick", return_value=btn3):
        with pytest.raises(dm_browser.StepFailed, match="page_slow"):
            b3._open_thread("synth_target", monotonic_fn=clk3.now)
    assert abs(clk3.t - 75.0) <= 0.1

    # 4. Caller time_left cap (20s) respected even if hydrated -> StepFailed('page_slow...'), NOT DmRefused('blocked').
    clk4 = _Clock()
    btn4 = _FakeBtn(lambda: 0)
    b4 = _make_browser(clk4, lambda _t: True, lambda _t: "complete")
    with patch.object(dm_browser, "pick", return_value=btn4):
        with pytest.raises(dm_browser.StepFailed, match="page_slow"):
            b4._open_thread("synth_target", time_left=lambda: 20.0 - clk4.t, monotonic_fn=clk4.now)
    assert abs(clk4.t - 20.0) <= 0.1

    # 5. read_thread turns page_slow into exists=None (unknown), never exists=False (closed DM).
    clk5 = _Clock()
    btn5 = _FakeBtn(lambda: 0)
    b5 = _make_browser(clk5, lambda _t: False, lambda _t: "loading")
    with patch.object(dm_browser, "pick", return_value=btn5):
        with patch.object(b5, "_open_thread", side_effect=dm_browser.StepFailed("page_slow: still loading")):
            st = b5.read_thread("synth_target")
    assert st.exists is None and st.detail == "StepFailed:page_slow" and st.refused_kind is None


def test_dm_test_pipe_reports_dm_refused_kind_and_unreadable_exception_type(capsys) -> None:
    import json
    from tools import dm_test_pipe as pipe

    with pytest.raises(pipe.SignedInAccountRefused, match="signed_in_account_unreadable:RuntimeError"):
        pipe.verify_signed_in_viewer(
            object(),
            "synth_viewer",
            handle_reader=lambda _b: (_ for _ in ()).throw(RuntimeError("boom")),
        )

    with patch.object(
        pipe, "run_send", side_effect=dm_browser.DmRefused("blocked", "https://www.tiktok.com/@secret_handle")
    ):
        rc = pipe.main(["send", "--channel", "black_liquidity", "--text", "hi"])
    body = json.loads(capsys.readouterr().out)
    assert rc == pipe.EXIT_REFUSED
    assert body == {"error": "DmRefused", "kind": "blocked"}
    assert "secret_handle" not in json.dumps(body)


def test_profile_message_btn_ignores_nav_messages_and_waits_for_message_button() -> None:
    from tests.test_bl_dm import FixturePage

    nav_only_html = (
        "<html><body>"
        "<h1 data-e2e='user-title'>@synth_target</h1>"
        "<a href='/messages' data-e2e='nav-messages' aria-label='Messages'>Messages</a>"
        "<button data-e2e='nav-messages' class='SidebarMessageButton' aria-label='Messages'>Messages</button>"
        "<button data-e2e='nav-requests' aria-label='Requests'>Requests</button>"
        "</body></html>"
    )
    both_html = (
        nav_only_html.replace("</body></html>", "")
        + "<button data-e2e='message-button' aria-label='Message'>Message</button>"
        + "<div data-e2e='dm-new-input-editor'><div contenteditable='true'></div></div>"
        + "</body></html>"
    )

    class _Clock:
        def __init__(self) -> None:
            self.t = 0.0

    # 1. nav-messages renders first (0-56s), message-button appears at 57s -> waits & clicks ONLY message-button.
    clk1 = _Clock()
    page1 = FixturePage({"/@synth_target": nav_only_html}, url="https://www.tiktok.com/@synth_target")
    swapped = {"done": False}

    def _wait1(ms: int) -> None:
        clk1.t += ms / 1000.0
        if clk1.t >= 57.0 and not swapped["done"]:
            swapped["done"] = True
            page1.docs["/@synth_target"] = both_html
            page1.goto(page1.url)

    page1.wait_for_timeout = _wait1  # type: ignore[method-assign]
    page1.evaluate = lambda _js, *_a: "complete" if clk1.t >= 81.0 else "interactive"  # type: ignore[method-assign]
    b1 = dm_browser.BlDmBrowser.__new__(dm_browser.BlDmBrowser)
    b1.page = page1
    b1._open_thread_handle = ""
    b1._pumped_urls = set()
    b1._chat = {}
    b1._ctx = None
    b1.pace = 1.0
    b1._goto = page1.goto
    b1._wait = lambda *_a, **_kw: None
    b1._guard_page = lambda: None
    b1._open_thread("synth_target", monotonic_fn=lambda: clk1.t)
    assert swapped["done"] is True
    assert 57.0 <= clk1.t < 75.0
    assert page1.clicks == ["Message"]
    assert "Messages" not in page1.clicks

    # 2. Page with ONLY nav-messages (hydrated profile, full 75s) -> raises DmRefused('blocked'), NEVER clicks nav-messages.
    clk2 = _Clock()
    page2 = FixturePage({"/@synth_target": nav_only_html}, url="https://www.tiktok.com/@synth_target")
    page2.wait_for_timeout = lambda ms: clk2.__setattr__("t", clk2.t + ms / 1000.0)  # type: ignore[method-assign]
    page2.evaluate = lambda _js, *_a: "complete"  # type: ignore[method-assign]
    b2 = dm_browser.BlDmBrowser.__new__(dm_browser.BlDmBrowser)
    b2.page = page2
    b2._open_thread_handle = ""
    b2._pumped_urls = set()
    b2._chat = {}
    b2._ctx = None
    b2.pace = 1.0
    b2._goto = page2.goto
    b2._wait = lambda *_a, **_kw: None
    b2._guard_page = lambda: None
    with pytest.raises(dm_browser.DmRefused) as exc_nav:
        b2._open_thread("synth_target", monotonic_fn=lambda: clk2.t)
    assert exc_nav.value.kind == "blocked"
    assert abs(clk2.t - 75.0) <= 0.1
    assert page2.clicks == []

    # 3. SEL dm_request_group also excludes data-e2e='nav-*'.
    assert dm_browser.pick(page2, "dm_request_group").count() == 0


def test_open_thread_switches_tab_pumps_chat_ui_and_type_waits_for_composer() -> None:
    from tests.test_bl_dm import FixturePage

    profile_html = (
        "<html><body><h1 data-e2e='user-title'>@synth_target</h1>"
        "<button data-e2e='message-button' aria-label='Message'>Message</button></body></html>"
    )
    loading_msg_html = "<html><body><div>loading messages...</div></body></html>"
    ready_msg_html = (
        "<html><body><div data-e2e='dm-new-input-editor'><div contenteditable='true'></div></div>"
        "<button data-e2e='dm-new-send-btn' aria-label='Send'>Send</button></body></html>"
    )
    closed_msg_html = "<html><body><div data-e2e='chat-disabled'>Cannot send</div></body></html>"

    class _Clock:
        def __init__(self) -> None:
            self.t = 0.0

    # 1. Clicking Message opens a new /messages tab whose composer renders at 12s (no iframe).
    clk1 = _Clock()
    profile_page = FixturePage({"/@synth_target": profile_html}, url="https://www.tiktok.com/@synth_target")
    popup_page = FixturePage({"/messages": loading_msg_html}, url="https://www.tiktok.com/messages")
    popup_page.goto("https://www.tiktok.com/messages")

    def _popup_wait(ms: int) -> None:
        clk1.t += ms / 1000.0
        if clk1.t >= 12.0:
            popup_page.docs["/messages"] = ready_msg_html
            popup_page.goto("https://www.tiktok.com/messages")

    popup_page.wait_for_timeout = _popup_wait  # type: ignore[method-assign]
    ctx = type("_Ctx", (), {"pages": [profile_page]})()
    b1 = dm_browser.BlDmBrowser.__new__(dm_browser.BlDmBrowser)
    b1.page = profile_page
    b1._ctx = ctx
    b1._open_thread_handle = ""
    b1._pumped_urls = set()
    b1._chat = {}
    b1.pace = 1.0
    b1._goto = profile_page.goto
    b1._wait = lambda *_a, **_kw: None
    b1._guard_page = lambda: None
    b1._click = lambda *_a, **_kw: ctx.pages.append(popup_page)
    b1._open_thread("synth_target", monotonic_fn=lambda: clk1.t)
    assert b1.page is popup_page
    assert 12.0 <= clk1.t < 45.0

    # 2. Chat UI never renders within 45s (and no dm_closed_notice) -> StepFailed('page_slow'), clears handle.
    clk2 = _Clock()
    stuck_page = FixturePage({"/@synth_target": profile_html}, url="https://www.tiktok.com/@synth_target")
    stuck_page.wait_for_timeout = lambda ms: clk2.__setattr__("t", clk2.t + ms / 1000.0)  # type: ignore[method-assign]
    b2 = dm_browser.BlDmBrowser.__new__(dm_browser.BlDmBrowser)
    b2.page = stuck_page
    b2._ctx = None
    b2._open_thread_handle = ""
    b2._pumped_urls = set()
    b2._chat = {}
    b2.pace = 1.0
    b2._goto = stuck_page.goto
    b2._wait = lambda *_a, **_kw: None
    b2._guard_page = lambda: None
    b2._click = lambda *_a, **_kw: (stuck_page.docs.update({"/@synth_target": loading_msg_html}) or stuck_page.goto(stuck_page.url))
    with pytest.raises(dm_browser.StepFailed, match="page_slow_chat_ui: chat composer did not render"):
        b2._open_thread("synth_target", monotonic_fn=lambda: clk2.t)
    assert abs(clk2.t - 60.0) <= 0.1
    assert b2._open_thread_handle == ""

    # 3. _type_and_send_parts pumps up to 15s when composer=0 and closed=0 -> page_slow_chat_ui at 15s, blocked if closed.
    clk3 = _Clock()
    slow_comp = FixturePage({"/messages": loading_msg_html}, url="https://www.tiktok.com/messages")
    slow_comp.goto("https://www.tiktok.com/messages")
    slow_comp.wait_for_timeout = lambda ms: clk3.__setattr__("t", clk3.t + ms / 1000.0)  # type: ignore[method-assign]
    b3 = dm_browser.BlDmBrowser.__new__(dm_browser.BlDmBrowser)
    b3.page = slow_comp
    b3._chat = {}
    b3.pace = 1.0
    b3.channel = dm_cli.DEFAULT_CHANNEL
    with pytest.raises(dm_browser.StepFailed, match="page_slow_chat_ui: chat composer did not render"):
        b3._type_and_send_parts(slow_comp, ["สวัสดี"], monotonic_fn=lambda: clk3.t)
    assert abs(clk3.t - 15.0) <= 0.1

    clk4 = _Clock()
    closed_page = FixturePage({"/messages": loading_msg_html}, url="https://www.tiktok.com/messages")
    closed_page.goto("https://www.tiktok.com/messages")

    def _closed_wait(ms: int) -> None:
        clk4.t += ms / 1000.0
        if clk4.t >= 4.5:
            closed_page.docs["/messages"] = closed_msg_html
            closed_page.goto("https://www.tiktok.com/messages")

    closed_page.wait_for_timeout = _closed_wait  # type: ignore[method-assign]
    b4 = dm_browser.BlDmBrowser.__new__(dm_browser.BlDmBrowser)
    b4.page = closed_page
    b4._chat = {}
    b4.pace = 1.0
    b4.channel = dm_cli.DEFAULT_CHANNEL
    with pytest.raises(dm_browser.DmRefused) as exc_closed:
        b4._type_and_send_parts(closed_page, ["สวัสดี"], monotonic_fn=lambda: clk4.t)
    assert exc_closed.value.kind == "blocked"


def test_send_dm_does_not_swallow_read_thread_refused_kind() -> None:
    for kind in ("follow_forbidden", "blocked"):
        b = dm_browser.BlDmBrowser.__new__(dm_browser.BlDmBrowser)
        b.dry_run = False
        b.state_dir = Path("/nonexistent")
        b.env = {"BL_DM_LIVE": "1"}
        b.channel = dm_cli.DEFAULT_CHANNEL
        b._ensure_page = lambda: None
        typed = {"called": False}
        b._type_and_send_parts = lambda *_a, **_kw: typed.__setitem__("called", True) or 0
        b._open_thread = lambda _h, _k=kind: (_ for _ in ()).throw(dm_browser.DmRefused(_k, f"refused:{_k}"))
        with patch.object(dm_browser, "check_live_gate", return_value=(True, "")):
            st = b.read_thread("synth_target")
            assert st.exists is False and st.refused_kind == kind
            with pytest.raises(dm_browser.DmRefused) as exc:
                b.send_dm("synth_target", "สวัสดี")
        assert exc.value.kind == kind
        assert typed["called"] is False

