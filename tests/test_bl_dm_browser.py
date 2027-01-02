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


def test_trusted_focus_react_insert_fallback_and_send_ancestor_click() -> None:
    # 1. _focus_composer tries trusted click first, then bounding-box mouse.click, then JS focus+Selection.
    calls: list[str] = []

    class _Field:
        def __init__(self, *, fail_click: bool = False, rect: dict | None = None) -> None:
            self.fail_click = fail_click
            self._rect = rect
            self.evals: list[str] = []

        def click(self, timeout=None) -> None:
            calls.append(f"click:{timeout}")
            if self.fail_click:
                raise TimeoutError("blocked")

        def bounding_box(self):
            return self._rect

        def inner_text(self) -> str:
            return ""

        def evaluate(self, js: str, arg=None):
            if "el.textContent" in js:
                calls.append("label_eval")
                return ["", "", "", ""]
            self.evals.append(js)
            calls.append("js_eval")

    b = dm_browser.BlDmBrowser.__new__(dm_browser.BlDmBrowser)
    b.pace = 1.0
    mouse_clicks: list[tuple[float, float]] = []
    b.page = type(
        "_P",
        (),
        {
            "mouse": type("_M", (), {"click": lambda _s, x, y: mouse_clicks.append((x, y))})(),
            "keyboard": type(
                "_K",
                (),
                {
                    "insert_text": lambda _s, t: calls.append(f"insert:{t}"),
                    "type": lambda _s, t, delay=0: calls.append(f"type:{t}:{delay}"),
                    "press": lambda _s, k: calls.append(f"press:{k}"),
                },
            )(),
            "wait_for_timeout": lambda _s, _ms: None,
        },
    )()

    f_ok = _Field()
    b._focus_composer(f_ok)
    assert f"click:{dm_browser.ROW_CLICK_TIMEOUT_MS}" in calls
    assert "js_eval" not in calls
    assert f_ok.evals == []

    calls.clear()
    f_bbox = _Field(fail_click=True, rect={"x": 10.0, "y": 20.0, "width": 100.0, "height": 40.0})
    b._focus_composer(f_bbox)
    assert mouse_clicks == [(60.0, 40.0)]
    assert "js_eval" not in calls
    assert f_bbox.evals == []

    calls.clear()
    f_js = _Field(fail_click=True, rect=None)
    b._focus_composer(f_js)
    assert any("createRange" in js and "getSelection" in js for js in f_js.evals)

    # 2. _insert_bubble_verified runs Draft.js paste-first (no execCommand), then keyboard.type(delay=35),
    #    then keyboard.insert_text when dm-new-input-editor is mounted and dm-new-send-btn stays 0.
    calls.clear()
    send_ready = {"enabled": False}

    class _FakeSendLoc:
        def __init__(self) -> None:
            self.last = self

        def count(self) -> int:
            return 1 if send_ready["enabled"] else 0

        def evaluate(self, _js: str):
            return send_ready["enabled"]

    class _Scope:
        def locator(self, sel: str):
            if sel == "[data-e2e='dm-new-input-editor']":
                return type("_L", (), {"count": lambda _s: 1})()
            if sel == "[data-e2e='dm-new-send-btn']":
                return _FakeSendLoc()
            return type("_L", (), {"count": lambda _s: 0})()

    f_react = _Field()
    b._insert_bubble_verified(_Scope(), _Scope(), f_react, "สเปรด01")
    assert any("ClipboardEvent('paste'" in js for js in f_react.evals)
    assert not any("execCommand" in js for js in f_react.evals)
    assert "type:สเปรด01:35" in calls
    assert "insert:สเปรด01" in calls
    assert calls.index("type:สเปรด01:35") < calls.index("insert:สเปรด01")

    # When dm-new-send-btn IS active after Rung 1 paste, neither keyboard.type nor insert_text runs.
    calls.clear()
    send_ready["enabled"] = True
    f_fast = _Field()
    b._insert_bubble_verified(_Scope(), _Scope(), f_fast, "สเปรด01")
    assert len(f_fast.evals) == 1 and "ClipboardEvent('paste'" in f_fast.evals[0]
    assert not any("execCommand" in js for js in f_fast.evals)
    assert calls == ["js_eval"]

    # 3. _click_send JS fallback dispatches pointer/mouse sequence on closest button/[role='button'].
    send_evals: list[str] = []

    class _SvgSend:
        def click(self, timeout=None) -> None:
            raise TimeoutError("svg hit-test timeout")

        def evaluate(self, js: str):
            if "el.textContent" in js:
                return ["", "", "", ""]
            if js.strip() == "el => (el.tagName || '').toLowerCase()":
                return "button"
            send_evals.append(js)
            if "getBoundingClientRect" in js:
                return {"x": 200.0, "y": 500.0, "width": 30.0, "height": 20.0}
            return None

    b._click_send(_SvgSend())
    assert len(send_evals) == 1
    assert "closest('button, [role=\"button\"]')" in send_evals[0]
    for ev in ("pointerdown", "mousedown", "pointerup", "mouseup", "click"):
        assert ev in send_evals[0]
    assert dm_browser.BlDmBrowser._send_target_bounding_box(_SvgSend()) == {
        "x": 200.0,
        "y": 500.0,
        "width": 30.0,
        "height": 20.0,
    }


def test_type_and_send_parts_baseline_placeholder_and_out_bubble_confirmation() -> None:
    events: list[str] = []
    state = {"text": "Type a message...", "out_count": 0}

    class _Comp:
        def __init__(self) -> None:
            self.last = self

        def count(self) -> int:
            return 1

        def click(self, timeout=None) -> None:
            events.append("focus_click")

        def inner_text(self) -> str:
            return state["text"]

        def evaluate(self, js: str, arg=None):
            if "execCommand('delete'" in js:
                events.append("clear")
            return None

    class _SendBtn:
        def __init__(self) -> None:
            self.last = self

        def count(self) -> int:
            return 1

        def click(self, timeout=None) -> None:
            events.append("send_click")
            # Simulate placeholder returning after send -> counts as transmitted.
            state["text"] = "Type a message..."

    class _Page:
        keyboard = type(
            "_K",
            (),
            {
                "insert_text": lambda _s, t: state.__setitem__("text", t),
                "press": lambda _s, _k: None,
            },
        )()

        def bring_to_front(self) -> None:
            events.append("bring_to_front")

        def wait_for_timeout(self, _ms: int) -> None:
            return None

    b = dm_browser.BlDmBrowser.__new__(dm_browser.BlDmBrowser)
    b.page = _Page()
    b._chat = {}
    b.pace = 1.0
    b.channel = type("_Ch", (), {"slug": "black_liquidity"})()
    b.self_handle = "synth_viewer"
    b._wait = lambda *_a, **_kw: None
    b._last_blocked_bubbles = []
    b._count_out_bubbles = lambda _s, _r: state["out_count"]

    comp = _Comp()
    sbtn = _SendBtn()

    def _p(_root, key: str):
        if key == "dm_composer":
            return comp
        if key == "dm_send":
            return sbtn
        return type("_Empty", (), {"count": lambda _s: 0})()

    with patch.object(dm_browser, "pick", side_effect=_p):
        sent = b._type_and_send_parts(b.page, ["สเปรด01"])
    assert sent == 1
    assert "bring_to_front" in events
    assert "focus_click" in events

    # Case 2: raw composer text lingers, but outgoing bubble count increased -> counts as sent!
    state["text"] = "placeholder"
    state["out_count"] = 1

    class _SendBtnRaw(_SendBtn):
        def click(self, timeout=None) -> None:
            events.append("send_click_raw")
            state["out_count"] = 2

    sbtn2 = _SendBtnRaw()

    def _p2(_root, key: str):
        if key == "dm_composer":
            return comp
        if key == "dm_send":
            return sbtn2
        return type("_Empty", (), {"count": lambda _s: 0})()

    b._retry_send_if_stuck = lambda *_a, **_kw: None
    with patch.object(dm_browser, "pick", side_effect=_p2):
        sent2 = b._type_and_send_parts(b.page, ["สเปรด01"])
    assert sent2 == 1
    assert "send_click_raw" in events


def test_clear_composer_never_uses_exec_command_and_uses_keyboard() -> None:
    eval_calls: list[str] = []
    pressed: list[str] = []
    pumps: list[int] = []
    state = {"text": "stuck text"}

    class _Field:
        def click(self, timeout=None) -> None:
            return None

        def inner_text(self, timeout=None) -> str:
            return state["text"]

        def get_attribute(self, _name: str, timeout=None):
            return None

        def evaluate(self, js: str, arg=None):
            eval_calls.append(js)
            return None

    def _press(key: str) -> None:
        pressed.append(key)
        # Simulate Control+A + Backspace leaving text once, then Meta+A + Backspace clearing it.
        if pressed == ["Meta+A", "Backspace"] or pressed == ["Control+A", "Backspace", "Meta+A", "Backspace"]:
            state["text"] = ""

    b = dm_browser.BlDmBrowser.__new__(dm_browser.BlDmBrowser)
    b.pace = 1.0
    b.page = type(
        "_P",
        (),
        {
            "keyboard": type("_K", (), {"press": lambda _s, k: _press(k)})(),
            "wait_for_timeout": lambda _s, ms: pumps.append(ms),
        },
    )()

    b._clear_composer(_Field())
    assert not any("execCommand" in js for js in eval_calls)
    assert all("el.textContent" in js for js in eval_calls)
    assert pressed == ["Control+A", "Backspace", "Meta+A", "Backspace"]
    assert 150 in pumps  # _focus_composer 150ms pump
    assert pumps.count(100) == 2

    # When Control+A + Backspace clears on the first try, Meta+A is skipped.
    pressed.clear()
    eval_calls.clear()
    state["text"] = "first try"

    def _press_first(key: str) -> None:
        pressed.append(key)
        if pressed == ["Control+A", "Backspace"]:
            state["text"] = ""

    b.page.keyboard = type("_K2", (), {"press": lambda _s, k: _press_first(k)})()
    b._clear_composer(_Field())
    assert not any("execCommand" in js for js in eval_calls)
    assert all("el.textContent" in js for js in eval_calls)
    assert pressed == ["Control+A", "Backspace"]


def test_control_labels_and_composer_text_pass_fast_timeout_with_stub_fallback() -> None:
    seen_timeouts: list[tuple[str, int | None]] = []

    class _ModernLoc:
        def inner_text(self, timeout=None) -> str:
            seen_timeouts.append(("inner_text", timeout))
            return "Draft text"

        def get_attribute(self, name: str, timeout=None):
            seen_timeouts.append((name, timeout))
            return "Send" if name == "aria-label" else "Tip"

        def input_value(self, timeout=None) -> str:
            seen_timeouts.append(("input_value", timeout))
            return ""

    class _LegacyStub:
        def inner_text(self) -> str:
            return "Legacy text"

        def get_attribute(self, name: str):
            return "Legacy aria" if name == "aria-label" else None

        def input_value(self) -> str:
            return ""

    labels = dm_browser.control_labels(_ModernLoc())
    assert labels == ["Draft text", "Send", "Tip"]
    assert seen_timeouts == [("inner_text", 2500), ("aria-label", 2500), ("title", 2500)]

    b = dm_browser.BlDmBrowser.__new__(dm_browser.BlDmBrowser)
    seen_timeouts.clear()
    assert b._composer_text(_ModernLoc()) == "Draft text"
    assert seen_timeouts == [("inner_text", 1200)]

    # 0-kwarg synthetic stubs still work via TypeError fallback.
    assert dm_browser.control_labels(_LegacyStub()) == ["Legacy text", "Legacy aria"]
    assert b._composer_text(_LegacyStub()) == "Legacy text"


def test_insert_bubble_skips_poll_when_paste_evaluate_raises() -> None:
    calls: list[str] = []

    class _SendBtn:
        def count(self) -> int:
            return 1

        @property
        def last(self):
            return self

        def evaluate(self, _js: str):
            calls.append("poll_send_btn")
            return True

    class _Editor:
        def count(self) -> int:
            return 1

    class _Page:
        def __init__(self) -> None:
            self.keyboard = type(
                "_K", (), {"insert_text": lambda _s, text: calls.append(f"insert:{text}")}
            )()

        def locator(self, sel: str):
            if "dm-new-input-editor" in sel:
                return _Editor()
            if "dm-new-send-btn" in sel:
                return _SendBtn()
            return type("_E", (), {"count": lambda _s: 0})()

        def wait_for_timeout(self, _ms: int) -> None:
            calls.append("wait")

    class _Field:
        def click(self, timeout=None) -> None:
            return None

        def inner_text(self, timeout=None) -> str:
            return ""

        def get_attribute(self, _name: str, timeout=None):
            return None

        def evaluate(self, _js: str):
            # 1-arg stub raises TypeError when _insert_bubble_verified passes (js, bubble).
            return None

    b = dm_browser.BlDmBrowser.__new__(dm_browser.BlDmBrowser)
    b.page = _Page()
    b.pace = 1.0
    b._insert_bubble_verified(b.page, b.page, _Field(), "สเปรด01")
    assert "insert:สเปรด01" in calls
    assert calls.index("insert:สเปรด01") < calls.index("poll_send_btn")


def test_control_labels_recovers_via_evaluate_and_text_content_preserving_all_labels() -> None:
    eval_calls: list[tuple[str, int | None]] = []
    inner_calls: list[int] = []

    class _EvalLoc:
        def evaluate(self, js: str, timeout=None):
            eval_calls.append((js, timeout))
            return ["Message", "Message", "Delete", ""]

        def inner_text(self, timeout=None) -> str:
            inner_calls.append(1)
            raise AssertionError("inner_text should not be called when evaluate returns labels")

        def get_attribute(self, _name: str, timeout=None):
            return None

    assert dm_browser.control_labels(_EvalLoc()) == ["Message", "Delete"]
    assert len(eval_calls) == 1 and eval_calls[0][1] == 2500
    assert "textContent" in eval_calls[0][0]
    assert inner_calls == []

    # Fallback when evaluate is absent and inner_text times out on layout reflow.
    seen: list[tuple[str, int | None]] = []

    class _SlowInnerLoc:
        def inner_text(self, timeout=None) -> str:
            seen.append(("inner_text", timeout))
            raise TimeoutError("reflow timeout")

        def text_content(self, timeout=None) -> str:
            seen.append(("text_content", timeout))
            return "  Message  "

        def get_attribute(self, name: str, timeout=None):
            seen.append((name, timeout))
            return "Delete" if name == "aria-label" else "Open DM"

    assert dm_browser.control_labels(_SlowInnerLoc()) == ["Message", "Delete", "Open DM"]
    assert seen == [
        ("inner_text", 2500),
        ("text_content", 2500),
        ("aria-label", 2500),
        ("title", 2500),
    ]


def test_open_thread_label_hydration_retry_and_vetoes() -> None:
    def _make_browser(pumps: list[int], clicks: list[str], *, url: str = "https://www.tiktok.com/@synth_user"):
        b = dm_browser.BlDmBrowser.__new__(dm_browser.BlDmBrowser)
        b.pace = 1.0
        b._ctx = None
        b._open_thread_handle = ""
        b._pumped_urls = set()
        b._chat = {}
        b.page = type(
            "_P",
            (),
            {
                "url": url,
                "wait_for_timeout": lambda _s, ms: pumps.append(ms),
            },
        )()
        b._goto = lambda _u: None
        b._wait = lambda *_a, **_kw: None
        b._dismiss_overlays = lambda: False
        b._resolve_chat_root = lambda: b.page
        b._chat_ui_mounted = lambda _r: True
        b._click = lambda _loc, name, **_kw: clicks.append(name)
        return b

    class _Btn:
        def __init__(self, e2e: str = "message-button") -> None:
            self._e2e = e2e
            self.first = self

        def count(self) -> int:
            return 1

        def get_attribute(self, name: str, timeout=None):
            if name == "data-e2e":
                return self._e2e
            return None

    # 1. Empty on first read -> ["Message"] after 1 hydration pump -> succeeds and clicks dm_open.
    pumps1: list[int] = []
    clicks1: list[str] = []
    b1 = _make_browser(pumps1, clicks1)
    seq1 = iter([[], ["Message"]])
    with (
        patch.object(dm_browser, "pick", return_value=_Btn()),
        patch.object(dm_browser, "control_labels", side_effect=lambda _loc: next(seq1)),
    ):
        b1._open_thread("synth_user")
    assert clicks1 == ["dm_open"]
    assert pumps1 == [400]

    # 2. Stays empty across all 4 hydration pumps -> StepFailed("page_slow_msg_btn: ..."), NOT DmRefused.
    pumps2: list[int] = []
    clicks2: list[str] = []
    b2 = _make_browser(pumps2, clicks2)
    with (
        patch.object(dm_browser, "pick", return_value=_Btn()),
        patch.object(dm_browser, "control_labels", return_value=[]),
        pytest.raises(dm_browser.StepFailed, match="page_slow_msg_btn"),
    ):
        b2._open_thread("synth_user")
    assert pumps2 == [400, 400, 400, 400]
    assert clicks2 == []

    # 3. Non-Message label ["Share"] -> DmRefused("blocked", "not the Message control").
    b3 = _make_browser([], [])
    with (
        patch.object(dm_browser, "pick", return_value=_Btn()),
        patch.object(dm_browser, "control_labels", return_value=["Share"]),
        pytest.raises(dm_browser.DmRefused) as exc_share,
    ):
        b3._open_thread("synth_user")
    assert exc_share.value.kind == "blocked" and "not the Message control" in str(exc_share.value)

    # 4. Follow label or follow data-e2e -> DmRefused("follow_forbidden").
    b4 = _make_browser([], [])
    with (
        patch.object(dm_browser, "pick", return_value=_Btn()),
        patch.object(dm_browser, "control_labels", return_value=["Follow"]),
        pytest.raises(dm_browser.DmRefused) as exc_fol,
    ):
        b4._open_thread("synth_user")
    assert exc_fol.value.kind == "follow_forbidden"

    b5 = _make_browser([], [])
    with (
        patch.object(dm_browser, "pick", return_value=_Btn(e2e="follow-button")),
        patch.object(dm_browser, "control_labels", return_value=["Message"]),
        pytest.raises(dm_browser.DmRefused) as exc_fol2,
    ):
        b5._open_thread("synth_user")
    assert exc_fol2.value.kind == "follow_forbidden"

    # 5. Destructive label on Message control -> NeverClick immediately.
    b6 = _make_browser([], [])
    with (
        patch.object(dm_browser, "pick", return_value=_Btn()),
        patch.object(dm_browser, "control_labels", return_value=["Message", "Delete"]),
        pytest.raises(dm_browser.NeverClick),
    ):
        b6._open_thread("synth_user")


def test_rung1_paste_stuck_retries_with_trusted_keyboard_type_on_dm_new_editor() -> None:
    """Fix 1: When Rung-1 ClipboardEvent paste mounts dm-new-send-btn but submit leaves text stuck
    in DraftJS, _type_and_send_parts clears, inserts via trusted keyboard.type(delay=35), and submits."""
    state = {"text": "", "mode": "", "send_clicks": 0, "typed": [], "pressed": [], "pumps": []}

    class _Comp:
        def __init__(self) -> None:
            self.last = self

        def count(self) -> int:
            return 1

        def click(self, timeout=None) -> None:
            return None

        def inner_text(self, timeout=None) -> str:
            return state["text"]

        def get_attribute(self, _name: str, timeout=None):
            return None

        def evaluate(self, js: str, arg=None):
            if "ClipboardEvent('paste'" in js:
                state["text"] = str(arg or "")
                state["mode"] = "paste"
                return None
            if "el.textContent" in js:
                return ["", "", "", ""]
            return None

    class _SendBtn:
        def __init__(self) -> None:
            self.last = self

        def count(self) -> int:
            return 1 if state["text"] else 0

        def click(self, timeout=None) -> None:
            state["send_clicks"] += 1
            # Cold DraftJS thread ignores submit for synthetic paste, accepts trusted keyboard.type!
            if state["mode"] == "typed":
                state["text"] = ""

        def inner_text(self, timeout=None) -> str:
            return "Send"

        def get_attribute(self, _name: str, timeout=None):
            return None

        def evaluate(self, _js: str):
            return bool(state["text"])

    class _Keyboard:
        def press(self, key: str) -> None:
            state["pressed"].append(key)
            if key == "Backspace":
                state["text"] = ""
            elif key == "Enter" and state["mode"] == "typed":
                state["text"] = ""

        def type(self, text: str, delay: int = 0) -> None:
            state["typed"].append((text, delay))
            state["text"] = text
            state["mode"] = "typed"

        def insert_text(self, text: str) -> None:
            state["text"] = text

    class _Editor:
        def count(self) -> int:
            return 1

    class _Page:
        keyboard = _Keyboard()

        def bring_to_front(self) -> None:
            return None

        def locator(self, sel: str):
            if "dm-new-input-editor" in sel:
                return _Editor()
            if "dm-new-send-btn" in sel:
                return sbtn
            return type("_E", (), {"count": lambda _s: 0})()

        def wait_for_timeout(self, ms: int) -> None:
            state["pumps"].append(ms)

    b = dm_browser.BlDmBrowser.__new__(dm_browser.BlDmBrowser)
    b.page = _Page()
    b._chat = {}
    b.pace = 1.0
    b.channel = type("_Ch", (), {"slug": "black_liquidity"})()
    b.self_handle = "synth_viewer"
    b._last_blocked_bubbles = []
    b.network = dm_browser.NetworkCensus()
    b._count_out_bubbles = lambda _s, _r: None
    b.detect_send_failure = lambda _r=None: None
    b._detect_privacy_or_closed_dm = lambda _r, allow_locked_bottom=False: None

    comp = _Comp()
    sbtn = _SendBtn()

    def _p(_root, key: str):
        if key == "dm_composer":
            return comp
        if key == "dm_send":
            return sbtn
        return type("_E", (), {"count": lambda _s: 0, "all_inner_texts": lambda _s: []})()

    with patch.object(dm_browser, "pick", side_effect=_p):
        sent = b._type_and_send_parts(b.page, ["สเปรด01"])
    assert sent == 1
    assert state["typed"] == [("สเปรด01", 35)]
    assert state["send_clicks"] >= 2
    assert state["text"] == ""


def test_send_target_resolver_walks_to_pointer_or_react_onclick_ancestor() -> None:
    """Fix 2: Both _send_target_bounding_box and _click_send walk up 2 div/span ancestors within
    message-input-area / dm-new-chat-bottom for cursor:pointer or React onClick when send_btn is svg."""
    captured: list[str] = []

    class _SvgSend:
        def click(self, timeout=None) -> None:
            raise TimeoutError("inert svg")

        def evaluate(self, js: str):
            if "el.textContent" in js:
                return ["", "", "", ""]
            if js.strip() == "el => (el.tagName || '').toLowerCase()":
                return "button"
            captured.append(js)
            if "getBoundingClientRect" in js:
                return {"x": 100.0, "y": 200.0, "width": 24.0, "height": 24.0}
            return None

    b = dm_browser.BlDmBrowser.__new__(dm_browser.BlDmBrowser)
    b.page = type("_P", (), {})()
    rect = b._send_target_bounding_box(_SvgSend())
    assert rect == {"x": 100.0, "y": 200.0, "width": 24.0, "height": 24.0}
    b._click_send(_SvgSend())
    assert len(captured) == 2
    for js in captured:
        assert "closest('button, [role=\"button\"]')" in js
        assert "dm-new-chat-bottom" in js
        assert "message-input-area" in js
        assert "cursor === 'pointer'" in js
        assert "__reactProps$" in js
        assert "__reactEventHandlers$" in js
        assert "depth < 4" in js
        assert "onClick" in js


def test_post_send_polls_4x450_and_maps_api_error_or_transient_toast_to_dm_refused() -> None:
    """Fix 3: /im/ send API non-zero status_code/check_code, HTTP >=400, and transient toast alerts
    latch closed DmRefused stages during 4x450ms post-send polling with zero raw payload leakage."""

    class _Resp:
        def __init__(self, url: str, status: int, payload: dict | None = None) -> None:
            self.url = url
            self.status = status
            self._payload = payload
            self.request = type("_Req", (), {"method": "POST"})()

        def header_value(self, name: str):
            return "application/json" if name.lower() == "content-type" and self._payload is not None else None

        def json(self):
            return self._payload

    # 1. NetworkCensus maps privacy status_code -> dm_privacy_blocked, never stores raw text.
    net = dm_browser.NetworkCensus()
    net.note(
        _Resp(
            "https://www.tiktok.com/tiktok/v1/im/message/send?aid=1988",
            200,
            {"status_code": 7, "status_msg": "Unable to send due to receiver privacy settings SECRET_TOKEN_123"},
        )
    )
    assert net.last_send_api_error == "dm_privacy_blocked"
    assert "SECRET_TOKEN_123" not in repr(net.to_dict())

    # 2. HTTP 429 and non-zero check_code map to send_failure_detected with zero raw text leaked.
    net2 = dm_browser.NetworkCensus()
    net2.note(_Resp("https://www.tiktok.com/im/v1/message/send", 429, None))
    assert net2.last_send_api_error == "send_failure_detected"
    net3 = dm_browser.NetworkCensus()
    net3.note(
        _Resp(
            "https://www.tiktok.com/im/message/send",
            200,
            {"status_code": 0, "check_code": 4001, "check_msg": "too fast @secret_handle"},
        )
    )
    assert net3.last_send_api_error == "send_failure_detected"
    assert "secret_handle" not in repr(net3.to_dict())

    # 3. _type_and_send_parts polls 450ms slices, breaks early on transient privacy toast that later vanishes,
    #    and _ensure_parts_transmitted raises closed DmRefused("dm_privacy_blocked", "dm_privacy_blocked").
    pumps: list[int] = []
    state = {"text": ""}

    class _Comp:
        def __init__(self) -> None:
            self.last = self

        def count(self) -> int:
            return 1

        def click(self, timeout=None) -> None:
            return None

        def inner_text(self, timeout=None) -> str:
            return state["text"]

        def get_attribute(self, _name: str, timeout=None):
            return None

    class _SendBtn:
        def __init__(self) -> None:
            self.last = self

        def count(self) -> int:
            return 1

        def click(self, timeout=None) -> None:
            return None

        def inner_text(self, timeout=None) -> str:
            return "Send"

        def get_attribute(self, _name: str, timeout=None):
            return None

    class _NoticeLoc:
        def count(self) -> int:
            return 1 if sum(1 for ms in pumps if ms == 450) == 1 else 0

        def all_inner_texts(self) -> list[str]:
            # Present only on post-send 450ms slice 1, vanishes by slice 2!
            if sum(1 for ms in pumps if ms == 450) == 1:
                return ["Unable to send message due to privacy settings @private_user"]
            return []

    class _Page:
        keyboard = type(
            "_K",
            (),
            {
                "insert_text": lambda _s, t: state.__setitem__("text", t),
                "press": lambda _s, k: state.__setitem__("text", "") if k == "Backspace" else None,
            },
        )()

        def bring_to_front(self) -> None:
            return None

        def wait_for_timeout(self, ms: int) -> None:
            pumps.append(ms)

    b = dm_browser.BlDmBrowser.__new__(dm_browser.BlDmBrowser)
    b.page = _Page()
    b._chat = {}
    b.pace = 1.0
    b.channel = type("_Ch", (), {"slug": "black_liquidity"})()
    b.self_handle = "synth_viewer"
    b._last_blocked_bubbles = []
    b.network = dm_browser.NetworkCensus()
    b._count_out_bubbles = lambda _s, _r: None
    b.detect_send_failure = lambda _r=None: None
    b._detect_privacy_or_closed_dm = lambda _r, allow_locked_bottom=False: None

    def _p(_root, key: str):
        if key == "dm_composer":
            return _Comp()
        if key == "dm_send":
            return _SendBtn()
        if key == "notice":
            return _NoticeLoc()
        return type("_E", (), {"count": lambda _s: 0, "all_inner_texts": lambda _s: []})()

    with patch.object(dm_browser, "pick", side_effect=_p):
        sent = b._type_and_send_parts(b.page, ["สเปรด01"])
        assert sent == 0
        assert 450 in pumps
        with pytest.raises(dm_browser.DmRefused) as exc_info:
            b._ensure_parts_transmitted(sent, 1, root=b.page)
    assert exc_info.value.kind == "dm_privacy_blocked"
    assert exc_info.value.detail == "dm_privacy_blocked"
    assert "private_user" not in str(exc_info.value)

    # 4. API error captured in NetworkCensus during slice 1 raises closed send_failure_detected immediately.
    pumps.clear()
    state["text"] = ""
    b._clear_send_latches()

    def _api_on_wait(ms: int) -> None:
        pumps.append(ms)
        if ms == 450:
            b.network.note(_Resp("https://www.tiktok.com/im/message/send", 500, None))

    b.page.wait_for_timeout = _api_on_wait
    with patch.object(dm_browser, "pick", side_effect=_p):
        sent2 = b._type_and_send_parts(b.page, ["สเปรด01"])
        assert sent2 == 0
        with pytest.raises(dm_browser.DmRefused) as exc_api:
            b._ensure_parts_transmitted(sent2, 1, root=b.page)
    assert exc_api.value.kind == "send_blocked_by_tiktok"
    assert exc_api.value.detail == "send_failure_detected"


def test_ensure_page_and_popup_switch_attach_network_and_catch_nested_send_api_error(tmp_path: Path) -> None:
    """PR #1502+ / :9273 regression: _ensure_page & _switch_to_new_messages_page attach network.note,
    and NetworkCensus catches nested data/extra TikTok IM send error envelopes."""

    class _FakeResp:
        def __init__(self, url: str, status: int, body: Any) -> None:
            self.url = url
            self.status = status
            self.headers = {"content-type": "application/json"}
            self.request = type("_Req", (), {"method": "POST"})()
            self._body = body

        def header_value(self, name: str) -> str:
            return self.headers.get(name.lower(), "")

        def json(self) -> Any:
            return self._body

    class _StubPage:
        def __init__(self, url: str) -> None:
            self.url = url
            self.listeners: list[tuple[str, Any]] = []

        def on(self, event: str, fn: Any) -> None:
            self.listeners.append((event, fn))

        def remove_listener(self, event: str, fn: Any) -> None:
            self.listeners = [pair for pair in self.listeners if pair != (event, fn)]

        def bring_to_front(self) -> None:
            return None

        def set_default_timeout(self, _ms: int) -> None:
            return None

        def set_default_navigation_timeout(self, _ms: int) -> None:
            return None

        def emit_response(self, resp: _FakeResp) -> None:
            for ev, fn in list(self.listeners):
                if ev == "response":
                    fn(resp)

    first_page = _StubPage("https://www.tiktok.com/messages")
    popup_page = _StubPage("https://www.tiktok.com/messages?u=999")
    fake_ctx = type("_Ctx", (), {"pages": [first_page], "new_page": lambda _s: first_page})()
    fake_browser = type("_Br", (), {"contexts": [fake_ctx], "new_context": lambda _s: fake_ctx})()
    fake_pw = type("_Pw", (), {"stop": lambda _s: None})()
    fake_pw_cm = type("_SyncPw", (), {"start": lambda _s: fake_pw})()

    b = dm_browser.BlDmBrowser(
        channel=type("_Ch", (), {"slug": "black_liquidity", "handle": "synth_viewer", "self_handle": "synth_viewer", "state_dir": tmp_path, "lock_purpose_prefix": "dm_test"})(),
        cdp_url="http://127.0.0.1:9273",
        home_lock_key="home:contabo:9273",
        lock_purpose="dm_test",
        state_dir=tmp_path,
        dry_run=False,
        own_tab=False,
    )
    b._acquire_home_lock = lambda: None  # type: ignore[method-assign]
    b._release_home_lock = lambda: None  # type: ignore[method-assign]

    import sys
    import types

    fake_pw_pkg = types.ModuleType("playwright")
    fake_sync_api = types.ModuleType("playwright.sync_api")
    fake_sync_api.sync_playwright = lambda: fake_pw_cm  # type: ignore[attr-defined]
    fake_pw_pkg.sync_api = fake_sync_api  # type: ignore[attr-defined]
    with patch.dict(sys.modules, {"playwright": fake_pw_pkg, "playwright.sync_api": fake_sync_api}), patch(
        "lib.care.browser_sender.connect_over_cdp_resilient", return_value=fake_browser
    ):
        got = b._ensure_page()
    assert got is first_page
    assert ("response", b.network.note) in first_page.listeners

    # Switch to a popup /messages tab -> network.note must attach to popup_page too!
    pages_before = {first_page}
    fake_ctx.pages.append(popup_page)
    assert b._switch_to_new_messages_page(pages_before) is True
    assert b.page is popup_page
    assert ("response", b.network.note) in popup_page.listeners

    # Nested data envelope with status_code 7105 -> dm_privacy_blocked!
    b._clear_send_latches()
    popup_page.emit_response(
        _FakeResp(
            "https://www.tiktok.com/tiktok/v1/im/message/send/",
            200,
            {"data": {"status_code": 7105, "status_msg": "Unable to send message due to receiver's privacy settings"}},
        )
    )
    assert b.network.last_send_api_error == "dm_privacy_blocked"
    with pytest.raises(dm_browser.DmRefused) as exc_priv:
        b._ensure_parts_transmitted(0, 1, root=popup_page)
    assert exc_priv.value.kind == "dm_privacy_blocked"
    assert exc_priv.value.detail == "dm_privacy_blocked"

    # Nested extra envelope with error_code/prompts -> send_failure_detected!
    b._clear_send_latches()
    popup_page.emit_response(
        _FakeResp(
            "https://www.tiktok.com/tiktok/v1/im/message/send/",
            200,
            {"extra": {"error_code": 5001, "prompts": "Message failed to send"}},
        )
    )
    assert b.network.last_send_api_error == "send_failure_detected"


def test_click_send_svg_clicks_resolved_react_ancestor_on_first_attempt() -> None:
    """When dm-new-send-btn is an <svg>, raw click() can succeed as a no-op without firing the
    ancestor <div> React onClick; _click_send must resolve and mouse-click the ancestor first."""
    events: list[tuple[str, Any]] = []
    state = {"text": "สเปรด01"}

    class _SvgBtn:
        def __init__(self) -> None:
            self.last = self

        def count(self) -> int:
            return 1

        def click(self, timeout=None) -> None:
            events.append(("raw_svg_click", timeout))

        def evaluate(self, script: str, timeout=None):
            if "el.innerText" in script:
                return ["", "", "", ""]
            if "dispatchEvent" in script:
                events.append(("js_dispatch", script))
                state["text"] = ""
                return None
            if "getBoundingClientRect" in script:
                return {"x": 100.0, "y": 200.0, "width": 40.0, "height": 30.0}
            if script.strip() == "el => (el.tagName || '').toLowerCase()":
                return "svg"
            return None

    class _Mouse:
        def click(self, x: float, y: float) -> None:
            events.append(("mouse_click", (x, y)))
            state["text"] = ""

    b = dm_browser.BlDmBrowser.__new__(dm_browser.BlDmBrowser)
    b.page = type("_P", (), {"mouse": _Mouse(), "wait_for_timeout": lambda _s, _ms: None})()
    b.pace = 1.0
    svg_btn = _SvgBtn()

    b._click_send(svg_btn)
    assert ("mouse_click", (120.0, 215.0)) in events
    assert not any(ev[0] == "raw_svg_click" for ev in events)
    assert state["text"] == ""

    # Fallback when page.mouse is unavailable: dispatches pointer/mouse events on resolved ancestor.
    events.clear()
    state["text"] = "สเปรด01"
    b.page = type("_PNoMouse", (), {"wait_for_timeout": lambda _s, _ms: None})()
    b._click_send(svg_btn)
    assert any(ev[0] == "js_dispatch" for ev in events)
    assert not any(ev[0] == "raw_svg_click" for ev in events)


def test_control_labels_empty_svg_and_empty_contenteditable_avoid_fallback_rpcs() -> None:
    calls = {"inner_text": 0, "text_content": 0, "get_attribute": 0, "input_value": 0}

    class _EmptySvg:
        def evaluate(self, _script: str, timeout=None):
            return ["", "", "", ""]

        def inner_text(self, timeout=None):
            calls["inner_text"] += 1
            return ""

        def text_content(self, timeout=None):
            calls["text_content"] += 1
            return ""

        def get_attribute(self, _name: str, timeout=None):
            calls["get_attribute"] += 1
            return None

    assert dm_browser.control_labels(_EmptySvg()) == []
    assert calls["inner_text"] == 0
    assert calls["text_content"] == 0
    assert calls["get_attribute"] == 0

    class _EmptyContentEditable:
        def inner_text(self, timeout=None) -> str:
            calls["inner_text"] += 1
            return "\n"

        def input_value(self, timeout=None) -> str:
            calls["input_value"] += 1
            raise AssertionError("input_value must not be called when inner_text returned str")

    b = dm_browser.BlDmBrowser.__new__(dm_browser.BlDmBrowser)
    assert b._composer_text(_EmptyContentEditable()) == ""
    assert calls["inner_text"] == 1
    assert calls["input_value"] == 0


def test_svg_send_never_click_veto_still_blocks_destructive_label() -> None:
    clicked: list[str] = []

    class _BadSvg:
        def click(self, timeout=None) -> None:
            clicked.append("raw")

        def evaluate(self, script: str, timeout=None):
            if "el.innerText" in script:
                return ["", "", "Delete conversation", ""]
            return "svg"

    class _Mouse:
        def click(self, _x: float, _y: float) -> None:
            clicked.append("mouse")

    b = dm_browser.BlDmBrowser.__new__(dm_browser.BlDmBrowser)
    b.page = type("_P", (), {"mouse": _Mouse()})()
    with pytest.raises(dm_browser.NeverClick):
        b._click_send(_BadSvg())
    assert clicked == []

    class _SafeSvgDestructiveParent:
        def click(self, timeout=None) -> None:
            clicked.append("raw_parent")

        def evaluate(self, script: str, timeout=None):
            if "resolveSendTarget" in script and "innerText" in script:
                return ["Block user", "", "", ""]
            if "el.innerText" in script:
                return ["", "", "", ""]
            return "svg"

    with pytest.raises(dm_browser.NeverClick):
        b._click_send(_SafeSvgDestructiveParent())
    assert clicked == []
