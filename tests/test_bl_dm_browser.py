"""Unit tests for port-9273 profile hydration scoping, overlay dismissal, and resilient dm_open.

100% synthetic HTML/mocks (zero live browser calls, zero real handles).
"""
from __future__ import annotations

from pathlib import Path
import sys
from unittest.mock import patch

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tools.bl_dm import browser as dm_browser  # noqa: E402


def test_profile_hydrated_ignores_notifications_drawer_and_dismisses_it() -> None:
    # Matches live port-9273 snapshot shape: inbox-notifications drawer open with follow-back=1,
    # user-page empty shell, user-title=0 -> MUST NOT count as hydrated!
    assert "[data-e2e='inbox-notifications']" in dm_browser._OVERLAY_SEL
    assert "[data-e2e='follow-back']" not in dm_browser.SEL["profile_hydrated"]
    assert "[data-e2e='user-page'] [data-e2e='follow-button']" in dm_browser.SEL["profile_hydrated"]
    assert "[data-e2e='user-page'] [data-e2e='unfollow']" in dm_browser.SEL["profile_hydrated"]

    class _FakePage:
        def __init__(self, hydrated_outside: bool) -> None:
            self._hydrated_outside = hydrated_outside
            self.eval_calls: list[tuple[str, str]] = []

        def evaluate(self, js: str, arg: str):
            self.eval_calls.append((js, arg))
            if arg == "[data-e2e='user-title']":
                return self._hydrated_outside
            # Any follow-back or drawer-scoped node returns False.
            return False

        def locator(self, _sel: str):
            raise AssertionError("evaluate() boolean should short-circuit locator fallback")

    b_drawer = dm_browser.BlDmBrowser.__new__(dm_browser.BlDmBrowser)
    b_drawer.page = _FakePage(hydrated_outside=False)
    assert b_drawer._profile_header_hydrated() is False
    assert all("inbox-notifications" in js and "inbox-list" in js for js, _ in b_drawer.page.eval_calls)

    b_real = dm_browser.BlDmBrowser.__new__(dm_browser.BlDmBrowser)
    b_real.page = _FakePage(hydrated_outside=True)
    assert b_real._profile_header_hydrated() is True


def test_switch_to_new_messages_page_bounds_timeouts_and_brings_to_front() -> None:
    calls: list[str] = []

    class _Tab:
        def __init__(self, url: str) -> None:
            self.url = url

    old_tab = _Tab("https://www.tiktok.com/@synth_target")
    new_tab = _Tab("https://www.tiktok.com/messages?lang=en")
    b = dm_browser.BlDmBrowser.__new__(dm_browser.BlDmBrowser)
    b.page = old_tab
    b._chat = {"stale": True}
    b._ctx = type("_Ctx", (), {"pages": [old_tab, new_tab]})()
    b._bound_page_timeouts = lambda p: calls.append(f"bound:{p is new_tab}")
    b._bring_to_front_safe = lambda p: calls.append(f"front:{p is new_tab}")

    assert b._switch_to_new_messages_page({old_tab}) is True
    assert b.page is new_tab
    assert b._chat == {}
    assert calls == ["bound:True", "front:True"]


def test_open_thread_dismisses_overlays_timeouts_fallback_js_click_and_same_origin_href() -> None:
    class _FakeBtn:
        def __init__(self, *, href: str = "/messages?u=123", js_effect=None) -> None:
            self.first = self
            self._href = href
            self._js_effect = js_effect
            self.js_clicks = 0

        def count(self) -> int:
            return 1

        def inner_text(self, timeout=None) -> str:
            return "Message"

        def get_attribute(self, name: str) -> str:
            if name == "data-e2e":
                return "message-button"
            if name == "aria-label":
                return "Message"
            if name == "href":
                return self._href
            return ""

        def evaluate(self, js: str):
            if "closest('a" in js and "getAttribute" in js:
                return self._href
            if ".click()" in js:
                self.js_clicks += 1
                if self._js_effect is not None:
                    self._js_effect()
                return None
            return None

    class _Clock:
        def __init__(self) -> None:
            self.t = 0.0

    # 1. Native click times out (timeout=5000) -> dismisses overlays, falls back to JS click,
    #    mounts chat UI in popup tab.
    clk1 = _Clock()
    events1: list[str] = []
    ready_tab = type(
        "_Tab",
        (),
        {
            "url": "https://www.tiktok.com/messages",
            "wait_for_timeout": lambda _s, ms: clk1.__setattr__("t", clk1.t + ms / 1000.0),
        },
    )()
    orig_page1 = type(
        "_P",
        (),
        {
            "url": "https://www.tiktok.com/@synth_target",
            "wait_for_timeout": lambda _s, ms: clk1.__setattr__("t", clk1.t + ms / 1000.0),
        },
    )()
    ctx1 = type("_Ctx", (), {"pages": [orig_page1]})()
    btn1 = _FakeBtn(js_effect=lambda: ctx1.pages.append(ready_tab))
    b1 = dm_browser.BlDmBrowser.__new__(dm_browser.BlDmBrowser)
    b1.page = orig_page1
    b1._ctx = ctx1
    b1._open_thread_handle = ""
    b1._pumped_urls = set()
    b1._chat = {}
    b1.pace = 1.0
    b1._goto = lambda u: events1.append(f"goto:{u}")
    b1._wait = lambda *_a, **_kw: None
    b1._dismiss_overlays = lambda: events1.append("dismiss") or True
    b1._bound_page_timeouts = lambda _p: events1.append("bound")
    b1._bring_to_front_safe = lambda _p: events1.append("front")
    b1._resolve_chat_root = lambda: b1.page
    b1._chat_ui_mounted = lambda r: r is ready_tab

    def _timeout_click(_loc, purpose: str, *, timeout=None):
        events1.append(f"click:{purpose}:{timeout}")
        raise dm_browser.StepFailed("timeout")

    b1._click = _timeout_click
    with patch.object(dm_browser, "pick", return_value=btn1):
        b1._open_thread("synth_target", monotonic_fn=lambda: clk1.t)
    assert "dismiss" in events1
    assert "click:dm_open:5000" in events1
    assert btn1.js_clicks == 1
    assert b1.page is ready_tab
    assert "bound" in events1 and "front" in events1

    # 2. Still on /@handle after click + JS click -> navigates to same-origin /messages href ONLY.
    clk2 = _Clock()
    nav_urls: list[str] = []
    orig_page2 = type(
        "_P",
        (),
        {
            "url": "https://www.tiktok.com/@synth_target",
            "wait_for_timeout": lambda _s, ms: clk2.__setattr__("t", clk2.t + ms / 1000.0),
        },
    )()
    btn2 = _FakeBtn(href="/messages?scene=profile")
    b2 = dm_browser.BlDmBrowser.__new__(dm_browser.BlDmBrowser)
    b2.page = orig_page2
    b2._ctx = None
    b2._open_thread_handle = ""
    b2._pumped_urls = set()
    b2._chat = {}
    b2.pace = 1.0
    b2._goto = lambda u: (nav_urls.append(u), setattr(orig_page2, "url", u))
    b2._wait = lambda *_a, **_kw: None
    b2._dismiss_overlays = lambda: False
    b2._resolve_chat_root = lambda: b2.page
    b2._chat_ui_mounted = lambda _r: "/messages" in orig_page2.url
    b2._click = lambda *_a, **_kw: None
    with patch.object(dm_browser, "pick", return_value=btn2):
        b2._open_thread("synth_target", monotonic_fn=lambda: clk2.t)
    assert "https://www.tiktok.com/messages?scene=profile" in nav_urls

    # 3. External/non-/messages href is NEVER followed.
    assert dm_browser.BlDmBrowser._normalize_same_origin_messages_url("https://evil.example/messages") == ""
    assert dm_browser.BlDmBrowser._normalize_same_origin_messages_url("/@other") == ""

    # 4. read_thread preserves specific page_slow_msg_btn and page_slow_chat_ui tags.
    b3 = dm_browser.BlDmBrowser.__new__(dm_browser.BlDmBrowser)
    b3._ensure_page = lambda: None
    with patch.object(b3, "_open_thread", side_effect=dm_browser.StepFailed("page_slow_msg_btn: cap")):
        st1 = b3.read_thread("synth_target")
    assert st1.exists is None and st1.detail == "StepFailed:page_slow_msg_btn"
    with patch.object(b3, "_open_thread", side_effect=dm_browser.StepFailed("page_slow_chat_ui: cap")):
        st2 = b3.read_thread("synth_target")
    assert st2.exists is None and st2.detail == "StepFailed:page_slow_chat_ui"


def test_open_thread_waits_past_message_list_for_composer_and_handles_bare_messages() -> None:
    assert dm_browser.COMPOSER_WAIT_S == 35.0
    assert (
        dm_browser.BlDmBrowser._normalize_same_origin_messages_url("/messages?lang=en&u=123456")
        == "https://www.tiktok.com/messages?lang=en&u=123456"
    )
    assert (
        dm_browser.BlDmBrowser._normalize_same_origin_messages_url("https://www.tiktok.com/messages?lang=en&u=99")
        == "https://www.tiktok.com/messages?lang=en&u=99"
    )

    class _Loc:
        def __init__(self, n: int, text: str = "") -> None:
            self._n = n
            self._text = text
            self.first = self

        def count(self) -> int:
            return self._n

        def inner_text(self, timeout=None) -> str:
            return self._text

    # 1. Message list mounted at 0s, composer delayed until 9.0s -> keeps pumping past 4.5s until composer mounts!
    class _Clk:
        t = 0.0

    clk = _Clk()

    def _pick_delayed(_root, key: str):
        if key == "dm_message_list":
            return _Loc(1)
        if key == "dm_composer":
            return _Loc(1 if clk.t >= 9.0 else 0)
        return _Loc(0)

    class _MsgBtn:
        first = None

        def __init__(self) -> None:
            self.first = self

        def count(self) -> int:
            return 1

        def inner_text(self, timeout=None) -> str:
            return "Message"

        def get_attribute(self, name: str) -> str:
            if name == "data-e2e":
                return "message-button"
            if name == "href":
                return "/messages?lang=en&u=424242"
            return ""

        def evaluate(self, js: str):
            if "closest('a" in js and "getAttribute" in js:
                return "/messages?lang=en&u=424242"
            return None

    page1 = type(
        "_P",
        (),
        {
            "url": "https://www.tiktok.com/messages?lang=en&u=424242",
            "wait_for_timeout": lambda _s, ms: clk.__setattr__("t", clk.t + ms / 1000.0),
        },
    )()
    b1 = dm_browser.BlDmBrowser.__new__(dm_browser.BlDmBrowser)
    b1.page = page1
    b1._ctx = None
    b1._open_thread_handle = ""
    b1._pumped_urls = set()
    b1._chat = {}
    b1.pace = 1.0
    b1._goto = lambda _u: None
    b1._wait = lambda *_a, **_kw: None
    b1._dismiss_overlays = lambda: False
    b1._resolve_chat_root = lambda: page1
    b1._click = lambda *_a, **_kw: None

    def _pick1(root, key: str):
        if key == "profile_message_btn":
            return _MsgBtn()
        return _pick_delayed(root, key)

    with patch.object(dm_browser, "pick", side_effect=_pick1):
        b1._open_thread("synth_target", monotonic_fn=lambda: clk.t)
    assert clk.t >= 9.0

    # 2. Bare /messages (no ?u=, dm_conv_list visible, dm_composer absent) navigates to fallback_href with ?u=.
    clk2 = _Clk()
    navs: list[str] = []
    page2 = type(
        "_P",
        (),
        {
            "url": "https://www.tiktok.com/messages",
            "wait_for_timeout": lambda _s, ms: clk2.__setattr__("t", clk2.t + ms / 1000.0),
        },
    )()
    b2 = dm_browser.BlDmBrowser.__new__(dm_browser.BlDmBrowser)
    b2.page = page2
    b2._ctx = None
    b2._open_thread_handle = ""
    b2._pumped_urls = set()
    b2._chat = {}
    b2.pace = 1.0
    b2._goto = lambda u: (navs.append(u), setattr(page2, "url", u))
    b2._wait = lambda *_a, **_kw: None
    b2._dismiss_overlays = lambda: False
    b2._resolve_chat_root = lambda: page2
    b2._click = lambda *_a, **_kw: None

    def _pick2(_root, key: str):
        if key == "profile_message_btn":
            return _MsgBtn()
        if key == "dm_conv_list":
            return _Loc(1)
        if key == "dm_composer":
            return _Loc(1 if "u=424242" in page2.url else 0)
        return _Loc(0)

    with patch.object(dm_browser, "pick", side_effect=_pick2):
        b2._open_thread("synth_target", monotonic_fn=lambda: clk2.t)
    assert "https://www.tiktok.com/messages?lang=en&u=424242" in navs


def test_privacy_block_detection_and_zero_parts_classification() -> None:
    for phrase in (
        "Follow each other to send messages",
        "Only mutual followers can message",
        "Cannot send due to this account's privacy settings",
        "Receiver’s privacy settings",
        "Who can send you direct messages",
        "อนุญาตเฉพาะเพื่อน",
        "ต้องติดตามกันและกันก่อน",
        "ส่งข้อความไม่ได้",
    ):
        assert dm_browser._PRIVACY_BLOCK_RE.search(phrase), phrase

    class _Loc:
        def __init__(self, n: int, text: str = "") -> None:
            self._n = n
            self._text = text
            self.first = self

        def count(self) -> int:
            return self._n

        def inner_text(self, timeout=None) -> str:
            return self._text

    # 1. Hashed-class locked dm-new-chat-bottom with no composer -> dm_privacy_blocked in read_thread and _type_and_send_parts.
    def _make_locked_pick(bottom_text: str, *, has_composer: bool):
        def _p(_root, key: str):
            if key == "dm_chat_bottom":
                return _Loc(1, bottom_text)
            if key == "dm_composer":
                return _Loc(1 if has_composer else 0)
            return _Loc(0)
        return _p

    root = type("_R", (), {"inner_text": lambda _s: "Follow each other to chat"})()
    b = dm_browser.BlDmBrowser.__new__(dm_browser.BlDmBrowser)
    b.page = type("_P", (), {"wait_for_timeout": lambda _s, _ms: None})()
    b._chat = {}
    b.pace = 1.0
    b.channel = type("_Ch", (), {"slug": "mypasakon"})()
    b._ensure_page = lambda: None
    b._open_thread = lambda _h: None
    b._chat_scope = lambda **_kw: (root, True)
    b._resolve_chat_root = lambda: root
    b._last_blocked_bubbles = []

    with patch.object(dm_browser, "pick", side_effect=_make_locked_pick("You can message once connected", has_composer=False)):
        st = b.read_thread("synth_target")
        assert st.exists is False and st.refused_kind == "dm_privacy_blocked"
        assert st.detail == "privacy_settings_block_dm"
        with pytest.raises(dm_browser.DmRefused) as exc_p:
            b._type_and_send_parts(root, ["สวัสดี"], max_composer_wait_s=0.0)
        assert exc_p.value.kind == "dm_privacy_blocked"

    # 2. When dm_composer IS mounted, text mentioning privacy settings never false-positives.
    with patch.object(dm_browser, "pick", side_effect=_make_locked_pick("privacy settings", has_composer=True)):
        assert b._detect_privacy_or_closed_dm(root, allow_locked_bottom=True) is None

    # 3. _ensure_parts_transmitted classifies send failure and privacy block instead of generic StepFailed.
    b.detect_send_failure = lambda _r=None: "red_bang_send_failed_icon"
    with pytest.raises(dm_browser.DmRefused) as exc_sf:
        b._ensure_parts_transmitted(0, 1, root=root)
    assert exc_sf.value.kind == "send_blocked_by_tiktok"
    assert exc_sf.value.detail == "send_failure_detected"

    b.detect_send_failure = lambda _r=None: None
    with patch.object(dm_browser, "pick", side_effect=_make_locked_pick("Follow each other", has_composer=False)):
        with pytest.raises(dm_browser.DmRefused) as exc_pb:
            b._ensure_parts_transmitted(0, 1, root=root)
        assert exc_pb.value.kind == "dm_privacy_blocked"
