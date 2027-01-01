"""Tests for tools/bl_dm — synthetic fixtures only, no network, no browser, no real comment data.

The browser driver is exercised against the HTML in tests/fixtures/bl_dm/ through a small fake of the
Playwright API it uses, so every refusal this task cares about (never type into a thread that already
holds a message, never click a destructive control, never send without both live keys) is proven here
rather than promised. The CTO runs the live probe on the real Browser Home.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from html.parser import HTMLParser
from pathlib import Path
import re
import sqlite3
from typing import Any
from urllib.parse import urlsplit
import zoneinfo

import pytest
import yaml

from tools import home_lock
from tools.bl_dm import cli
from tools.bl_dm.browser import (
    DEFAULT_HOME_LOCK_KEY,
    EXIT_LOCK_HELD,
    MESSAGES_URL,
    PUMP_SLICE_S,
    ROW_CLICK_TIMEOUT_MS,
    SEL,
    BlDmBrowser,
    DmRefused,
    LiveGateBlocked,
    NeverClick,
    StepFailed,
    ThreadState,
    _bubble_direction,
    _read_bubbles,
    check_live_gate,
    is_chat_frame_url,
    pick,
    refuse_never_click,
    split_message,
)
from tools.bl_dm.intent import (
    detect_broker,
    load_config,
    match_intent,
    normalize_text,
    rank_intents,
    specific_intents,
    strip_thai_marks,
)
from tools.bl_dm.ledger import (
    DMLedger,
    FUNNEL_STAGES,
    REPO_ROOT,
    format_utc_iso,
    load_private_vars,
    render_script,
    validate_state_dir,
)

FIXTURES = Path(__file__).parent / "fixtures" / "bl_dm"
TH_TZ = zoneinfo.ZoneInfo("Asia/Bangkok")


@pytest.fixture(scope="module")
def bl_config() -> dict[str, Any]:
    return load_config()


# ═══════════════════════════════════════════════════════════════════════════════════════════════
# A fake of the slice of Playwright the driver uses, over synthetic HTML
# ═══════════════════════════════════════════════════════════════════════════════════════════════
class _El:
    def __init__(self, tag: str, attrs: list[tuple[str, str | None]], parent: "_El | None") -> None:
        self.tag = tag.lower()
        self.attrs = {k.lower(): (v or "") for k, v in attrs}
        self.parent = parent
        self.children: list[_El] = []
        self.own_text = ""

    @property
    def classes(self) -> set[str]:
        return set((self.attrs.get("class") or "").split())

    def all_text(self) -> str:
        pieces = [self.own_text] + [child.all_text() for child in self.children]
        return " ".join(" ".join(pieces).split())


class _DocParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root = _El("root", [], None)
        self.stack = [self.root]

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() in ("img", "br", "meta", "input"):
            self.stack[-1].children.append(_El(tag, attrs, self.stack[-1]))
            return
        el = _El(tag, attrs, self.stack[-1])
        self.stack[-1].children.append(el)
        self.stack.append(el)

    def handle_endtag(self, tag: str) -> None:
        for i in range(len(self.stack) - 1, 0, -1):
            if self.stack[i].tag == tag.lower():
                del self.stack[i:]
                return

    def handle_data(self, data: str) -> None:
        self.stack[-1].own_text += data


_COMPOUND_RE = re.compile(r"^(?P<tag>[a-zA-Z][\w-]*)?(?P<rest>(?:\[[^\]]+\]|\.[\w-]+|#[\w-]+)*)$")
_PART_RE = re.compile(r"\[([^\]]+)\]|\.([\w-]+)|#([\w-]+)")


def _matches(el: _El, selector: str) -> bool:
    """A single compound selector: tag, [attr], [attr=v], [attr*=v i], .class, #id. Enough for SEL."""
    has = re.search(r":has\((\w+):text-is\('([^']*)'\)\)$", selector)
    if has:
        if not any(d.all_text().strip() == has.group(2) for d in _descendants(el, has.group(1))):
            return False
        selector = selector[: has.start()]
    for neg in re.finditer(r":not\(([^()]+)\)", selector):
        if _matches(el, neg.group(1)):
            return False
    selector = re.sub(r":not\([^()]+\)", "", selector)
    match = _COMPOUND_RE.match(selector.strip())
    if not match:
        raise AssertionError(f"the fixture matcher does not support this selector: {selector!r}")
    if match.group("tag") and el.tag != match.group("tag").lower():
        return False
    for part in _PART_RE.finditer(match.group("rest") or ""):
        cls, attr, el_id = part.group(2), part.group(1), part.group(3)
        if el_id:
            if el.attrs.get("id", "") != el_id:
                return False
            continue
        if cls:
            if cls not in el.classes:
                return False
            continue
        body = attr.strip()
        flag_i = body.endswith(" i")
        if flag_i:
            body = body[:-2].strip()
        if "*=" in body:
            name, _, want = body.partition("*=")
            value = el.attrs.get(name.strip().lower(), "")
            if flag_i:
                if want.strip().strip("'\" ").lower() not in value.lower():
                    return False
            elif want.strip().strip("'\" ") not in value:
                return False
        elif "^=" in body:
            name, _, want = body.partition("^=")
            value = el.attrs.get(name.strip().lower(), "")
            if flag_i:
                if not value.lower().startswith(want.strip().strip("'\" ").lower()):
                    return False
            elif not value.startswith(want.strip().strip("'\" ")):
                return False
        elif "=" in body:
            name, _, want = body.partition("=")
            if el.attrs.get(name.strip().lower(), None) != want.strip().strip("'\" "):
                return False
        elif body.lower() not in el.attrs:
            return False
    return True


def _split_commas(selector: str) -> list[str]:
    """Split a selector group at top-level commas (outside `[...]`)."""
    branches: list[str] = []
    depth = 0
    current = ""
    for char in selector:
        if char == "[":
            depth += 1
        elif char == "]":
            depth -= 1
        elif char == "," and depth == 0:
            if current.strip():
                branches.append(current.strip())
            current = ""
            continue
        current += char
    if current.strip():
        branches.append(current.strip())
    return branches


def _split_chain(selector: str) -> list[str]:
    """Compound selectors of a descendant chain split at top-level whitespace."""
    parts: list[str] = []
    depth = 0
    current = ""
    for char in selector.strip():
        if char in "[(":
            depth += 1
        elif char in "])":
            depth -= 1
        if char.isspace() and depth == 0:
            if current:
                parts.append(current)
                current = ""
            continue
        current += char
    if current:
        parts.append(current)
    return parts


def _matches_chain(el: _El, parts: list[str], stop: _El | None) -> bool:
    """`el` matches the chain: it matches the last part and an ancestor matches the rest."""
    if not _matches(el, parts[-1]):
        return False
    if len(parts) == 1:
        return True
    parent = el.parent
    while parent is not None and parent is not stop:
        if _matches_chain(parent, parts[:-1], stop):
            return True
        parent = parent.parent
    return False


def _descendants(root: _El, selector: str, _stop: _El | None = None) -> list[_El]:
    branches = _split_commas(selector)
    if len(branches) > 1:
        seen: set[int] = set()
        merged: list[_El] = []
        for branch in branches:
            for item in _descendants(root, branch, _stop):
                if id(item) not in seen:
                    seen.add(id(item))
                    merged.append(item)
        return merged
    stop = root if _stop is None else _stop
    parts = _split_chain(selector)
    found: list[_El] = []
    for child in root.children:
        if _matches_chain(child, parts, stop):
            found.append(child)
        found.extend(_descendants(child, selector, stop))
    return found


class _Locator:
    def __init__(self, page: "FixturePage", elements: list[_El]) -> None:
        self._page, self._els = page, elements

    def count(self) -> int:
        return len(self._els)

    @property
    def first(self) -> "_Locator":
        return _Locator(self._page, self._els[:1])

    @property
    def last(self) -> "_Locator":
        return _Locator(self._page, self._els[-1:])

    def nth(self, i: int) -> "_Locator":
        return _Locator(self._page, self._els[i : i + 1])

    def all_inner_texts(self) -> list[str]:
        return [el.all_text() for el in self._els]

    def inner_text(self, *_: Any) -> str:
        if not self._els:
            raise RuntimeError("no element")
        return self._els[0].all_text()

    def get_attribute(self, name: str) -> str | None:
        if not self._els:
            return None
        return self._els[0].attrs.get(name.lower())

    def locator(self, selector: str) -> "_Locator":
        found: list[_El] = []
        for el in self._els:
            found.extend(_descendants(el, selector))
        return _Locator(self._page, found)

    def scroll_into_view_if_needed(self, **_: Any) -> None:
        if not self._els:
            raise RuntimeError("no element to scroll")
        self._page.scrolled.append(self._els[0].all_text() or self._els[0].tag)

    def click(self, **_: Any) -> None:
        if not self._els:
            raise RuntimeError("no element to click")
        element = self._els[0]
        if self._page.composer_click_fails and element.attrs.get("contenteditable") == "true":
            raise TimeoutError("simulated DraftJS hit-test overlay timeout on contenteditable")
        if self._page.svg_send_click_fails and element.tag == "svg":
            raise TimeoutError("simulated SVG hit-test timeout on dm-new-send-btn")
        self._page.clicks.append(element.all_text() or element.attrs.get("aria-label") or element.tag)
        self._page._trigger_row_action("click", element)

    def _evaluate(self, script: str) -> Any:
        if not self._els:
            raise RuntimeError("no element to evaluate")
        element = self._els[0]
        self._page.evaluated.append((script, element.all_text() or element.attrs.get("aria-label") or element.tag))
        if "focus()" in script:
            self._page._focused = element
            self._page.focused.append(element.all_text() or element.tag)
        if "click()" in script or "MouseEvent('click'" in script:
            self._page.js_clicks.append(element.all_text() or element.attrs.get("aria-label") or element.tag)
            self._page._trigger_row_action("js_click", element)
        return None

    def __getattr__(self, name: str) -> Any:
        if name == "evaluate" and self._page.enable_evaluate:
            return self._evaluate
        raise AttributeError(name)

    def dispatch_event(self, event_type: str, **_: Any) -> None:
        if not self._els:
            raise RuntimeError("no element to dispatch_event")
        element = self._els[0]
        self._page.dispatched.append((event_type, element.all_text() or element.tag))
        self._page._trigger_row_action(f"dispatch:{event_type}", element)

    def focus(self, **_: Any) -> None:
        if not self._els:
            raise RuntimeError("no element to focus")
        element = self._els[0]
        self._page._focused = element
        self._page.focused.append(element.all_text() or element.tag)

    def press(self, key: str, **_: Any) -> None:
        if not self._els:
            raise RuntimeError("no element to press")
        self._page._focused = self._els[0]
        self._page.keyboard.press(key)

    def type(self, text: str, delay: int | None = None) -> None:
        self._page.typed.append(text)


class _FakeResponse:
    """The slice of Playwright's `Response` a network-census row is built from. Invented data only.

    `body` may be a dict (JSON, readable), a string (not JSON at all) or `_UNREADABLE` (declared JSON
    that will not parse) — the three shapes the census has to survive.
    """

    def __init__(self, url: str, *, status: int = 200, method: str = "GET", body: Any = None,
                 content_type: str = "application/json") -> None:
        self.url = url
        self.status = status
        self.request = _FakeRequest(method)
        self._body = body
        self._content_type = content_type

    def header_value(self, name: str) -> str | None:
        return self._content_type if str(name).lower() == "content-type" else None

    def json(self) -> Any:
        if self._body is _UNREADABLE:
            raise ValueError("not JSON")
        return self._body


class _FakeRequest:
    def __init__(self, method: str) -> None:
        self.method = method


_UNREADABLE = object()          # a response whose content-type says JSON but whose body will not parse


class _Keyboard:
    def __init__(self, page: "FixturePage") -> None:
        self._page = page

    def insert_text(self, text: str) -> None:
        self._page.typed.append(text)

    def press(self, key: str) -> None:
        self._page.keys.append(key)
        if key == "Enter" and self._page._focused is not None:
            self._page._trigger_row_action("keyboard_enter", self._page._focused)


class _FrameRoot:
    """A frame-scoped locator root: `locator(sel)` searches THAT frame's document.

    Stands in for Playwright's `FrameLocator` / `Frame`, which both expose `.locator()` — the driver
    needs nothing else from a frame, which is the point of driving `frame_locator`.
    """

    def __init__(self, page: "FixturePage", url: str, src: str | None = None,
                 exists: bool = True) -> None:
        # `src is None` means the page's own frame. The document is read on EVERY call, so a frame
        # that is still loading really does change under a polling driver.
        self._page, self.url, self._src, self.exists = page, url, src, exists

    def _doc(self) -> "_DocParser":
        return self._page._top_doc() if self._src is None else self._page._frame_doc(self._src)

    def locator(self, selector: str) -> "_Locator":
        if not self.exists:            # no such iframe: Playwright matches nothing, and so must this
            return _Locator(self._page, [])
        doc = self._doc()
        if selector == "body":
            return _Locator(self._page, [doc.root])
        return _Locator(self._page, _descendants(doc.root, selector))


class FixturePage:
    """A page whose documents come from `docs` (url fragment -> HTML) and which records every act.

    `typed` and `clicks` are the point: a test asserts they stay EMPTY when a send must not happen.
    `signed_out=True` models the Browser Home having lost its session: every navigation lands on the
    login page, which is what the real site does, and the driver must refuse instead of driving it.

    A fixture `<iframe>` is loaded from the document its `data-fixture` names.
    `frame_loads_after=N` models TikTok's Business Suite frame: for its first N polls the frame
    holds ONLY the header hooks (`frame_loading.html`) — it is still loading, exactly as the CTO's
    live probe found it at 12 s.
    """

    def __init__(self, docs: dict[str, str], url: str = "https://www.tiktok.com/messages",
                 signed_out: bool = False, frame_loads_after: int = 0,
                 frame_mounts_after: int = 0,
                 conv_fixtures: dict[str, str] | None = None,
                 row_click_rules: dict[str, dict[str, str]] | None = None,
                 enable_evaluate: bool = False,
                 composer_click_fails: bool = False,
                 svg_send_click_fails: bool = False,
                 request_group_fixture: str | None = None) -> None:
        self.docs = docs
        self.url = url
        self.signed_out = signed_out
        self.frame_loads_after = frame_loads_after
        self.frame_mounts_after = frame_mounts_after
        self.conv_fixtures = dict(conv_fixtures or {})
        self.row_click_rules = {k: dict(v) for k, v in (row_click_rules or {}).items()}
        self.enable_evaluate = bool(enable_evaluate)
        self.composer_click_fails = bool(composer_click_fails)
        self.svg_send_click_fails = bool(svg_send_click_fails)
        self.request_group_fixture = request_group_fixture
        self._active_conv_fixture: str | None = None
        self._active_folder_fixture: str | None = None
        self._focused: _El | None = None
        self.opened_conv_ids: list[str] = []
        self.back_clicks = 0
        self.typed: list[str] = []
        self.clicks: list[str] = []
        self.js_clicks: list[str] = []
        self.evaluated: list[tuple[str, str]] = []
        self.scrolled: list[str] = []
        self.dispatched: list[tuple[str, str]] = []
        self.focused: list[str] = []
        self.keys: list[str] = []
        self.waits = 0
        self.handlers: dict[str, list[Any]] = {}
        self._queued: list[_FakeResponse] = []
        self.keyboard = _Keyboard(self)
        self._root = _DocParser()
        self._root.feed(self._doc_for(url))

    # ── the network (CTO iter 3: a response handler runs only while a call is pumping) ────────
    def on(self, event: str, handler: Any) -> None:
        """Playwright's `page.on`: the driver registers its response census here."""
        self.handlers.setdefault(event, []).append(handler)

    def emit_response(self, url: str, **kwargs: Any) -> _FakeResponse:
        """Queue a response the browser received. It is DELIVERED on the next pump, never on arrival:
        in Playwright's sync API an event handler runs only while a Playwright call is pumping, so a
        queued response is invisible to the driver until something calls `wait_for_timeout`."""
        response = _FakeResponse(url, **kwargs)
        self._queued.append(response)
        return response

    def _deliver(self) -> None:
        queued, self._queued = self._queued, []
        for response in queued:
            for handler in self.handlers.get("response", []):
                handler(response)

    def _doc_for(self, url: str) -> str:
        # Longest matching fragment wins, so "/messages/@x" beats "messages" whatever the order.
        hits = [(fragment, html) for fragment, html in self.docs.items() if fragment in url]
        if hits:
            return max(hits, key=lambda pair: len(pair[0]))[1]
        return "<!doctype html><body><p>nothing here</p></body>"

    def goto(self, url: str, wait_until: str | None = None) -> None:
        self.url = "https://www.tiktok.com/login" if self.signed_out else self._redirected(url)
        self._active_conv_fixture = None
        self._active_folder_fixture = None
        parser = _DocParser()
        parser.feed(self._doc_for(self.url))
        self._root = parser

    def _redirected(self, url: str) -> str:
        """The live redirect the CTO measured: www.tiktok.com/messages lands on the Business Suite
        page. Only when the fixture set has that page, so the older-layout tests stay as they are."""
        path = (urlsplit(url or "").path or "").rstrip("/")
        if "business-suite/messages" in self.docs and path.endswith("/messages"):
            return "https://www.tiktok.com/business-suite/messages?lang=en"
        return url

    def _conv_id_for(self, element: _El) -> str:
        cur: _El | None = element
        while cur is not None:
            cid = cur.attrs.get("data-conv-id")
            if cid:
                return cid
            cur = cur.parent
        return ""

    def _trigger_row_action(self, action: str, element: _El) -> None:
        """Dispatch a click/dispatch/Enter action on a row, honoring per-conv `row_click_rules`."""
        cid = self._conv_id_for(element)
        if cid and cid in self.row_click_rules:
            if action == "click":
                rung = (
                    "nickname_click"
                    if element.attrs.get("data-e2e") == "dm-new-conversation-nickname"
                    else "row_click"
                )
            elif action == "dispatch:click":
                rung = "dispatch_click"
            elif action == "keyboard_enter":
                rung = "keyboard_enter"
            else:
                rung = action
            mode = self.row_click_rules[cid].get(rung, "ok")
            if mode == "timeout":
                raise TimeoutError(f"simulated {rung} timeout on {cid}")
            if mode == "noop":
                return
        self.open_from(element)

    def open_from(self, element: _El) -> None:
        """A control with `data-href` opens that page; clicking a conversation row (or its
        nickname child) opens its chat fixture inside the iframe, and clicking the chatbox back
        control returns to the inbox list."""
        cur: _El | None = element
        while cur is not None:
            if cur.attrs.get("data-e2e") == "dm-new-chatbox-back":
                self._active_conv_fixture = None
                self.back_clicks += 1
                return
            req_fix = cur.attrs.get("data-requests-fixture") or (
                self.request_group_fixture
                if ("DivRequestGroup" in (cur.attrs.get("class") or "") or "e20bn7t0" in cur.classes)
                else None
            )
            if req_fix:
                self._active_folder_fixture = req_fix
                self._active_conv_fixture = None
                return
            cid = cur.attrs.get("data-conv-id")
            if cid and cid in self.conv_fixtures:
                self._active_conv_fixture = self.conv_fixtures[cid]
                self.opened_conv_ids.append(cid)
                return
            cur = cur.parent
        target = element.attrs.get("data-href")
        if not target:
            return
        handle = ""
        match = re.search(r"/@([A-Za-z0-9._]+)", self.url)
        if match:
            handle = match.group(1)
        self.goto(target.replace("{handle}", handle))

    def close(self) -> None:
        self.closed = True

    def _top_doc(self) -> _DocParser:
        override = self._active_conv_fixture or self._active_folder_fixture
        if override and not _descendants(self._root.root, "iframe"):
            html = self.docs.get(override)
            if html is None:
                try:
                    html = _fixture(override)
                except OSError:
                    html = ""
            if html:
                parser = _DocParser()
                parser.feed(html)
                return parser
        return self._root

    def locator(self, selector: str) -> _Locator:
        doc = self._top_doc()
        if selector == "body":
            return _Locator(self, [doc.root])
        return _Locator(self, _descendants(doc.root, selector))

    def inner_text(self, selector: str) -> str:
        return self.locator(selector).inner_text()

    def evaluate(self, script: str, *_args: Any) -> Any:
        if "readyState" in str(script):
            return "complete"
        return None

    def wait_for_timeout(self, ms: int) -> None:
        """One Playwright call = one pump. Queued responses are handed to their handlers HERE and
        nowhere else, which is exactly how the sync API behaves (CTO iter 3, 2026-12-17)."""
        self.waits += 1
        if self.frame_mounts_after > 0:
            self.frame_mounts_after -= 1       # the iframe element itself mounts after N polls
        elif self.frame_loads_after > 0:
            self.frame_loads_after -= 1        # the chat frame finishes loading after M more polls
        self._deliver()

    # ── frames (the Business Suite chat UI lives in one) ──────────────────────────────────────
    def _iframe_srcs(self) -> list[str]:
        if self.frame_mounts_after > 0:
            return []
        return [el.attrs.get("src", "") for el in _descendants(self._root.root, "iframe")]

    def _frame_doc(self, src: str) -> "_DocParser":
        """The iframe's document: `frame_loading.html` while it is still loading, else its fixture."""
        name = "frame_loading.html"
        for el in _descendants(self._root.root, "iframe"):
            if el.attrs.get("src", "") == src and self.frame_loads_after <= 0:
                name = (
                    self._active_conv_fixture
                    or self._active_folder_fixture
                    or el.attrs.get("data-fixture")
                    or "frame_loading.html"
                )
                break
        if name in self.docs:
            html = self.docs[name]
        else:
            try:
                html = _fixture(name)
            except OSError:
                html = "<!doctype html><body></body>"
        parser = _DocParser()
        parser.feed(html)
        return parser

    def frame_locator(self, selector: str) -> _FrameRoot:
        """Playwright's `page.frame_locator(css)`: a root scoped to the matching iframe."""
        for src in self._iframe_srcs():
            if _matches(_El("iframe", [("src", src)], None), selector):
                return _FrameRoot(self, src, src)
        return _FrameRoot(self, "", "", exists=False)             # no iframe matched

    @property
    def frames(self) -> list[_FrameRoot]:
        """Playwright's `page.frames`: the main frame first, then each iframe."""
        out = [_FrameRoot(self, self.url)]
        for src in self._iframe_srcs():
            out.append(_FrameRoot(self, src, src))
        return out


def _fixture(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def _docs(**overrides: str) -> dict[str, str]:
    """url fragment -> page. A profile's Message control carries data-href to its thread, so
    read_thread() really does walk profile -> Message -> conversation, as it does live."""
    profile = _fixture("profile.html")
    docs = {
        "messages": _fixture("inbox.html"),
        "/messages/@synth_user_01": _fixture("thread_text.html"),
        "/messages/@synth_user_02": _fixture("thread_media.html"),
        "/messages/@synth_user_03": _fixture("thread_existing.html"),
        "/messages/@synth_user_04": _fixture("thread_text.html"),
        "/messages/@synth_user_05": _fixture("thread_empty.html"),
        "/@synth_user_01": profile,
        "/@synth_user_02": profile,
        "/@synth_user_03": profile,
        "/@synth_user_04": _fixture("profile_dm_closed.html"),
        "/@synth_user_05": profile,
    }
    docs.update(overrides)
    return docs


def _browser(page: FixturePage, *, dry_run: bool = True, state_dir: Path | None = None,
             config: dict[str, Any] | None = None, env: dict[str, str] | None = None) -> BlDmBrowser:
    return BlDmBrowser(
        page=page,
        dry_run=dry_run,
        state_dir=state_dir or Path("/tmp/bl-dm-test-state"),
        config=config if config is not None else load_config(),
        env=env if env is not None else {},
        rng=__import__("random").Random(11),
        pace=0.0,                      # every `wait_for_timeout` is a counter here, never a sleep
    )


def _synthetic_actions_ledger(db_path: Path) -> Path:
    """The real bl_comment_reply shape (table `actions`), stocked with invented rows only."""
    conn = sqlite3.connect(str(db_path))
    conn.execute(
        """
        CREATE TABLE actions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            account TEXT NOT NULL, subject TEXT NOT NULL, kind TEXT NOT NULL, status TEXT NOT NULL,
            reason TEXT NOT NULL DEFAULT '', author TEXT NOT NULL DEFAULT '',
            context TEXT NOT NULL DEFAULT '', text TEXT NOT NULL DEFAULT '',
            text_norm TEXT NOT NULL DEFAULT '', text_sha TEXT NOT NULL DEFAULT '',
            attempts INTEGER NOT NULL DEFAULT 1, card_sent_on TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
            UNIQUE(account, subject, kind)
        )
        """
    )
    now = "2026-12-16T10:00:00+00:00"
    rows = [
        # the replier replied to a keyword comment, then approved a first DM for that person
        ("black_liquidity", "synth_cmt_9", "reply", "sent", "verified", "synth_user_01",
         "synth_clip_1", "[DRAFT] reply text", "", "", 1, "", now, now),
        ("black_liquidity", "user:synth_user_01", "dm", "sent", "verified", "synth_user_01",
         "synth_clip_1", json.dumps(["[DRAFT] สวัสดีครับ เห็นคอมเมนต์เรื่องรีเบตครับ"],
                                    ensure_ascii=False), "", "", 1, "", now, now),
        # a DM row whose reason carries the matched keyword instead of a draft
        ("black_liquidity", "user:synth_user_02", "dm", "sent", "keyword:รีเบต", "synth_user_02",
         "synth_clip_2", "", "", "", 1, "", now, now),
        # a keyword hit the replier did NOT approve for a DM: counted, never messaged
        ("black_liquidity", "synth_cmt_11", "skip", "skipped", "matched 'ซิกแนล' (edits=0)",
         "synth_user_09", "synth_clip_1", "", "", "", 1, "", now, now),
    ]
    cols = ("account, subject, kind, status, reason, author, context, text, text_norm,"
            " text_sha, attempts, card_sent_on, created_at, updated_at")
    conn.executemany(f"INSERT INTO actions ({cols}) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)
    conn.commit()
    conn.close()
    return db_path


# ═══════════════════════════════════════════════════════════════════════════════════════════════
# 1. Intent: exact, synonyms, typos, Thai marks, and the polite-particle trap
# ═══════════════════════════════════════════════════════════════════════════════════════════════
def test_intent_exact_and_synonym_matches(bl_config: dict[str, Any]) -> None:
    assert match_intent("อยากได้รีเบตครับ", bl_config).intent == "rebate"
    assert match_intent("ขอเงินคืนค่าสเปรดหน่อย", bl_config).intent == "rebate"
    assert match_intent("อยากสมัครโบรกเริ่มต้นเทรด", bl_config).intent == "open_account"
    assert match_intent("ขอเข้าห้องซิกครับ", bl_config).intent == "signal_vip"
    assert match_intent("สนใจขอรายละเอียดหน่อยครับ", bl_config).intent == "other"


def test_intent_thai_tone_vowel_and_typo_tolerance(bl_config: dict[str, Any]) -> None:
    assert strip_thai_marks("รีเบต") == strip_thai_marks("ริเบต")
    assert match_intent("ขอริเบตหน่อยครับ", bl_config).intent == "rebate"
    assert match_intent("อยากเปิดพอตครับ", bl_config).intent == "open_account"
    assert match_intent("สนใจซิกแนวครับ", bl_config).intent == "signal_vip"
    assert match_intent("how to get rebbate?", bl_config).intent == "rebate"


def test_intent_below_threshold_returns_none(bl_config: dict[str, Any]) -> None:
    """The polite particle "ครับ" must not manufacture an intent (the bug this test was written for:
    "คลิปสนุกมากครับ" scored 0.86 against the greeting synonym "ทักครับ")."""
    for text in ("วันนี้อากาศดีมากครับ กินข้าวหรือยัง", "คลิปสนุกมากครับ ขอบคุณ", "555555", "   "):
        matched = match_intent(text, bl_config)
        assert matched.intent == "none", (text, matched.to_dict())
        assert not matched.matched


def test_two_specific_intents_are_reported_as_conflicting(bl_config: dict[str, Any]) -> None:
    text = "อยากได้รีเบต แล้วก็อยากเปิดพอร์ตใหม่ด้วย"
    hits = rank_intents(text, bl_config)
    assert specific_intents(hits, bl_config) == ["rebate", "open_account"]
    # one specific intent plus the catch-all is NOT a conflict
    ok = rank_intents("สนใจรีเบตครับ", bl_config)
    assert specific_intents(ok, bl_config) == ["rebate"]


def test_broker_detection_and_short_ascii_boundaries(bl_config: dict[str, Any]) -> None:
    assert detect_broker("ใช้ exness อยู่ครับ", bl_config) == "exness"
    assert detect_broker("เทรดกับเอ็กเนส", bl_config) == "exness"
    assert detect_broker("เปิดบัญชี xm ครับ", bl_config) == "xm"
    assert detect_broker("merry xmas everyone", bl_config) is None
    assert normalize_text("  EXNESS!! ​ ") == "exness"


# ═══════════════════════════════════════════════════════════════════════════════════════════════
# 2. Ledger: funnel, one-shot idempotency, needs_human, report
# ═══════════════════════════════════════════════════════════════════════════════════════════════
def test_ledger_refuses_repo_state_dir() -> None:
    with pytest.raises(ValueError, match="inside the repository"):
        validate_state_dir(REPO_ROOT / "state" / "bl-dm")


def test_ledger_funnel_is_monotonic(tmp_path: Path) -> None:
    with DMLedger(tmp_path / "state") as ledger:
        ledger.upsert_conversation("synth_user_10", source_comment_id="synth_cmt_10", intent="rebate")
        for stage in FUNNEL_STAGES:
            assert ledger.advance_stage("synth_user_10", stage)["stage"] == stage
        # a later upsert at an earlier stage never regresses the conversation
        assert ledger.upsert_conversation("synth_user_10", stage="commented")["stage"] == "done"


def test_dry_run_never_spends_the_one_first_dm(tmp_path: Path) -> None:
    """A dry run must be repeatable and must NOT block the real send: a message request to a
    non-follower is a single attempt, so only a real send may consume it."""
    state = tmp_path / "state"
    with DMLedger(state) as ledger:
        conv = ledger.upsert_conversation("synth_user_11", intent="rebate")
        ledger.record_message(conversation_id=conv["id"], user_handle="synth_user_11", direction="out",
                              mode="offense", first_message=True, intent="rebate",
                              text="[DRAFT] a", status="dry_run")
        assert not ledger.has_offense_first_message("synth_user_11", "rebate")
        assert ledger.sent_offense_handles() == set()
        # a second dry run is fine (the unique index ignores dry_run rows)
        ledger.record_message(conversation_id=conv["id"], user_handle="synth_user_11", direction="out",
                              mode="offense", first_message=True, intent="rebate",
                              text="[DRAFT] a", status="dry_run")
        # ... and the real send is the one that consumes it
        ledger.record_message(conversation_id=conv["id"], user_handle="synth_user_11", direction="out",
                              mode="offense", first_message=True, intent="rebate",
                              text="[DRAFT] a", status="sent")
        assert ledger.has_offense_first_message("synth_user_11", "rebate")
        with pytest.raises(sqlite3.IntegrityError):
            ledger.record_message(conversation_id=conv["id"], user_handle="synth_user_11",
                                  direction="out", mode="offense", first_message=True, intent="rebate",
                                  text="[DRAFT] b", status="sent")


def test_ledger_needs_human_and_report(tmp_path: Path) -> None:
    with DMLedger(tmp_path / "state") as ledger:
        ledger.upsert_conversation("synth_user_12", intent="rebate", stage="dm_first_sent")
        ledger.mark_needs_human("synth_user_12", "image")
        report = ledger.build_report()
        assert report["summary"]["needs_human_count"] == 1
        assert report["needs_human"][0]["reason"] == "image"
        assert report["needs_human"][0]["user_handle"] == "synth_user_12"
        # a needs_human conversation is not in the "we are waiting for them" list
        assert report["open_no_reply"] == []


def test_one_reply_in_several_bubbles_counts_once(tmp_path: Path) -> None:
    with DMLedger(tmp_path / "state") as ledger:
        for handle, ts in (("synth_a", "10:00:00"), ("synth_a", "10:00:00"), ("synth_a", "10:00:08"),
                           ("synth_b", "10:00:05"), ("synth_a", "10:05:00")):
            conv = ledger.upsert_conversation(handle, intent="rebate")
            ledger.record_message(conversation_id=conv["id"], user_handle=handle, direction="out", mode="defense",
                                  text="x", status="sent", ts=f"2026-12-24T{ts}Z")
        assert ledger.count_outbound_since("2026-12-24T00:00:00Z") == 5
        assert ledger.count_replies_since("2026-12-24T00:00:00Z") == 3


def test_pacing_counters_ignore_dry_runs(tmp_path: Path) -> None:
    with DMLedger(tmp_path / "state") as ledger:
        conv = ledger.upsert_conversation("synth_user_13", intent="rebate")
        ledger.record_message(conversation_id=conv["id"], user_handle="synth_user_13", direction="out",
                              mode="offense", first_message=True, intent="rebate", text="x",
                              status="dry_run")
        assert ledger.count_outbound_since("2000-01-01T00:00:00Z") == 0
        assert ledger.last_outbound_at() is None
        ledger.record_message(conversation_id=conv["id"], user_handle="synth_user_13", direction="out",
                              mode="offense", first_message=True, intent="rebate", text="x",
                              status="sent")
        assert ledger.count_outbound_since("2000-01-01T00:00:00Z") == 1
        assert ledger.last_outbound_at() is not None


def test_private_vars_and_script_rendering(tmp_path: Path) -> None:
    state = tmp_path / "state"
    state.mkdir()
    assert load_private_vars(state) == {}
    tpl = "XM={xm_code} EXNESS={exness_link} KEEP={unknown_key}"
    assert render_script(tpl, {}) == tpl          # no private.yaml: placeholders stay, no crash
    (state / "private.yaml").write_text(
        yaml.safe_dump({"xm_code": "SYNTH_XM_999", "exlink": "x",
                        "exness_link": "https://example.invalid/partner-ib"}), encoding="utf-8")
    rendered = render_script(tpl, load_private_vars(state))
    assert "SYNTH_XM_999" in rendered and "https://example.invalid/partner-ib" in rendered
    assert "{unknown_key}" in rendered


def test_format_utc_iso_handles_epoch_and_iso() -> None:
    assert format_utc_iso(1718000000) == "2024-06-10T06:13:20Z"
    assert format_utc_iso("2026-12-16T10:00:00Z") == "2026-12-16T10:00:00Z"


# ═══════════════════════════════════════════════════════════════════════════════════════════════
# 3. The splitter (CEO: <= 300 chars a message) and the live gate
# ═══════════════════════════════════════════════════════════════════════════════════════════════
def test_split_message_never_exceeds_the_limit() -> None:
    assert split_message("สวัสดีครับ") == ["สวัสดีครับ"]
    assert split_message("") == []
    # Thai has no spaces: a 700-char clause must still come back in <=300-char pieces
    parts = split_message("ก" * 700)
    assert [len(p) for p in parts] == [300, 300, 100]
    # ... and nothing is lost
    assert "".join(parts) == "ก" * 700
    # a numbered script keeps its lines while it fits
    steps = "1. เปิดพอร์ต XM\n2. ใส่โค้ดพาร์ทเนอร์\n3. แจ้งกลับ"
    assert split_message(steps) == [steps]


def test_split_message_fuzz_never_exceeds_and_loses_nothing() -> None:
    import random

    rng = random.Random(4)
    alphabet = "กขคงabc .!?\n"
    for _ in range(200):
        text = "".join(rng.choice(alphabet) for _ in range(rng.randint(0, 900)))
        parts = split_message(text)
        assert all(0 < len(p) <= 300 for p in parts), [len(p) for p in parts]
        assert "".join("".join(p.split()) for p in parts) == "".join(text.split())


def test_live_gate_needs_env_and_approval_file(tmp_path: Path) -> None:
    state = tmp_path / "state"
    state.mkdir()
    ok, why = check_live_gate(state, {})
    assert not ok and "BL_DM_LIVE" in why
    ok, why = check_live_gate(state, {"BL_DM_LIVE": "1"})
    assert not ok and "LIVE_APPROVED" in why
    (state / "LIVE_APPROVED").write_text("not-a-card-id", encoding="utf-8")
    ok, why = check_live_gate(state, {"BL_DM_LIVE": "1"})
    assert not ok and "Q-" in why
    (state / "LIVE_APPROVED").write_text("Q-20261217-0200-abcd\n", encoding="utf-8")
    assert check_live_gate(state, {"BL_DM_LIVE": "1"}) == (True, "")


def test_a_destructive_control_is_never_clicked() -> None:
    for label in ("Delete", "Block", "Report", "Unfollow", "ลบ", "บล็อก"):
        with pytest.raises(NeverClick):
            refuse_never_click(label)
    refuse_never_click("Send")          # the control we do click passes


# ═══════════════════════════════════════════════════════════════════════════════════════════════
# 4. The driver, over synthetic HTML
# ═══════════════════════════════════════════════════════════════════════════════════════════════
def test_read_inbox_reports_the_conversation_id_display_name_and_unread() -> None:
    """A live row carries a `data-conv-id` and a display name; it has no href and no @handle
    (measured 2026-12-17), so the id is the identity the reader must report."""
    page = FixturePage(_docs())
    inbox = _browser(page).read_inbox()
    assert [i["conv_id"] for i in inbox] == ["0:1:synth_conv_01:synth_self",
                                             "0:1:synth_conv_02:synth_self"]
    assert [i["display_name"] for i in inbox] == ["Synth User One", "Synth User Two"]
    assert [i["unread"] for i in inbox] == [True, False]
    assert [i["handle"] for i in inbox] == ["", ""]     # a display name is not a handle
    assert page.typed == [] and page.clicks == []       # reading touches nothing


def test_read_thread_reads_dom_text_and_direction() -> None:
    page = FixturePage(_docs())
    state = _browser(page).read_thread("synth_user_01")
    assert state.exists is True
    assert [m.direction for m in state.messages] == ["in", "in"]
    assert state.messages[0].text == "สนใจรีเบตครับ"
    assert state.incoming_text.startswith("สนใจรีเบตครับ")
    assert "exness" in state.incoming_text
    assert not state.has_media
    assert page.typed == []


def test_read_thread_marks_an_image_or_sticker_as_not_text() -> None:
    """CEO 2026-12-17: a picture is never guessed at, and it is read as DOM, never a screenshot."""
    page = FixturePage(_docs())
    state = _browser(page).read_thread("synth_user_02")
    assert state.has_media
    assert [m.kind for m in state.messages] == ["image", "sticker"]
    assert state.incoming_text == ""


# ═══════════════════════════════════════════════════════════════════════════════════════════════
# 4b. The Business Suite frame — the chat UI is inside an IFRAME (CTO live probe 2026-12-17)
# ═══════════════════════════════════════════════════════════════════════════════════════════════
def _suite_docs(**overrides: str) -> dict[str, str]:
    """The same pages, served the way the live site serves them: /messages redirects to the Business
    Suite page, and every thread document sits inside that page's iframe."""
    docs = _docs()
    docs["business-suite/messages"] = _fixture("business_suite.html")
    docs["/messages/@synth_user_01"] = _fixture("business_thread.html")
    docs["/messages/@synth_user_05"] = _fixture("business_thread_empty.html")
    docs.update(overrides)
    return docs


def test_read_inbox_follows_the_redirect_into_the_frame() -> None:
    """Querying the top document read 0 rows live, because the rows are in the iframe."""
    page = FixturePage(_suite_docs())
    inbox = _browser(page).read_inbox()
    assert [i["conv_id"] for i in inbox] == ["0:1:synth_conv_01:synth_self",
                                             "0:1:synth_conv_02:synth_self"]
    assert [i["unread"] for i in inbox] == [True, False]
    assert "business-suite" in page.url
    assert page.locator("[data-e2e='dm-new-conversation-item']").count() == 0   # nothing in the page
    # the live iframe's src is RELATIVE, so `/messages` is the selector that matches it
    frame = page.frame_locator("iframe[src*='/messages']")
    assert frame.locator("[data-e2e='dm-new-conversation-item']").count() == 2  # ...all in the frame
    assert page.typed == [] and page.clicks == []


def test_read_inbox_waits_for_the_frame_instead_of_calling_it_empty() -> None:
    """A frame that is still loading must be waited for, not read as "no new DMs"."""
    page = FixturePage(_suite_docs(), frame_loads_after=2)
    inbox = _browser(page).read_inbox()
    assert len(inbox) == 2 and inbox[0]["unread"] is True
    assert page.waits >= 2


def test_read_inbox_refuses_when_the_frame_never_finishes_loading() -> None:
    page = FixturePage(_suite_docs(), frame_loads_after=999)
    with pytest.raises(Exception) as exc:
        _browser(page).read_inbox()
    assert "still loading" in str(exc.value)
    assert page.typed == []


def test_read_thread_reads_the_bubbles_inside_the_frame() -> None:
    page = FixturePage(_suite_docs())
    state = _browser(page).read_thread("synth_user_01")
    assert state.exists is True
    assert [m.kind for m in state.messages] == ["text", "text"]
    assert state.messages[0].text == "สนใจรีเบตครับ"
    assert page.typed == []


def test_send_dm_through_the_frame_refuses_while_the_frame_is_unreadable() -> None:
    """`exists is None` must never be read as "the one-shot is unspent"."""
    page = FixturePage(_suite_docs(), frame_loads_after=999)
    with pytest.raises(DmRefused) as exc:
        _browser(page).send_dm("synth_user_01", "สวัสดีครับ")
    assert exc.value.kind == "unreadable"
    assert page.typed == []


def test_live_send_types_each_line_inside_the_frame(tmp_path: Path) -> None:
    page = FixturePage(_suite_docs())
    browser = _browser(page, dry_run=False, env={"BL_DM_LIVE": "1"},
                       state_dir=_state_with_approval(page))
    result = browser.send_dm("synth_user_05", "ส่วนแรก\nบรรทัดสอง")
    assert result["status"] == "sent" and result["sent_parts"] == 2
    # one insert per line (the CTO's fix: per-key typing drops Thai marks), inside the frame
    assert page.typed == ["ส่วนแรก", "บรรทัดสอง"]
    assert page.keys == []
    assert any("Send" in click for click in page.clicks)


def test_probe_census_lists_every_frame_without_any_message_text(tmp_path: Path) -> None:
    """The CTO's one-run ask: per frame, a census of data-e2e values, and never message text."""
    page = FixturePage(_suite_docs())
    out = _browser(page, state_dir=tmp_path).probe()
    assert out["frame_ready"] is True
    assert out["sent"] == 0 and out["typed"] == 0
    # the frame that was actually driven, and what it offers
    assert out["chat_frame"] == "iframe[src*='/messages']"
    assert out["frame_row_count"] == 2
    assert out["chat_frame_census"] == {
        "dm-new-conversation-list": 1, "dm-new-conversation-item": 2,
        "dm-new-conversation-avatar": 2, "dm-new-conversation-nickname": 2,
        "dm-new-conversation-unread": 1, "conversation-more-action": 2,
    }
    chat_frames = [f for f in out["frames"] if f["is_chat_frame"]]
    assert len(chat_frames) == 1
    # the top page: its iframes named, and the Comments surface visible (recorded, not built)
    top = out["frames"][0]
    assert top["iframes"][0]["src"].startswith("/messages?allow_label=true")
    assert any("comments" in value for value in top["data_e2e"])
    # a census is attribute values and counts only: no bubble text, no handle
    blob = json.dumps(out["frames"], ensure_ascii=False)
    assert "สนใจรีเบตครับ" not in blob and "synth_user" not in blob


def test_a_response_handler_runs_only_while_a_playwright_call_pumps(tmp_path: Path) -> None:
    """The CTO's iter-3 finding, encoded: a queued response is invisible to the census until a
    Playwright call pumps, which is why `time.sleep` in a probe reads an inbox as empty."""
    page = FixturePage(_suite_docs())
    browser = _browser(page, state_dir=tmp_path)
    page.on("response", browser.network.note)          # what _attach_network() does
    page.emit_response("https://www.tiktok.com/api/im/conversation/list/", body={"conversation_list": []})
    assert browser.network.rows == []                  # nothing pumped yet: the handler has not run
    page.wait_for_timeout(1500)                        # one Playwright call = one pump
    assert [r["path"] for r in browser.network.rows] == ["/api/im/conversation/list/"]


def test_probe_records_the_chat_call_as_shape_only(tmp_path: Path) -> None:
    """The CTO's network census: path + status + method + JSON top-level keys, and never a body."""
    page = FixturePage(_suite_docs())
    page.emit_response(
        "https://www.tiktok.com/api/im/conversation/list/?cursor=0&count=20",
        body={"conversation_list": [{"conversation_id": "synth_is_not_kept"}], "cursor": 0,
              "has_more": True, "secret_value": "synth_person_name"},
    )
    page.emit_response("https://www.tiktok.com/api/im/message/send/", status=201, method="POST",
                       body={"status_code": 0, "msg": "ok"})
    page.emit_response("https://www.tiktok.com/static/app.js", body="not json at all",
                       content_type="text/javascript")            # no match: not a chat path
    page.emit_response("https://www.tiktok.com/api/im/conversation/detail/", body=_UNREADABLE)
    out = _browser(page, state_dir=tmp_path).probe()
    net = out["network"]
    assert net["matched"] == 3 and net["kept"] == 3 and net["unreadable"] == 1
    by_path = {row["path"]: row for row in net["rows"]}
    listing = by_path["/api/im/conversation/list/"]
    assert listing["status"] == 200 and listing["method"] == "GET"
    assert listing["matched_by"] == "path"
    assert listing["json_keys"] == ["conversation_list", "cursor", "has_more", "secret_value"]
    assert by_path["/api/im/message/send/"]["method"] == "POST"
    assert by_path["/api/im/conversation/detail/"]["json_keys"] == ["<unreadable>"]
    # a census is shape only: the keys are kept, no value from the body ever is
    blob = json.dumps(out, ensure_ascii=False)
    assert "synth_person_name" not in blob and "synth_is_not_kept" not in blob
    assert page.typed == [] and "Send" not in page.clicks


def test_the_census_finds_a_conversation_list_on_a_path_the_filter_misses(tmp_path: Path) -> None:
    """The first live run recorded NO `im/`- or `conversation`-path response carrying the list, so the
    census also keeps any API response whose JSON keys look like a conversation list."""
    page = FixturePage(_suite_docs())
    page.emit_response("https://www.tiktok.com/api/whatever/list/", body={"conversation_list": [],
                                                                         "has_more": False})
    page.emit_response("https://www.tiktok.com/api/whatever/other/", body={"totally": "unrelated"})
    page.emit_response("https://www.tiktok.com/tiktok/static/chunk.js", body={"conversation_list": []},
                       content_type="text/javascript")           # an asset is never peeked
    out = _browser(page, state_dir=tmp_path).probe()
    net = out["network"]
    assert net["matched"] == 1 and net["peeked"] == 2
    assert net["rows"][0]["matched_by"] == "json_keys"
    assert net["rows"][0]["path"] == "/api/whatever/list/"
    assert net["rows"][0]["json_keys"] == ["conversation_list", "has_more"]


def test_probe_reports_the_row_count_it_read_and_never_a_row_it_did_not(tmp_path: Path) -> None:
    """The number the CTO asked for: what the frame rendered, beside the census that explains it."""
    page = FixturePage(_suite_docs())
    out = _browser(page, state_dir=tmp_path).probe()
    assert out["frame_row_count"] == 2 and out["inbox_count"] == 2
    assert out["iframe_srcs"][0]["src"].startswith("/messages?allow_label=true")
    assert out["pumped_s"] >= PUMP_SLICE_S            # one slice at least, so handlers could run
    assert out["network"]["matched"] == 0             # this fixture makes no chat call
    stuck = FixturePage(_suite_docs(), frame_loads_after=999)
    stuck_out = _browser(stuck, state_dir=tmp_path).probe()
    assert stuck_out["frame_row_count"] == 0 and stuck_out["frame_ready"] is False
    assert "still loading" in stuck_out["error"]


def test_the_probe_asks_for_its_own_tab_unless_the_lock_holder_says_otherwise(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A read-only probe must not navigate the page another session is working in: by default it
    opens a fresh tab, and `--reuse-tab` (the lock holder's choice) is the only way to move one."""
    seen: list[bool] = []

    def _capture(_args: Any, _config: Any, *, dry_run: bool = False, own_tab: bool = False) -> Any:
        seen.append(own_tab)
        return _browser(FixturePage(_suite_docs()), state_dir=tmp_path)

    monkeypatch.setattr(cli, "_build_browser", _capture)
    assert cli.main(["probe", "--state-dir", str(tmp_path)]) == 0
    assert cli.main(["probe", "--reuse-tab", "--state-dir", str(tmp_path)]) == 0
    assert seen == [True, False]


def test_the_chat_frame_is_found_even_when_it_appears_after_the_first_look(tmp_path: Path) -> None:
    """Live, the iframe is created ~7 s after the redirect. A root resolved while it is still missing
    must not stick, or the driver reads the top document for the rest of the run (measured
    2026-12-17: the frame rendered 26 rows while the probe read 0 and called the root 'the page')."""
    page = FixturePage(_suite_docs(), frame_loads_after=6)
    out = _browser(page, state_dir=tmp_path).probe()
    assert out["frame_row_count"] == 2 and out["inbox_count"] == 2
    assert out["chat_frame"] == "iframe[src*='/messages']"
    assert out["frame_ready"] is True
    # each poll is one Playwright call, so the handlers ran while the frame was coming up
    assert page.waits >= 6
    assert page.typed == [] and "Send" not in page.clicks


def test_probe_reports_a_chat_frame_that_never_finished_loading(tmp_path: Path) -> None:
    page = FixturePage(_suite_docs(), frame_loads_after=999)
    out = _browser(page, state_dir=tmp_path).probe()
    assert out["frame_ready"] is False
    assert sorted(out["chat_frame_census"]) == ["inbox-icon", "search-box", "top-dm-icon"]
    assert "still loading" in out["error"]
    assert page.typed == [] and "Send" not in page.clicks


def test_send_dm_dry_run_plans_and_types_nothing(tmp_path: Path) -> None:
    page = FixturePage(_docs())
    browser = _browser(page, state_dir=tmp_path)
    result = browser.send_dm("synth_user_05", "สวัสดีครับ " + "ก" * 400)
    assert result["dry_run"] is True and result["status"] == "dry_run"
    assert [len(p) for p in result["parts"]] == [10, 300, 100]
    assert all(len(p) <= 300 for p in result["parts"])
    # it OPENED the thread to read it, and then typed nothing and never pressed send
    assert page.typed == [] and "Send" not in page.clicks


def test_send_dm_refuses_a_thread_that_already_holds_a_message() -> None:
    """The one attempt a non-follower gets must not be spent on a thread we already opened."""
    page = FixturePage(_docs())
    with pytest.raises(DmRefused) as exc:
        _browser(page, dry_run=False, env={"BL_DM_LIVE": "1"}, state_dir=_state_with_approval(page)).send_dm(
            "synth_user_03", "สวัสดีครับ")
    assert exc.value.kind == "thread_exists"
    assert page.typed == []                             # refused BEFORE the first keystroke


def _state_with_approval(_page: FixturePage) -> Path:
    state = Path("/tmp/bl-dm-test-state-approved")
    state.mkdir(parents=True, exist_ok=True)
    (state / "LIVE_APPROVED").write_text("Q-20261217-0200-abcd\n", encoding="utf-8")
    return state


def test_live_send_is_impossible_without_both_keys(tmp_path: Path) -> None:
    page = FixturePage(_docs())
    with pytest.raises(LiveGateBlocked):
        _browser(page, dry_run=False, state_dir=tmp_path, env={}).send_dm("synth_user_05", "hi")
    with pytest.raises(LiveGateBlocked):
        _browser(page, dry_run=False, state_dir=tmp_path, env={"BL_DM_LIVE": "1"}).send_dm("synth_user_05", "hi")
    assert page.typed == []


def test_live_send_types_and_sends_each_part(tmp_path: Path) -> None:
    page = FixturePage(_docs())
    state = _state_with_approval(page)
    browser = _browser(page, dry_run=False, state_dir=state, env={"BL_DM_LIVE": "1"})
    result = browser.send_dm("synth_user_05", "ส่วนแรก\nบรรทัดสอง")
    assert result["status"] == "sent" and result["sent_parts"] == 2
    assert page.typed == ["ส่วนแรก", "บรรทัดสอง"]        # one insert per line, never a bare Enter
    assert page.keys == []                 # a newline is a soft break, not a send


def test_a_send_control_that_reads_destructive_stops_the_run(tmp_path: Path) -> None:
    html = _fixture("thread_empty.html").replace('aria-label="Send"', 'aria-label="Delete"')
    page = FixturePage(_docs(**{"/messages/@synth_user_05": html}))
    browser = _browser(page, dry_run=False, state_dir=_state_with_approval(page),
                       env={"BL_DM_LIVE": "1"})
    with pytest.raises(NeverClick):
        browser.send_dm("synth_user_05", "สวัสดีครับ")
    assert "Delete" not in page.clicks


def test_probe_reads_and_sends_nothing(tmp_path: Path) -> None:
    page = FixturePage(_docs())
    out = _browser(page, state_dir=tmp_path).probe("synth_user_01")
    assert out["inbox_count"] == 2 and out["unread_count"] == 1
    assert out["thread"]["messages"][0]["text"] == "สนใจรีเบตครับ"
    assert out["typed"] == 0 and out["sent"] == 0 and out["live_gate"]["live_ready"] is False
    # reading one thread means clicking its Message control; a send is never clicked and nothing typed
    assert page.typed == [] and "Send" not in page.clicks


def test_login_wall_is_refused_not_driven() -> None:
    page = FixturePage(_docs(), signed_out=True)
    out = _browser(page).probe()
    assert "SignedOut" in out.get("error", ""), out
    assert page.typed == [] and page.clicks == []


def test_probe_exits_non_zero_when_it_could_not_read(tmp_path: Path,
                                                   capsys: pytest.CaptureFixture[str],
                                                   monkeypatch: pytest.MonkeyPatch) -> None:
    """A probe that read nothing must not exit 0, or a caller cannot tell "signed out" from "empty
    inbox". (Found by running the probe against a dead CDP port.)"""
    page = FixturePage(_docs(), signed_out=True)
    monkeypatch.setattr(cli, "_build_browser", lambda *a, **k: _browser(page, state_dir=tmp_path))
    rc = cli.main(["probe", "--state-dir", str(tmp_path)])
    out = json.loads(capsys.readouterr().out)
    assert rc == 4 and "SignedOut" in out["error"]
    assert page.typed == [] and page.clicks == []


def test_cli_probe_exits_non_zero_while_the_chat_frame_is_still_loading(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The CTO's own command must say "not read yet" with its exit code, and still print the census
    so one run is enough to see what the frame did offer."""
    page = FixturePage(_suite_docs(), frame_loads_after=999)
    monkeypatch.setattr(cli, "_build_browser", lambda *a, **k: _browser(page, state_dir=tmp_path))
    rc = cli.main(["probe", "--state-dir", str(tmp_path)])
    out = json.loads(capsys.readouterr().out)
    assert rc == 1 and out["frame_ready"] is False
    assert sorted(out["chat_frame_census"]) == ["inbox-icon", "search-box", "top-dm-icon"]
    assert any(frame["is_chat_frame"] for frame in out["frames"])
    assert page.typed == [] and "Send" not in page.clicks


def test_pace_caps_quiet_hours_and_gap(bl_config: dict[str, Any]) -> None:
    browser_247 = _browser(FixturePage(_docs()))
    night = datetime(2026, 12, 17, 2, 0, tzinfo=TH_TZ)
    day = datetime(2026, 12, 17, 9, 0, tzinfo=TH_TZ)
    # Default config is 24/7 Always-On (quiet_start == quiet_end == 00:00)
    assert not browser_247.in_quiet_hours(night) and not browser_247.in_quiet_hours(day)
    assert browser_247.check_pace(hour_count=0, day_count=0, now=night)[0] is True

    # Explicit quiet window still works when configured
    quiet_cfg = {**bl_config, "pacing": {"dm_per_hour": 3, "dm_per_day": 12, "min_gap_s": 90, "quiet_start": "00:00", "quiet_end": "07:00"}}
    browser = _browser(FixturePage(_docs()), config=quiet_cfg)
    assert browser.in_quiet_hours(night) and not browser.in_quiet_hours(day)
    assert browser.check_pace(hour_count=0, day_count=0, now=day)[0] is True
    assert browser.check_pace(hour_count=0, day_count=0, now=night)[1] == "quiet_hours"
    assert browser.check_pace(hour_count=3, day_count=3, now=day)[1] == "dm_hour_cap"
    assert browser.check_pace(hour_count=0, day_count=12, now=day)[1] == "dm_day_cap"
    recent = (day - timedelta(seconds=10)).astimezone(timezone.utc)
    assert browser.check_pace(hour_count=0, day_count=0, now=day, last_out_at=recent)[1] == "gap_not_elapsed"


# ═══════════════════════════════════════════════════════════════════════════════════════════════
# 5. CLI: offense / defense / defense-test / report
# ═══════════════════════════════════════════════════════════════════════════════════════════════
class _StubBrowser:
    """Stands in for the driver when a test only cares what the CLI does around it."""

    dry_run = False

    def __init__(self, *, pace: tuple[bool, str, float] = (True, "", 0.0),
                 result: dict[str, Any] | None = None, page: FixturePage | None = None) -> None:
        self.pace = pace
        self.sent: list[tuple[str, list[str]]] = []
        self._result = result or {"status": "sent", "parts": [], "sent_parts": 1, "dry_run": False,
                                  "handle": "x"}
        self.page = page or FixturePage(_docs())

    def close(self) -> None:
        pass

    def check_pace(self, **_: Any) -> tuple[bool, str, float]:
        return self.pace

    def send_dm(self, handle: str, text: Any) -> dict[str, Any]:
        parts = split_message(text) if isinstance(text, str) else list(text)
        self.sent.append((handle, parts))
        return {**self._result, "parts": parts, "handle": handle}


def test_cli_offense_plans_then_is_repeatable_and_never_spends_the_shot(tmp_path: Path,
                                                                      capsys: pytest.CaptureFixture[str]) -> None:
    state = tmp_path / "state"
    comment_db = _synthetic_actions_ledger(tmp_path / "comment_ledger.sqlite3")

    rc = cli.main(["offense", "--from-comment-ledger", str(comment_db), "--state-dir", str(state)])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["dry_run"] is True and out["source_shape"] == "actions"
    assert out["total_comments_read"] == 4
    assert out["keyword_matched_not_dmed"] == 1          # seen, counted, deliberately not messaged
    # synth_user_01's row has no intent anywhere in the ledger -> named, not guessed
    assert out["planned_count"] == 1
    assert out["planned"][0]["user_handle"] == "synth_user_02"
    assert out["planned"][0]["intent"] == "rebate"       # resolved from "keyword:รีเบต"
    assert out["skipped"] == [{"user_handle": "synth_user_01", "source_comment_id": "synth_cmt_9",
                               "reason": "intent_unknown",
                               "note": "the comment ledger records no intent; pass --intent <name>"}]

    # a second dry run plans exactly the same people: a dry run consumes nothing
    cli.main(["offense", "--from-comment-ledger", str(comment_db), "--state-dir", str(state)])
    again = json.loads(capsys.readouterr().out)
    assert again["planned_count"] == 1

    # --intent fills the gap the ledger leaves, and the replier's own draft is reused verbatim
    cli.main(["offense", "--from-comment-ledger", str(comment_db), "--state-dir", str(state),
              "--intent", "rebate"])
    forced = json.loads(capsys.readouterr().out)
    assert forced["planned_count"] == 2
    by_handle = {p["user_handle"]: p for p in forced["planned"]}
    assert by_handle["synth_user_01"]["text_source"] == "comment_ledger_draft"
    assert "รีเบต" in by_handle["synth_user_01"]["first_message_text"]
    assert by_handle["synth_user_02"]["text_source"] == "config"


def test_cli_offense_live_sends_once_then_skips(tmp_path: Path,
                                               capsys: pytest.CaptureFixture[str],
                                               monkeypatch: pytest.MonkeyPatch) -> None:
    state = tmp_path / "state"
    state.mkdir()
    (state / "LIVE_APPROVED").write_text("Q-20261217-0200-abcd\n", encoding="utf-8")
    monkeypatch.setenv("BL_DM_LIVE", "1")
    comment_db = _synthetic_actions_ledger(tmp_path / "comment_ledger.sqlite3")
    stub = _StubBrowser()
    monkeypatch.setattr(cli, "_build_browser", lambda *a, **k: stub)

    rc = cli.main(["offense", "--from-comment-ledger", str(comment_db), "--state-dir", str(state),
                   "--intent", "rebate", "--live"])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["planned_count"] == 2 and stub.sent[0][0] == "synth_user_01"

    # the second live run must not message anyone again
    cli.main(["offense", "--from-comment-ledger", str(comment_db), "--state-dir", str(state),
              "--intent", "rebate", "--live"])
    second = json.loads(capsys.readouterr().out)
    assert second["planned_count"] == 0
    assert {s["reason"] for s in second["skipped"]} == {"already_dm_sent"}
    assert len(stub.sent) == 2


def test_cli_offense_live_refused_without_the_gate(tmp_path: Path,
                                                  capsys: pytest.CaptureFixture[str]) -> None:
    state = tmp_path / "state"
    state.mkdir()
    comment_db = _synthetic_actions_ledger(tmp_path / "comment_ledger.sqlite3")
    rc = cli.main(["offense", "--from-comment-ledger", str(comment_db), "--state-dir", str(state),
                   "--live"])
    assert rc == 5
    assert "live refused" in json.loads(capsys.readouterr().out)["error"]


def test_cli_offense_stops_when_pacing_says_no(tmp_path: Path,
                                              capsys: pytest.CaptureFixture[str],
                                              monkeypatch: pytest.MonkeyPatch) -> None:
    state = tmp_path / "state"
    state.mkdir()
    (state / "LIVE_APPROVED").write_text("Q-20261217-0200-abcd\n", encoding="utf-8")
    monkeypatch.setenv("BL_DM_LIVE", "1")
    comment_db = _synthetic_actions_ledger(tmp_path / "comment_ledger.sqlite3")
    stub = _StubBrowser(pace=(False, "quiet_hours", 3600.0))
    monkeypatch.setattr(cli, "_build_browser", lambda *a, **k: stub)

    rc = cli.main(["offense", "--from-comment-ledger", str(comment_db), "--state-dir", str(state),
                   "--intent", "rebate", "--live"])
    out = json.loads(capsys.readouterr().out)
    assert rc == 6 and out["stopped_reason"] == "quiet_hours"
    assert out["planned_count"] == 0 and stub.sent == []
    assert out["skipped"][0]["reason"] == "paced:quiet_hours"


def test_cli_defense_answers_escalates_or_leaves(tmp_path: Path,
                                                capsys: pytest.CaptureFixture[str]) -> None:
    state = tmp_path / "state"
    state.mkdir()
    (state / "private.yaml").write_text(
        yaml.safe_dump({"xm_code": "SYNTH_XM_777",
                        "exness_link": "https://example.invalid/exness-change"}), encoding="utf-8")
    page = FixturePage(_docs())
    browser = _browser(page, state_dir=state)

    out = cli.run_defense(["synth_user_01"], ledger=DMLedger(state), config=load_config(),
                          browser=browser, private_vars=load_private_vars(state), live=False)
    first = out["handled"][0]
    assert first["action"] == "would_reply" and first["intent"] == "rebate"
    assert first["broker"] == "exness" and first["reply_kind"] == "closing"
    assert "https://example.invalid/exness-change" in first["first_message_text"]
    assert page.typed == []                       # dry run: the reply is planned, never typed

    media = cli.run_defense(["synth_user_02"], ledger=DMLedger(state), config=load_config(),
                            browser=browser, private_vars={}, live=False)
    assert media["handled"][0]["action"] == "needs_human"
    assert media["handled"][0]["reason"] == "image"

    report = DMLedger(state).build_report()
    assert report["summary"]["needs_human_count"] == 1
    assert report["needs_human"][0]["reason"] == "image"


def test_needs_human_rules(bl_config: dict[str, Any]) -> None:
    assert cli.needs_human_reason("", bl_config) == "no_text"
    assert cli.needs_human_reason("สวัสดีครับ", bl_config, has_media=True) == "image"
    assert cli.needs_human_reason("วันนี้อากาศดีครับ", bl_config) == "no_intent"
    assert cli.needs_human_reason("อยากรีเบตแล้วก็เปิดพอร์ตใหม่", bl_config) == \
        "intent_conflict:rebate,open_account"
    assert cli.needs_human_reason("สนใจรีเบตครับ exness", bl_config) == ""


def test_cli_defense_test_and_report(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    state = tmp_path / "state"
    state.mkdir()
    (state / "private.yaml").write_text(yaml.safe_dump({"xm_code": "SYNTH_XM_777"}), encoding="utf-8")

    assert cli.main(["defense-test", "สนใจรีเบต xm ครับ", "--state-dir", str(state)]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["match"]["intent"] == "rebate" and out["broker"] == "xm"
    assert out["is_closing"] is True and "SYNTH_XM_777" in out["reply_text"]

    assert cli.main(["defense-test", "อยากรีเบตและเปิดพอร์ต", "--state-dir", str(state)]) == 0
    clash = json.loads(capsys.readouterr().out)
    assert clash["needs_human"].startswith("intent_conflict")

    assert cli.main(["report", "--state-dir", str(state)]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["summary"]["total_conversations"] == 0
    assert report["needs_human"] == []


def test_cli_defense_test_inbox_reads_the_rows_and_sends_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The CTO's iter-3 ask: `defense-test` reads the live rows it can now see, still sending nothing.

    It matches on the row's PREVIEW — the thread is never opened, because opening one marks its
    messages read on the account — and it must not print the private code it would fill at send time.
    """
    state = tmp_path / "state"
    state.mkdir()
    (state / "private.yaml").write_text(yaml.safe_dump({"xm_code": "SYNTH_XM_777"}), encoding="utf-8")
    page = FixturePage(_suite_docs())
    monkeypatch.setattr(cli, "_build_browser",
                        lambda *a, **k: _browser(page, state_dir=state))
    assert cli.main(["defense-test", "--inbox", "--limit", "5", "--state-dir", str(state)]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["source"] == "live_inbox_rows" and out["match_is_preview"] is True
    assert out["row_count"] == 2 and out["unread_count"] == 1
    assert out["sent"] == 0 and out["typed"] == 0
    first = out["rows"][0]
    assert first["conv_id"] == "0:1:synth_conv_01:synth_self" and first["unread"] is True
    assert first["preview_chars"] == len("สนใจรีเบตครับ")
    assert first["match"]["intent"] == "rebate"
    # the private partner code is NOT printed by a diagnostic: the placeholder stays
    assert "SYNTH_XM_777" not in json.dumps(out, ensure_ascii=False)
    # a probe opens its own tab and touches nothing on the page
    assert page.typed == [] and "Send" not in page.clicks


def test_cli_report_lists_every_stage_so_nobody_is_dropped(tmp_path: Path,
                                                          capsys: pytest.CaptureFixture[str]) -> None:
    state = tmp_path / "state"
    with DMLedger(state) as ledger:
        ledger.upsert_conversation("synth_user_20", intent="rebate", stage="commented")
        conv = ledger.upsert_conversation("synth_user_21", intent="rebate", stage="dm_first_sent")
        ledger.record_message(conversation_id=conv["id"], user_handle="synth_user_21", direction="out",
                              mode="offense", first_message=True, intent="rebate",
                              text="[DRAFT] สวัสดีครับ", status="sent")
        ledger.upsert_conversation("synth_user_22", intent="rebate", stage="closing_sent")
    assert cli.main(["report", "--state-dir", str(state)]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["summary"]["by_stage"]["commented"] == 1
    assert report["summary"]["by_stage"]["dm_first_sent"] == 1
    assert report["summary"]["total_first_messages"] == 1
    assert [c["user_handle"] for c in report["conversations"]] == \
        ["synth_user_22", "synth_user_21", "synth_user_20"]
    assert [c["user_handle"] for c in report["open_no_reply"]] == ["synth_user_21", "synth_user_20"]


# ═══════════════════════════════════════════════════════════════════════════════════════════════
# 5b. Iteration 4: home_lock on live reads, row-click by data-conv-id, defense-test --inbox --out
# ═══════════════════════════════════════════════════════════════════════════════════════════════
def _suite_conv_page() -> FixturePage:
    return FixturePage(
        _suite_docs(),
        conv_fixtures={
            "0:1:synth_conv_02:synth_self": "chat_opened.html",
            "0:1:synth_conv_01:synth_self": "chat_opened_image.html",
        },
    )


def _install_fake_playwright(monkeypatch: pytest.MonkeyPatch, page: FixturePage,
                             events: list[str], *, fail_connect: bool = False) -> None:
    import sys
    import types

    class _FakeCtx:
        pages = [page]

        def new_page(self) -> FixturePage:
            return page

    class _FakeBrowser:
        contexts = [_FakeCtx()]

    class _FakeChromium:
        def connect_over_cdp(self, url: str, **kwargs: Any) -> _FakeBrowser:
            events.append(f"cdp:{url}")
            if fail_connect:
                raise RuntimeError("cdp connect failed")
            return _FakeBrowser()

    class _FakePW:
        chromium = _FakeChromium()

        def stop(self) -> None:
            events.append("pw_stop")

    class _FakeStarter:
        def start(self) -> _FakePW:
            return _FakePW()

    fake_sync_api = types.SimpleNamespace(sync_playwright=lambda: _FakeStarter())
    fake_pkg = types.SimpleNamespace(sync_api=fake_sync_api)
    monkeypatch.setitem(sys.modules, "playwright", fake_pkg)
    monkeypatch.setitem(sys.modules, "playwright.sync_api", fake_sync_api)


def test_live_read_acquires_home_lock_and_releases_in_finally(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every live read takes `home:contabo:9282` first and releases it in `finally`."""
    events: list[str] = []
    page = _suite_conv_page()
    _install_fake_playwright(monkeypatch, page, events)

    def _acq(key: str, owner: str | None = None, ttl: int = 1800, purpose: str = "",
             wait_s: float = 0) -> dict[str, Any]:
        events.append(f"acquire:{key}")
        return {"key": key, "owner": owner or "test"}

    def _rel(key: str, owner: str | None = None) -> bool:
        events.append(f"release:{key}")
        return True

    monkeypatch.setattr(home_lock, "acquire", _acq)
    monkeypatch.setattr(home_lock, "release", _rel)

    with BlDmBrowser(state_dir=tmp_path, own_tab=True, pace=0.0) as browser:
        out = browser.probe()
    assert out["inbox_count"] == 2
    assert events[0] == f"acquire:{DEFAULT_HOME_LOCK_KEY}"
    assert events[1] == "cdp:http://127.0.0.1:9282"
    assert events[-1] == f"release:{DEFAULT_HOME_LOCK_KEY}"


def test_live_read_releases_home_lock_in_finally_on_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """If CDP connect or the read itself fails, the home lock is still released."""
    events: list[str] = []
    page = _suite_conv_page()
    _install_fake_playwright(monkeypatch, page, events, fail_connect=True)
    monkeypatch.setattr(home_lock, "acquire", lambda key, **k: events.append(f"acquire:{key}") or {})
    monkeypatch.setattr(home_lock, "release", lambda key, **k: events.append(f"release:{key}") or True)

    with BlDmBrowser(state_dir=tmp_path, own_tab=True, pace=0.0) as browser:
        out = browser.probe()
    assert "cdp connect failed" in out["error"]
    assert events[0] == f"acquire:{DEFAULT_HOME_LOCK_KEY}"
    assert "cdp:http://127.0.0.1:9282" in events
    assert events[-2:] == [
        "pw_stop",
        f"release:{DEFAULT_HOME_LOCK_KEY}",
    ]


def test_live_read_refuses_when_home_lock_is_held(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """When another owner (e.g. comment replier) holds home:contabo:9282, CDP is never touched."""
    events: list[str] = []
    page = _suite_conv_page()
    _install_fake_playwright(monkeypatch, page, events)

    def _held(key: str, **_: Any) -> dict[str, Any]:
        raise home_lock.HomeLockHeld(key, {"owner": "bl-comment-replier", "expiresAt": "2026-12-17T09:00:00Z"})

    monkeypatch.setattr(home_lock, "acquire", _held)
    rc = cli.main(["probe", "--state-dir", str(tmp_path)])
    out = json.loads(capsys.readouterr().out)
    assert rc == EXIT_LOCK_HELD
    assert "HomeLockHeld" in out["error"]
    assert events == []                 # never touched CDP


def test_row_click_by_conv_id_opens_read_chat_reads_messages_handle_and_goes_back(
    tmp_path: Path,
) -> None:
    """Clicking a read row by data-conv-id opens it, reads (side, text, time, has_image), extracts
    the peer handle from the chat header profile link, goes back, and never types or sends."""
    page = _suite_conv_page()
    browser = _browser(page, state_dir=tmp_path)
    state = browser.read_conversation("0:1:synth_conv_02:synth_self")

    assert state.exists is True
    assert state.conv_id == "0:1:synth_conv_02:synth_self"
    assert state.handle == "synth_peer_02"
    assert state.went_back is True
    assert page.opened_conv_ids == ["0:1:synth_conv_02:synth_self"]
    assert page.back_clicks == 1
    assert len(state.messages) == 3
    assert [(m.side, m.direction, m.text, m.time, m.has_image) for m in state.messages] == [
        ("peer", "in", "สวัสดีครับ อยากถามเรื่องรีเบต", "09:00", False),
        ("self", "out", "สวัสดีครับ ใช้โบรกไหนอยู่ครับ", "09:01", False),
        ("peer", "in", "ใช้ xm อยู่ครับ ขอวิธีเปิดบัญชีเพิ่มเติมหน่อย", "09:02", False),
    ]
    # avatar <img> inside peer bubbles is NOT misclassified as a message image
    assert state.has_media is False
    assert state.last_peer_message is not None
    assert state.last_peer_message.text == "ใช้ xm อยู่ครับ ขอวิธีเปิดบัญชีเพิ่มเติมหน่อย"
    # never typed in composer, never sent
    assert page.typed == [] and "Send" not in page.clicks


def test_row_click_refuses_unread_row_by_default_without_clicking(tmp_path: Path) -> None:
    """Opening a chat marks it read: unread rows are refused by default before any click."""
    page = _suite_conv_page()
    browser = _browser(page, state_dir=tmp_path)
    with pytest.raises(DmRefused) as exc:
        browser.read_conversation("0:1:synth_conv_01:synth_self")
    assert exc.value.kind == "unread_refused"
    assert page.opened_conv_ids == []
    assert page.clicks == []
    assert page.typed == []


def test_row_click_image_message_detected_when_allow_unread_is_explicit(tmp_path: Path) -> None:
    """When allow_unread=True is passed explicitly, an image bubble is reported with has_image=True."""
    page = _suite_conv_page()
    browser = _browser(page, state_dir=tmp_path)
    state = browser.read_conversation("0:1:synth_conv_01:synth_self", allow_unread=True)
    assert state.exists is True
    assert state.handle == "synth_peer_01"
    assert state.went_back is True
    assert len(state.messages) == 1
    msg = state.messages[0]
    assert msg.side == "peer" and msg.kind == "image" and msg.has_image is True and msg.time == "10:24"
    assert msg.text == ""
    assert state.has_media is True
    assert page.typed == [] and "Send" not in page.clicks


def test_bubble_with_image_and_text_never_drops_text() -> None:
    """A bubble holding both a non-avatar image and text keeps both `has_image=True` and `text`."""
    from tools.bl_dm.browser import _read_bubbles

    html = (
        "<html><body><div data-e2e='dm-new-message-list'>"
        "<div data-e2e='dm-new-message-item' class='DivMessageItem'>"
        "<div data-e2e='dm-new-message-avatar' class='DivAvatar'>"
        "<img src='https://example.invalid/synth_avatar_03.png' alt=''>"
        "</div>"
        "<div class='DivMessageBody'>"
        "<img src='https://example.invalid/synth_slip_03.jpg' class='ImgMessagePhoto' alt=''>"
        "<p data-e2e='dm-new-message-text' class='PMessageText'>ส่งรูปให้ดูครับ</p>"
        "<span data-e2e='dm-new-message-time' class='SpanMessageTime'>11:05</span>"
        "</div></div></div></body></html>"
    )
    page = FixturePage({"/messages": html})
    page.goto("https://www.tiktok.com/messages")
    messages, err = _read_bubbles(page)
    assert err == ""
    assert len(messages) == 1
    msg = messages[0]
    assert msg.side == "peer" and msg.kind == "image" and msg.has_image is True
    assert msg.text == "ส่งรูปให้ดูครับ"
    assert msg.time == "11:05"


def test_cli_probe_conv_id_opens_read_chat_writes_out_and_refuses_unread(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """`probe --conv-id <read> --out <path>` writes full data ONLY to --out; unread is refused."""
    out_file = tmp_path / "work" / "probe_conv.json"
    page = _suite_conv_page()
    monkeypatch.setattr(cli, "_build_browser", lambda *a, **k: _browser(page, state_dir=tmp_path))

    rc = cli.main([
        "probe", "--conv-id", "0:1:synth_conv_02:synth_self",
        "--out", str(out_file), "--state-dir", str(tmp_path),
    ])
    stdout_text = capsys.readouterr().out
    assert rc == 0
    summary = json.loads(stdout_text)
    assert summary["conversation_opened"] is True and summary["typed"] == 0 and summary["sent"] == 0
    # stdout summary does not leak handles or messages
    assert "synth_peer_02" not in stdout_text and "เปิดบัญชี" not in stdout_text
    saved = json.loads(out_file.read_text(encoding="utf-8"))
    assert saved["conversation"]["peer_handle"] == "synth_peer_02"
    assert len(saved["conversation"]["messages"]) == 3
    assert saved["conversation"]["went_back"] is True
    assert page.typed == [] and "Send" not in page.clicks

    # unread row is refused by default
    unread_page = _suite_conv_page()
    monkeypatch.setattr(cli, "_build_browser", lambda *a, **k: _browser(unread_page, state_dir=tmp_path))
    rc_unread = cli.main(["probe", "--conv-id", "0:1:synth_conv_01:synth_self", "--state-dir", str(tmp_path)])
    err_out = json.loads(capsys.readouterr().out)
    assert rc_unread == 1 and "unread_refused" in err_out["error"]
    assert unread_page.opened_conv_ids == [] and unread_page.typed == []


def test_cli_defense_test_inbox_conv_id_classifies_last_peer_message_and_writes_out(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """`defense-test --inbox --conv-id <id> --out <path>` classifies from the last peer message,
    writes the template draft reply into --out JSON, keeps placeholders intact, and sends nothing."""
    state = tmp_path / "state"
    state.mkdir()
    (state / "private.yaml").write_text(yaml.safe_dump({"xm_code": "SYNTH_XM_777"}), encoding="utf-8")
    out_file = tmp_path / "work" / "defense_report.json"
    page = _suite_conv_page()
    monkeypatch.setattr(cli, "_build_browser", lambda *a, **k: _browser(page, state_dir=state))

    rc = cli.main([
        "defense-test", "--inbox", "--conv-id", "0:1:synth_conv_02:synth_self",
        "--out", str(out_file), "--state-dir", str(state),
    ])
    stdout_text = capsys.readouterr().out
    assert rc == 0
    summary = json.loads(stdout_text)
    assert summary["out_path"] == str(out_file.resolve())
    assert summary["sent"] == 0 and summary["typed"] == 0
    # real names/handles/messages go ONLY to --out, never stdout
    assert "synth_peer_02" not in stdout_text and "Synth User Two" not in stdout_text

    report = json.loads(out_file.read_text(encoding="utf-8"))
    assert report["sent"] == 0 and report["typed"] == 0 and report["opened_count"] == 1
    row = report["rows"][0]
    assert row["peer_handle"] == "synth_peer_02"
    assert row["match"]["intent"] == "open_account"
    assert row["broker"] == "xm"
    assert row["reply_kind"] == "closing"
    assert "[DRAFT]" not in row["draft_reply"] and "{xm_code}" in row["draft_reply"]
    assert "SYNTH_XM_777" not in out_file.read_text(encoding="utf-8")
    assert page.typed == [] and "Send" not in page.clicks


def test_cli_defense_test_inbox_open_read_opens_read_and_refuses_unread(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """`defense-test --inbox --open-read --out <path>` opens read rows, refuses unread rows,
    and writes per-row draft replies into --out."""
    out_file = tmp_path / "work" / "defense_open_read.json"
    page = _suite_conv_page()
    monkeypatch.setattr(cli, "_build_browser", lambda *a, **k: _browser(page, state_dir=tmp_path))

    rc = cli.main([
        "defense-test", "--inbox", "--open-read", "--limit", "5",
        "--out", str(out_file), "--state-dir", str(tmp_path),
    ])
    assert rc == 0
    capsys.readouterr()
    report = json.loads(out_file.read_text(encoding="utf-8"))
    assert report["row_count"] == 2 and report["opened_count"] == 1
    by_id = {r["conv_id"]: r for r in report["rows"]}
    # unread row was NOT opened
    assert by_id["0:1:synth_conv_01:synth_self"]["opened"] is False
    assert by_id["0:1:synth_conv_01:synth_self"]["skipped_reason"] == "unread_refused"
    # read row WAS opened, classified from last peer message, and returned to inbox
    opened = by_id["0:1:synth_conv_02:synth_self"]
    assert opened["opened"] is True and opened["went_back"] is True
    assert opened["peer_handle"] == "synth_peer_02"
    assert opened["match"]["intent"] == "open_account"
    assert "[DRAFT]" not in opened["draft_reply"] and "{xm_code}" in opened["draft_reply"]
    assert page.opened_conv_ids == ["0:1:synth_conv_02:synth_self"]
    assert page.typed == [] and "Send" not in page.clicks


def test_cli_out_refuses_any_path_inside_the_repo(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Real names/handles/messages must never be written into the repository."""
    bad_path = REPO_ROOT / "tmp_bl_dm_leak.json"
    rc1 = cli.main(["defense-test", "--inbox", "--out", str(bad_path), "--state-dir", str(tmp_path)])
    err1 = json.loads(capsys.readouterr().out)
    assert rc1 == 1 and "inside the repository" in err1["error"]
    assert not bad_path.exists()

    rc2 = cli.main(["probe", "--out", str(bad_path), "--state-dir", str(tmp_path)])
    err2 = json.loads(capsys.readouterr().out)
    assert rc2 == 1 and "inside the repository" in err2["error"]
    assert not bad_path.exists()


def test_cli_defense_test_inbox_waits_for_late_mounting_chat_frame_and_keeps_unread_refusal(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """CTO iter 6 regression: live, the chat iframe does not exist yet right after the redirect
    (~7 s mount + load). This test FAILS (row_count=0) if `defense-test --inbox` skips the pumped
    frame wait that `probe` uses, and verifies unread rows are still refused."""
    out_file = tmp_path / "work" / "defense_late_frame.json"
    page = FixturePage(
        _suite_docs(),
        frame_mounts_after=4,
        frame_loads_after=2,
        conv_fixtures={
            "0:1:synth_conv_02:synth_self": "chat_opened.html",
            "0:1:synth_conv_01:synth_self": "chat_opened_image.html",
        },
    )
    monkeypatch.setattr(cli, "_build_browser", lambda *a, **k: _browser(page, state_dir=tmp_path))

    rc = cli.main([
        "defense-test", "--inbox", "--open-read", "--limit", "30",
        "--out", str(out_file), "--state-dir", str(tmp_path),
    ])
    assert rc == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary["row_count"] == 2 and summary["opened_count"] == 1 and summary["unread_count"] == 1
    assert page.waits >= 6                     # pumped past both iframe mount (4) and frame load (2)

    report = json.loads(out_file.read_text(encoding="utf-8"))
    assert report["row_count"] == 2 and report["opened_count"] == 1
    by_id = {r["conv_id"]: r for r in report["rows"]}
    # unread refusal preserved
    assert by_id["0:1:synth_conv_01:synth_self"]["opened"] is False
    assert by_id["0:1:synth_conv_01:synth_self"]["skipped_reason"] == "unread_refused"
    # read row opened, classified, and returned to inbox
    opened = by_id["0:1:synth_conv_02:synth_self"]
    assert opened["opened"] is True and opened["went_back"] is True
    assert opened["peer_handle"] == "synth_peer_02"
    assert opened["match"]["intent"] == "open_account"
    assert "[DRAFT]" not in opened["draft_reply"] and "{xm_code}" in opened["draft_reply"]
    assert page.opened_conv_ids == ["0:1:synth_conv_02:synth_self"]
    assert page.typed == [] and "Send" not in page.clicks


def test_probe_and_defense_test_inbox_share_one_open_inbox_path(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Both `probe` and `defense-test --inbox` must go through ONE function (`BlDmBrowser.open_inbox`)."""
    calls: list[str] = []
    real_open = BlDmBrowser.open_inbox

    def _spy(self: BlDmBrowser) -> float:
        calls.append("open_inbox")
        return real_open(self)

    monkeypatch.setattr(BlDmBrowser, "open_inbox", _spy)

    probe_page = FixturePage(_suite_docs(), frame_mounts_after=3)
    monkeypatch.setattr(cli, "_build_browser", lambda *a, **k: _browser(probe_page, state_dir=tmp_path))
    assert cli.main(["probe", "--state-dir", str(tmp_path)]) == 0
    probe_out = json.loads(capsys.readouterr().out)
    assert probe_out["inbox_count"] == 2

    def_page = FixturePage(_suite_docs(), frame_mounts_after=3)
    monkeypatch.setattr(cli, "_build_browser", lambda *a, **k: _browser(def_page, state_dir=tmp_path))
    assert cli.main(["defense-test", "--inbox", "--limit", "30", "--state-dir", str(tmp_path)]) == 0
    def_out = json.loads(capsys.readouterr().out)
    assert def_out["row_count"] == 2
    assert calls == ["open_inbox", "open_inbox"]
    assert probe_page.typed == [] and def_page.typed == []


def test_click_ladder_falls_back_from_nickname_timeout_to_dispatch_click(tmp_path: Path) -> None:
    """CTO iter 7: when clicking the row's nickname times out, the click ladder falls back to
    `dispatch_event('click')`, confirms the chat rendered, and records `click_rung='dispatch_click'`."""
    page = FixturePage(
        _suite_docs(),
        conv_fixtures={"0:1:synth_conv_02:synth_self": "chat_opened.html"},
        row_click_rules={
            "0:1:synth_conv_02:synth_self": {
                "nickname_click": "timeout",
                "dispatch_click": "ok",
            }
        },
    )
    browser = _browser(page, state_dir=tmp_path)
    state = browser.read_conversation("0:1:synth_conv_02:synth_self")

    assert state.exists is True
    assert state.handle == "synth_peer_02"
    assert state.click_rung == "dispatch_click"
    assert state.to_dict()["click_rung"] == "dispatch_click"
    assert state.went_back is True
    assert len(page.scrolled) >= 1
    assert any(ev == "click" for ev, _ in page.dispatched)
    assert page.typed == [] and "Send" not in page.clicks


def test_click_ladder_falls_back_to_keyboard_enter_when_clicks_do_not_render(tmp_path: Path) -> None:
    """CTO iter 7: when both `nickname_click` and `dispatch_click` are swallowed without rendering
    the chat header/message list, the ladder focuses the `tabindex=0` row and presses Enter."""
    page = FixturePage(
        _suite_docs(),
        conv_fixtures={"0:1:synth_conv_02:synth_self": "chat_opened.html"},
        row_click_rules={
            "0:1:synth_conv_02:synth_self": {
                "nickname_click": "noop",
                "dispatch_click": "noop",
                "keyboard_enter": "ok",
            }
        },
    )
    browser = _browser(page, state_dir=tmp_path)
    state = browser.read_conversation("0:1:synth_conv_02:synth_self")

    assert state.exists is True
    assert state.handle == "synth_peer_02"
    assert state.click_rung == "keyboard_enter"
    assert state.went_back is True
    assert len(page.focused) >= 1
    assert "Enter" in page.keys
    assert page.typed == [] and "Send" not in page.clicks


def test_click_ladder_raises_step_failed_when_every_rung_fails(tmp_path: Path) -> None:
    """When every rung either times out or fails to render the chat, `StepFailed` names each rung."""
    page = FixturePage(
        _suite_docs(),
        conv_fixtures={"0:1:synth_conv_02:synth_self": "chat_opened.html"},
        row_click_rules={
            "0:1:synth_conv_02:synth_self": {
                "nickname_click": "timeout",
                "dispatch_click": "noop",
                "keyboard_enter": "noop",
            }
        },
    )
    browser = _browser(page, state_dir=tmp_path)
    with pytest.raises(StepFailed) as exc:
        browser.read_conversation("0:1:synth_conv_02:synth_self")
    msg = str(exc.value)
    assert "nickname_click:TimeoutError" in msg
    assert "dispatch_click:not_rendered" in msg
    assert "keyboard_enter:not_rendered" in msg
    assert page.typed == []


def test_cli_defense_test_inbox_open_read_records_open_failed_and_continues(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """CTO iter 7: a failed open of one row must NOT abort `defense-test --inbox --open-read` —
    it records `open_failed` for that row and continues to open and classify the remaining rows,
    recording which `click_rung` worked in the report JSON."""
    three_row_inbox = (
        "<!doctype html><html lang='th'><body>"
        "<div data-e2e='dm-new-conversation-list' class='DivConversationList'>"
        "  <div data-e2e='dm-new-conversation-item' data-conv-id='0:1:synth_conv_01:synth_self' aria-selected='false' tabindex='0'>"
        "    <p data-e2e='dm-new-conversation-nickname'>Synth User One</p>"
        "    <p class='SpanInfoExtract'>สนใจรีเบตครับ</p>"
        "    <div data-e2e='dm-new-conversation-unread'>2</div>"
        "  </div>"
        "  <div data-e2e='dm-new-conversation-item' data-conv-id='0:1:synth_conv_02:synth_self' aria-selected='false' tabindex='0'>"
        "    <p data-e2e='dm-new-conversation-nickname'>Synth User Two</p>"
        "    <p class='SpanInfoExtract'>ขอบคุณครับ</p>"
        "  </div>"
        "  <div data-e2e='dm-new-conversation-item' data-conv-id='0:1:synth_conv_03:synth_self' aria-selected='false' tabindex='0'>"
        "    <p data-e2e='dm-new-conversation-nickname'>Synth User Three</p>"
        "    <p class='SpanInfoExtract'>สอบถามหน่อยครับ</p>"
        "  </div>"
        "</div></body></html>"
    )
    conv_03_opened = (
        "<!doctype html><html lang='th'><body>"
        "<div data-e2e='dm-new-chatbox' class='DivChatBox'>"
        "  <div data-e2e='dm-new-chatbox-header' class='DivChatHeader'>"
        "    <button data-e2e='dm-new-chatbox-back' aria-label='Back'>Back</button>"
        "    <a href='https://www.tiktok.com/@synth_peer_03'><span data-e2e='dm-new-chatbox-nickname'>Synth User Three</span></a>"
        "  </div>"
        "  <div data-e2e='dm-new-message-list' class='DivMessageList'>"
        "    <div data-e2e='dm-new-message-item' class='DivMessageItem'>"
        "      <p data-e2e='dm-new-message-text'>อยากถามเรื่องรีเบตครับ</p>"
        "      <span data-e2e='dm-new-message-time'>11:10</span>"
        "    </div>"
        "  </div>"
        "</div></body></html>"
    )
    suite_page = (
        "<!doctype html><html><body>"
        "<iframe src='/messages?allow_label=true&amp;lang=en&amp;scene=business' data-fixture='inbox_3.html'></iframe>"
        "</body></html>"
    )
    out_file = tmp_path / "work" / "defense_open_failed_continue.json"
    docs = _suite_docs(**{
        "business-suite/messages": suite_page,
        "inbox_3.html": three_row_inbox,
        "chat_03.html": conv_03_opened,
    })
    page = FixturePage(
        docs,
        conv_fixtures={
            "0:1:synth_conv_02:synth_self": "chat_opened.html",
            "0:1:synth_conv_03:synth_self": "chat_03.html",
        },
        row_click_rules={
            "0:1:synth_conv_02:synth_self": {
                "nickname_click": "timeout",
                "dispatch_click": "timeout",
                "keyboard_enter": "noop",
            },
            "0:1:synth_conv_03:synth_self": {
                "nickname_click": "timeout",
                "dispatch_click": "ok",
            },
        },
    )
    monkeypatch.setattr(cli, "_build_browser", lambda *a, **k: _browser(page, state_dir=tmp_path))

    rc = cli.main([
        "defense-test", "--inbox", "--open-read", "--limit", "10",
        "--out", str(out_file), "--state-dir", str(tmp_path),
    ])
    assert rc == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary["row_count"] == 3
    assert summary["opened_count"] == 1
    assert summary["open_failed_count"] == 1
    assert summary["unread_count"] == 1
    assert summary["sent"] == 0 and summary["typed"] == 0

    report = json.loads(out_file.read_text(encoding="utf-8"))
    assert report["open_failed_count"] == 1
    by_id = {r["conv_id"]: r for r in report["rows"]}

    # Row 0: unread still refused
    assert by_id["0:1:synth_conv_01:synth_self"]["opened"] is False
    assert by_id["0:1:synth_conv_01:synth_self"]["open_failed"] is False
    assert by_id["0:1:synth_conv_01:synth_self"]["skipped_reason"] == "unread_refused"

    # Row 1: failed open recorded without aborting the run
    failed = by_id["0:1:synth_conv_02:synth_self"]
    assert failed["opened"] is False
    assert failed["open_failed"] is True
    assert failed["skipped_reason"] == "open_failed"
    assert failed["click_rung"] == ""
    assert "StepFailed" in failed["open_error"]

    # Row 2: run continued, opened via dispatch_click rung, classified from last peer message
    opened = by_id["0:1:synth_conv_03:synth_self"]
    assert opened["opened"] is True
    assert opened["open_failed"] is False
    assert opened["click_rung"] == "dispatch_click"
    assert opened["peer_handle"] == "synth_peer_03"
    assert opened["match"]["intent"] == "rebate"
    assert "[DRAFT]" not in opened["draft_reply"] and "รีเบต" in opened["draft_reply"]
    assert page.typed == [] and "Send" not in page.clicks


# ═══════════════════════════════════════════════════════════════════════════════════════════════
# 6. The rules this task is judged on
# ═══════════════════════════════════════════════════════════════════════════════════════════════
def test_the_refunded_vendor_client_is_gone_and_nothing_references_it() -> None:
    """CEO Q-20261216-1544-4588: BL stays a personal account and the bot plan was refunded, so the
    vendor OAuth client and its webhook handler are deleted, not left dormant."""
    vendor = "send" + "pulse"                # built from pieces: this test must not match itself
    assert not (REPO_ROOT / "tools" / "bl_dm" / f"{vendor}.py").exists()
    assert not (REPO_ROOT / "tools" / "bl_dm" / "webhook.py").exists()
    for path in (REPO_ROOT / "tools" / "bl_dm").glob("*.py"):
        assert vendor not in path.read_text(encoding="utf-8").lower(), path


def test_no_real_handles_or_secrets_in_the_repo_files() -> None:
    """Fixtures and tests are synthetic: every handle starts with `synth`, and nothing here carries
    a credential. Built needles, so the check cannot satisfy itself."""
    vendor = "send" + "pulse"
    real = "@" + "real"
    credential = "CLIENT" + "_SECRET"
    secretish = re.compile(r"(" + vendor.upper() + "|" + credential +
                           r"|api[_-]?key\s*=\s*['\"][A-Za-z0-9]{16,})", re.I)
    checked = [REPO_ROOT / "tests" / "test_bl_dm.py"] + \
              list((REPO_ROOT / "tests" / "fixtures" / "bl_dm").glob("*.html"))
    for path in checked:
        text = path.read_text(encoding="utf-8")
        assert vendor not in text.lower() and real not in text, path
        assert not secretish.search(text), path
    for fixture in (REPO_ROOT / "tests" / "fixtures" / "bl_dm").glob("*.html"):
        for handle in re.findall(r"@([A-Za-z0-9._]+)", fixture.read_text(encoding="utf-8")):
            assert handle.startswith("synth"), handle


def test_ledger_default_state_dir_is_outside_the_repo() -> None:
    from tools.bl_dm.ledger import DEFAULT_STATE_DIR

    assert "/Work/bl-dm" in str(DEFAULT_STATE_DIR)
    with pytest.raises(ValueError):
        validate_state_dir(REPO_ROOT / "state")


# ═══════════════════════════════════════════════════════════════════════════════════════════════
# 7. Live-verified fixes (1–6): DOM selectors, avatar-link bubble direction, TUX overlays /
#    DraftJS / SVG send, Message Requests, reply_conversation + shared-video + text, Human Voice
# ═══════════════════════════════════════════════════════════════════════════════════════════════
def test_fix1_live_selectors_messages_url_and_row_click_timeout(tmp_path: Path) -> None:
    """Fix 1: MESSAGES_URL loads top-level chat directly, ROW_CLICK_TIMEOUT_MS=2500, and real
    live-measured hooks lead SEL while keeping existing fallbacks."""
    assert MESSAGES_URL == "https://www.tiktok.com/messages?allow_label=true&lang=en&scene=business"
    assert is_chat_frame_url(MESSAGES_URL) is True
    assert ROW_CLICK_TIMEOUT_MS == 2500

    assert SEL["dm_request_group"][0] == "[class*='DivRequestGroup']"
    assert SEL["dm_header_unique_id"][0] == "[data-e2e='chat-uniqueid']"
    assert SEL["dm_header_nickname"][0] == "[data-e2e='dm-new-chat-nickname']"
    assert SEL["dm_bubble"][0] == "[data-e2e='dm-new-chat-item']"
    assert SEL["dm_composer"][0] == "[data-e2e='dm-new-input-editor'] [contenteditable='true']"
    assert SEL["dm_send"][0] == "[data-e2e='dm-new-send-btn']"

    # Top-level messages page (no iframe) using the exact live hooks
    top_inbox = (
        "<!doctype html><html><body>"
        "<div data-e2e='dm-new-conversation-list'>"
        "  <div data-e2e='dm-new-conversation-item' data-conv-id='0:1:synth_live_01:synth_self' aria-selected='false'>"
        "    <p data-e2e='dm-new-conversation-nickname'>Synth Live Viewer</p>"
        "    <p class='SpanInfoExtract'>คืนสเปรดยังไงครับ</p>"
        "  </div>"
        "</div></body></html>"
    )
    top_opened = (
        "<!doctype html><html><body>"
        "<div data-e2e='dm-new-chatbox'>"
        "  <div data-e2e='dm-new-chatbox-header'>"
        "    <button data-e2e='dm-new-chatbox-back' aria-label='Back'>Back</button>"
        "    <span data-e2e='dm-new-chat-nickname'>Synth Live Viewer</span>"
        "    <span data-e2e='chat-uniqueid'>@synth_live_viewer</span>"
        "  </div>"
        "  <div data-e2e='dm-new-message-list'>"
        "    <div data-e2e='dm-new-chat-item'>"
        "      <div data-e2e='chat-avatar'><a href='/@synth_live_viewer'></a></div>"
        "      <p data-e2e='dm-new-message-text'>คืนสเปรดยังไงครับ</p>"
        "    </div>"
        "  </div>"
        "  <div data-e2e='dm-new-input-editor'><div role='textbox' contenteditable='true'></div></div>"
        "  <svg data-e2e='dm-new-send-btn' role='button' aria-label='Send'></svg>"
        "</div></body></html>"
    )
    page = FixturePage(
        {"messages": top_inbox, "top_opened.html": top_opened},
        conv_fixtures={"0:1:synth_live_01:synth_self": "top_opened.html"},
    )
    browser = _browser(page, state_dir=tmp_path)
    state = browser.read_conversation("0:1:synth_live_01:synth_self")
    assert state.exists is True
    assert state.handle == "synth_live_viewer"
    assert state.display_name == "Synth Live Viewer"
    assert [(m.direction, m.text) for m in state.messages] == [("in", "คืนสเปรดยังไงครับ")]


def test_fix2_bubble_direction_by_chat_avatar_handle_and_custom_self_handle(tmp_path: Path) -> None:
    """Fix 2: live `dm-new-chat-item` bubbles have no Self class or data-side; sender direction is
    resolved from `[data-e2e='chat-avatar'] a[href*='/@']` (or `a[href*='/@']`) against self_handle."""
    live_thread_html = (
        "<!doctype html><html><body>"
        "<div data-e2e='dm-new-chatbox'>"
        "  <div data-e2e='dm-new-chatbox-header'>"
        "    <button data-e2e='dm-new-chatbox-back' aria-label='Back'>Back</button>"
        "    <span data-e2e='dm-new-chat-nickname'>Synth Peer 88</span>"
        "    <span data-e2e='chat-uniqueid'>synth_peer_88</span>"
        "  </div>"
        "  <div data-e2e='dm-new-message-list'>"
        "    <div data-e2e='dm-new-chat-item' class='DivChatItemWrapper'>"
        "      <div data-e2e='chat-avatar'><a href='/@synth_peer_88'><img src='https://example.invalid/a.png'></a></div>"
        "      <div class='DivShareVideo'><a href='https://www.tiktok.com/@black_liquidity/video/7001'></a></div>"
        "    </div>"
        "    <div data-e2e='dm-new-chat-item' class='DivChatItemWrapper'>"
        "      <div data-e2e='chat-avatar'><a href='/@synth_peer_88'></a></div>"
        "      <p data-e2e='dm-new-message-text'>สนใจรีเบตครับ</p>"
        "    </div>"
        "    <div data-e2e='dm-new-chat-item' class='DivChatItemWrapper'>"
        "      <div data-e2e='chat-avatar'><a href='/@BLACK_LIQUIDITY'></a></div>"
        "      <p data-e2e='dm-new-message-text'>สวัสดีครับ ใช้โบรกไหนอยู่ครับ</p>"
        "    </div>"
        "    <div data-e2e='dm-new-chat-item' class='DivChatItemWrapper'>"
        "      <a href='https://www.tiktok.com/@black_liquidity'></a>"
        "      <p data-e2e='dm-new-message-text'>พิมพ์ชื่อโบรกมาได้เลยครับ</p>"
        "    </div>"
        "  </div>"
        "</div></body></html>"
    )
    page = FixturePage({"/messages": live_thread_html})
    page.goto("https://www.tiktok.com/messages")
    msgs, err = _read_bubbles(page)
    assert err == ""
    # First bubble is peer sharing a @black_liquidity video: avatar link wins -> "in" and kind="video"
    assert [(m.direction, m.side, m.kind) for m in msgs] == [
        ("in", "peer", "video"),
        ("in", "peer", "text"),
        ("out", "self", "text"),
        ("out", "self", "text"),
    ]

    # Configurable self_handle via config["browser"]["self_handle"]
    cfg = {**load_config(), "browser": {"self_handle": "@synth_custom_self"}}
    custom_html = live_thread_html.replace("black_liquidity", "synth_custom_self").replace(
        "BLACK_LIQUIDITY", "SYNTH_CUSTOM_SELF"
    )
    inbox_html = (
        "<!doctype html><html><body>"
        "<div data-e2e='dm-new-conversation-item' data-conv-id='0:1:synth_c88:self'>"
        "  <p data-e2e='dm-new-conversation-nickname'>Synth Peer 88</p>"
        "</div></body></html>"
    )
    cpage = FixturePage(
        {"messages": inbox_html, "c88.html": custom_html},
        conv_fixtures={"0:1:synth_c88:self": "c88.html"},
    )
    cbrowser = _browser(cpage, state_dir=tmp_path, config=cfg)
    state = cbrowser.read_conversation("0:1:synth_c88:self")
    assert state.handle == "synth_peer_88"
    assert [m.direction for m in state.messages] == ["in", "in", "out", "out"]


def test_fix3_dismiss_overlays_js_click_rung_draftjs_focus_and_svg_send(tmp_path: Path) -> None:
    """Fix 3: _dismiss_overlays presses Escape on TUX modal without clicking destructive buttons;
    _click_conv_row falls back to js_click; DraftJS composer uses .evaluate focus+click; SVG send
    falls back to MouseEvent('click') or Enter while still enforcing NeverClick."""
    modal_inbox = (
        "<!doctype html><html><body>"
        "<div id='tux-portal-container'>"
        "  <div class='TUXModal-backdrop--entered' role='dialog'>"
        "    <button aria-label='Delete'>Delete</button>"
        "  </div>"
        "</div>"
        "<div data-e2e='dm-new-conversation-list'>"
        "  <div data-e2e='dm-new-conversation-item' data-conv-id='0:1:synth_js_01:self' tabindex='0'>"
        "    <p data-e2e='dm-new-conversation-nickname'>Synth JS User</p>"
        "    <p class='SpanInfoExtract'>ใช้ xm ครับ</p>"
        "  </div>"
        "</div></body></html>"
    )
    svg_opened = (
        "<!doctype html><html><body>"
        "<div data-e2e='dm-new-chatbox'>"
        "  <div data-e2e='dm-new-chatbox-header'>"
        "    <button data-e2e='dm-new-chatbox-back' aria-label='Back'>Back</button>"
        "    <span data-e2e='dm-new-chat-nickname'>Synth JS User</span>"
        "    <span data-e2e='chat-uniqueid'>synth_js_user</span>"
        "  </div>"
        "  <div data-e2e='dm-new-message-list'>"
        "    <div data-e2e='dm-new-chat-item'>"
        "      <div data-e2e='chat-avatar'><a href='/@synth_js_user'></a></div>"
        "      <p data-e2e='dm-new-message-text'>ใช้ xm ครับ</p>"
        "    </div>"
        "  </div>"
        "  <div data-e2e='dm-new-input-editor'>"
        "    <div role='textbox' contenteditable='true'></div>"
        "  </div>"
        "  <svg data-e2e='dm-new-send-btn' role='button' aria-label='Send'></svg>"
        "</div></body></html>"
    )
    state_dir = tmp_path / "approved_state"
    state_dir.mkdir()
    (state_dir / "LIVE_APPROVED").write_text("Q-20261217-1515-abcd\n", encoding="utf-8")

    page = FixturePage(
        {"messages": modal_inbox, "svg_opened.html": svg_opened},
        conv_fixtures={"0:1:synth_js_01:self": "svg_opened.html"},
        row_click_rules={
            "0:1:synth_js_01:self": {
                "nickname_click": "timeout",
                "dispatch_click": "noop",
                "js_click": "ok",
            }
        },
        enable_evaluate=True,
        composer_click_fails=True,
        svg_send_click_fails=True,
    )
    browser = _browser(page, dry_run=False, state_dir=state_dir, env={"BL_DM_LIVE": "1"})

    # read_conversation exercises Escape on TUX modal + js_click rung
    read_state = browser.read_conversation("0:1:synth_js_01:self")
    assert "Escape" in page.keys
    assert "Delete" not in page.clicks and "Delete" not in page.js_clicks
    assert read_state.click_rung == "js_click"
    assert read_state.handle == "synth_js_user"

    # reply_conversation exercises DraftJS .evaluate focus+click and SVG MouseEvent('click') fallback
    res = browser.reply_conversation("0:1:synth_js_01:self", "สวัสดีครับ\nส่งขั้นตอนให้ครับ")
    assert res["status"] == "sent" and res["sent_parts"] == 2
    assert page.typed == ["สวัสดีครับ", "ส่งขั้นตอนให้ครับ"]
    assert any("el.focus(); el.click();" in script for script, _ in page.evaluated)
    assert any(
        "closest('button, [role=\"button\"]')" in script
        and "pointerdown" in script
        and "MouseEvent" in script
        and "'click'" in script
        for script, _ in page.evaluated
    )

    # Without .evaluate, SVG send timeout falls back cleanly to pressing Enter
    page_no_eval = FixturePage(
        {"messages": modal_inbox, "svg_opened.html": svg_opened},
        conv_fixtures={"0:1:synth_js_01:self": "svg_opened.html"},
        enable_evaluate=False,
        svg_send_click_fails=True,
    )
    browser_no_eval = _browser(page_no_eval, dry_run=False, state_dir=state_dir, env={"BL_DM_LIVE": "1"})
    res2 = browser_no_eval.reply_conversation("0:1:synth_js_01:self", "รับทราบครับ")
    assert res2["status"] == "sent"
    assert "Enter" in page_no_eval.keys

    # Destructive SVG label still triggers NeverClick BEFORE any fallback
    bad_svg = svg_opened.replace("aria-label='Send'", "aria-label='Block'")
    page_bad = FixturePage(
        {"messages": modal_inbox, "svg_opened.html": bad_svg},
        conv_fixtures={"0:1:synth_js_01:self": "svg_opened.html"},
        enable_evaluate=True,
        svg_send_click_fails=True,
    )
    browser_bad = _browser(page_bad, dry_run=False, state_dir=state_dir, env={"BL_DM_LIVE": "1"})
    with pytest.raises(NeverClick):
        browser_bad.reply_conversation("0:1:synth_js_01:self", "สวัสดีครับ")


def test_fix4_message_requests_folder_and_auto_conv_lookup(tmp_path: Path) -> None:
    """Fix 4: `open_message_requests`, `read_message_requests`, `read_inbox(include_requests=True)`,
    and `read_conversation(..., folder='auto')` support TikTok's DivRequestGroup."""
    main_inbox_with_req = (
        "<!doctype html><html><body>"
        "<div data-e2e='dm-new-conversation-list'>"
        "  <div class='DivRequestGroup' role='button'>Message requests (1)</div>"
        "  <div data-e2e='dm-new-conversation-item' data-conv-id='0:1:synth_main_01:self'>"
        "    <p data-e2e='dm-new-conversation-nickname'>Synth Friend</p>"
        "    <p class='SpanInfoExtract'>ขอบคุณครับ</p>"
        "  </div>"
        "</div></body></html>"
    )
    requests_list_html = (
        "<!doctype html><html><body>"
        "<div data-e2e='dm-new-conversation-list'>"
        "  <div data-e2e='dm-new-conversation-item' data-conv-id='0:1:synth_req_01:self'>"
        "    <p data-e2e='dm-new-conversation-nickname'>Synth First-Time Viewer</p>"
        "    <p class='SpanInfoExtract'>คืนสเปรดยังไงครับ</p>"
        "    <div data-e2e='dm-new-conversation-unread'>1</div>"
        "  </div>"
        "</div></body></html>"
    )
    req_opened_html = (
        "<!doctype html><html><body>"
        "<div data-e2e='dm-new-chatbox'>"
        "  <div data-e2e='dm-new-chatbox-header'>"
        "    <button data-e2e='dm-new-chatbox-back' aria-label='Back'>Back</button>"
        "    <span data-e2e='dm-new-chat-nickname'>Synth First-Time Viewer</span>"
        "    <span data-e2e='chat-uniqueid'>synth_req_viewer</span>"
        "  </div>"
        "  <div data-e2e='dm-new-message-list'>"
        "    <div data-e2e='dm-new-chat-item'>"
        "      <div data-e2e='chat-avatar'><a href='/@synth_req_viewer'></a></div>"
        "      <p data-e2e='dm-new-message-text'>คืนสเปรดยังไงครับ Xm</p>"
        "    </div>"
        "  </div>"
        "</div></body></html>"
    )
    main_opened_html = (
        "<!doctype html><html><body>"
        "<div data-e2e='dm-new-chatbox'>"
        "  <div data-e2e='dm-new-chatbox-header'>"
        "    <button data-e2e='dm-new-chatbox-back' aria-label='Back'>Back</button>"
        "    <span data-e2e='dm-new-chat-nickname'>Synth Friend</span>"
        "    <span data-e2e='chat-uniqueid'>synth_friend</span>"
        "  </div>"
        "  <div data-e2e='dm-new-message-list'>"
        "    <div data-e2e='dm-new-chat-item'>"
        "      <div data-e2e='chat-avatar'><a href='/@synth_friend'></a></div>"
        "      <p data-e2e='dm-new-message-text'>ขอบคุณครับ</p>"
        "    </div>"
        "  </div>"
        "</div></body></html>"
    )
    page = FixturePage(
        {
            "messages": main_inbox_with_req,
            "requests.html": requests_list_html,
            "req_opened.html": req_opened_html,
            "main_opened.html": main_opened_html,
        },
        conv_fixtures={
            "0:1:synth_req_01:self": "req_opened.html",
            "0:1:synth_main_01:self": "main_opened.html",
        },
        request_group_fixture="requests.html",
    )
    browser = _browser(page, state_dir=tmp_path)

    # Default read_inbox() keeps include_requests=False -> main inbox only
    only_main = browser.read_inbox()
    assert [(r["conv_id"], r["folder"]) for r in only_main] == [("0:1:synth_main_01:self", "inbox")]

    # include_requests=True appends Message requests tagged with folder="requests"
    combined = browser.read_inbox(include_requests=True)
    assert [(r["conv_id"], r["folder"]) for r in combined] == [
        ("0:1:synth_main_01:self", "inbox"),
        ("0:1:synth_req_01:self", "requests"),
    ]

    # Starting from main inbox, folder="auto" automatically searches Message requests when not in inbox
    browser.open_inbox()
    req_state = browser.read_conversation("0:1:synth_req_01:self", allow_unread=True, folder="auto")
    assert req_state.exists is True
    assert req_state.folder == "requests"
    assert req_state.handle == "synth_req_viewer"

    # And from requests view, folder="auto" can still find a main-inbox conv_id
    main_state = browser.read_conversation("0:1:synth_main_01:self", allow_unread=False, folder="auto")
    assert main_state.exists is True
    assert main_state.folder == "inbox"
    assert main_state.handle == "synth_friend"


def _hashed_row(cid: str, name: str, preview: str, unread: str = "") -> str:
    """A conversation row as TikTok renders it since 24 Dec 2026: hashed classes, the preview a <p> in a <p>."""
    return (
        f"<div data-conv-id='{cid}' data-e2e='dm-new-conversation-item' class='css-ytxcdt ejec83g10'>"
        "<div class='css-75a2zs ejec83g15'>"
        f"<p data-e2e='dm-new-conversation-nickname' class='css-1acq3yn'>{name}</p>"
        f"<p class='css-rzikv3'><p class='css-1mpyb73'>{preview}</p><span class='css-mt6k2s'>07:09</span></p>"
        "</div>" + (f"<div data-e2e='dm-new-conversation-unread'>{unread}</div>" if unread else "") + "</div>"
    )


def test_hashed_classes_still_open_the_request_folder_and_read_previews(tmp_path: Path) -> None:
    """TikTok replaced `DivRequestGroup` / `SpanInfoExtract` with hashed names; a first-time customer's
    request sat unread for 3 hours because the folder looked absent (24 Dec 2026)."""
    head = "<!doctype html><html><body><div data-e2e='dm-new-conversation-list'>"
    group = (
        "<div class='css-4f7m1m e20bn7t0' role='button'><div class='css-15tiulw'>"
        "<p class='css-1acq3yn'>Message requests</p>"
        "<p class='css-rzikv3'><p class='css-iwpc87'>You have 3 requests</p></p></div></div>"
    )
    page = FixturePage(
        {
            "messages": head + group + _hashed_row("0:1:synth_main:self", "Synth Friend", "ขอบคุณครับ") + "</div></body></html>",
            "requests.html": head + _hashed_row("0:1:synth_req:self", "Synth New", "รับรีเบตยังไง", "1") + "</div></body></html>",
        },
        request_group_fixture="requests.html",
    )
    rows = _browser(page, state_dir=tmp_path).read_inbox(include_requests=True)
    assert [(r["conv_id"], r["folder"], r["preview"], r["unread"]) for r in rows] == [
        ("0:1:synth_main:self", "inbox", "ขอบคุณครับ", False),
        ("0:1:synth_req:self", "requests", "รับรีเบตยังไง", True),
    ]


def test_a_chat_named_like_the_request_folder_is_not_clicked(tmp_path: Path) -> None:
    html = ("<!doctype html><html><body><div data-e2e='dm-new-conversation-list'>"
            + _hashed_row("0:1:synth_main:self", "Message requests", "Message requests") + "</div></body></html>")
    browser = _browser(FixturePage({"messages": html}), state_dir=tmp_path)
    assert browser.open_message_requests() is False


def test_fix5_reply_conversation_send_dm_allow_existing_and_shared_video_defense(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Fix 5:
    - `reply_conversation` enforces `check_live_gate` BEFORE opening unread rows, refuses
      `already_replied` when last bubble is `out`, and sends multi-part replies when peer spoke last.
    - `send_dm(..., allow_existing=True)` replies to existing incoming threads and refuses `already_replied`.
    - Shared `@black_liquidity` video + `'คืนสเปรดยังไงครับ'` + `'Xm'` is NOT false-blocked as media,
      and `defense --inbox --include-requests --live` / `defense --conv-id <id> --live` replies cleanly.
    """
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    (state_dir / "private.yaml").write_text(
        yaml.safe_dump({
            "xm_code": "SYNTH_XM_30",
            "xm_link": "https://example.invalid/xm-partner",
            "exness_link": "https://example.invalid/ex-partner",
            "exness_partner_id": "999888777666555",
        }),
        encoding="utf-8",
    )

    main_html = (
        "<!doctype html><html><body>"
        "<div data-e2e='dm-new-conversation-list'>"
        "  <div class='DivRequestGroup' role='button'>Message requests (2)</div>"
        "  <div data-e2e='dm-new-conversation-item' data-conv-id='0:1:synth_already_out:self'>"
        "    <p data-e2e='dm-new-conversation-nickname'>Synth Already Answered</p>"
        "    <p class='SpanInfoExtract'>ส่งเลข MT5 ID มาได้เลยครับ</p>"
        "  </div>"
        "</div></body></html>"
    )
    requests_html = (
        "<!doctype html><html><body>"
        "<div data-e2e='dm-new-conversation-list'>"
        "  <div data-e2e='dm-new-conversation-item' data-conv-id='0:1:synth_video_xm:self'>"
        "    <p data-e2e='dm-new-conversation-nickname'>Synth Video XM Lead</p>"
        "    <p class='SpanInfoExtract'>Xm</p>"
        "    <div data-e2e='dm-new-conversation-unread'>3</div>"
        "  </div>"
        "  <div data-e2e='dm-new-conversation-item' data-conv-id='0:1:synth_video_only:self'>"
        "    <p data-e2e='dm-new-conversation-nickname'>Synth Video Only</p>"
        "    <p class='SpanInfoExtract'>Shared a video</p>"
        "    <div data-e2e='dm-new-conversation-unread'>1</div>"
        "  </div>"
        "</div></body></html>"
    )
    already_out_thread = (
        "<!doctype html><html><body>"
        "<div data-e2e='dm-new-chatbox'>"
        "  <div data-e2e='dm-new-chatbox-header'>"
        "    <button data-e2e='dm-new-chatbox-back' aria-label='Back'>Back</button>"
        "    <span data-e2e='dm-new-chat-nickname'>Synth Already Answered</span>"
        "    <span data-e2e='chat-uniqueid'>synth_done_peer</span>"
        "  </div>"
        "  <div data-e2e='dm-new-message-list'>"
        "    <div data-e2e='dm-new-chat-item'>"
        "      <div data-e2e='chat-avatar'><a href='/@synth_done_peer'></a></div>"
        "      <p data-e2e='dm-new-message-text'>สนใจรีเบตครับ</p>"
        "    </div>"
        "    <div data-e2e='dm-new-chat-item'>"
        "      <div data-e2e='chat-avatar'><a href='/@black_liquidity'></a></div>"
        "      <p data-e2e='dm-new-message-text'>สวัสดีครับ ใช้โบรกไหนอยู่ครับ</p>"
        "    </div>"
        "  </div>"
        "  <div data-e2e='dm-new-input-editor'><div role='textbox' contenteditable='true'></div></div>"
        "  <svg data-e2e='dm-new-send-btn' role='button' aria-label='Send'></svg>"
        "</div></body></html>"
    )
    video_plus_xm_thread = (
        "<!doctype html><html><body>"
        "<div data-e2e='dm-new-chatbox'>"
        "  <div data-e2e='dm-new-chatbox-header'>"
        "    <button data-e2e='dm-new-chatbox-back' aria-label='Back'>Back</button>"
        "    <span data-e2e='dm-new-chat-nickname'>Synth Video XM Lead</span>"
        "    <span data-e2e='chat-uniqueid'>synth_video_xm_peer</span>"
        "  </div>"
        "  <div data-e2e='dm-new-message-list'>"
        "    <div data-e2e='dm-new-chat-item'>"
        "      <div data-e2e='chat-avatar'><a href='/@synth_video_xm_peer'></a></div>"
        "      <video src='https://example.invalid/synth_shared_bl_clip.mp4'></video>"
        "    </div>"
        "    <div data-e2e='dm-new-chat-item'>"
        "      <div data-e2e='chat-avatar'><a href='/@synth_video_xm_peer'></a></div>"
        "      <p data-e2e='dm-new-message-text'>คืนสเปรดยังไงครับ</p>"
        "    </div>"
        "    <div data-e2e='dm-new-chat-item'>"
        "      <div data-e2e='chat-avatar'><a href='/@synth_video_xm_peer'></a></div>"
        "      <p data-e2e='dm-new-message-text'>Xm</p>"
        "    </div>"
        "  </div>"
        "  <div data-e2e='dm-new-input-editor'><div role='textbox' contenteditable='true'></div></div>"
        "  <svg data-e2e='dm-new-send-btn' role='button' aria-label='Send'></svg>"
        "</div></body></html>"
    )
    video_only_thread = (
        "<!doctype html><html><body>"
        "<div data-e2e='dm-new-chatbox'>"
        "  <div data-e2e='dm-new-chatbox-header'>"
        "    <button data-e2e='dm-new-chatbox-back' aria-label='Back'>Back</button>"
        "    <span data-e2e='dm-new-chat-nickname'>Synth Video Only</span>"
        "    <span data-e2e='chat-uniqueid'>synth_video_only_peer</span>"
        "  </div>"
        "  <div data-e2e='dm-new-message-list'>"
        "    <div data-e2e='dm-new-chat-item'>"
        "      <div data-e2e='chat-avatar'><a href='/@synth_video_only_peer'></a></div>"
        "      <video src='https://example.invalid/synth_only_clip.mp4'></video>"
        "    </div>"
        "  </div>"
        "  <div data-e2e='dm-new-input-editor'><div role='textbox' contenteditable='true'></div></div>"
        "  <svg data-e2e='dm-new-send-btn' role='button' aria-label='Send'></svg>"
        "</div></body></html>"
    )

    def _make_page() -> FixturePage:
        return FixturePage(
            {
                "messages": main_html,
                "requests.html": requests_html,
                "already_out.html": already_out_thread,
                "video_xm.html": video_plus_xm_thread,
                "video_only.html": video_only_thread,
            },
            conv_fixtures={
                "0:1:synth_already_out:self": "already_out.html",
                "0:1:synth_video_xm:self": "video_xm.html",
                "0:1:synth_video_only:self": "video_only.html",
            },
            request_group_fixture="requests.html",
            enable_evaluate=True,
        )

    # 1) reply_conversation enforces check_live_gate BEFORE opening any unread row
    unapproved_page = _make_page()
    unapproved_browser = _browser(unapproved_page, dry_run=False, state_dir=state_dir, env={})
    with pytest.raises(LiveGateBlocked):
        unapproved_browser.reply_conversation("0:1:synth_video_xm:self", "สวัสดีครับ")
    assert unapproved_page.opened_conv_ids == [] and unapproved_page.typed == []

    # Approve live gate
    (state_dir / "LIVE_APPROVED").write_text("Q-20261217-1530-ef01\n", encoding="utf-8")
    monkeypatch.setenv("BL_DM_LIVE", "1")

    # 2) reply_conversation refuses already_replied when last message is ours
    already_page = _make_page()
    already_browser = _browser(
        already_page, dry_run=False, state_dir=state_dir, env={"BL_DM_LIVE": "1"}
    )
    with pytest.raises(DmRefused) as refused_exc:
        already_browser.reply_conversation("0:1:synth_already_out:self", "ตอบซ้ำ")
    assert refused_exc.value.kind == "already_replied"
    assert already_page.typed == []

    # 3) send_dm(allow_existing=True) sends on existing incoming thread and refuses when last is ours
    handle_page = FixturePage(_docs())
    handle_browser = _browser(
        handle_page, dry_run=False, state_dir=state_dir, env={"BL_DM_LIVE": "1"}
    )
    sent_existing = handle_browser.send_dm("synth_user_01", "สวัสดีครับ ส่งขั้นตอนให้ครับ", allow_existing=True)
    assert sent_existing["status"] == "sent" and sent_existing["sent_parts"] == 1
    assert handle_page.typed == ["สวัสดีครับ ส่งขั้นตอนให้ครับ"]

    # 4) CLI `defense --inbox --include-requests --live` answers shared-video + text XM lead and flags video-only
    live_page = _make_page()
    monkeypatch.setattr(
        cli,
        "_build_browser",
        lambda *a, **k: _browser(
            live_page, dry_run=False, state_dir=state_dir, env={"BL_DM_LIVE": "1"}
        ),
    )
    rc = cli.main([
        "defense", "--inbox", "--include-requests", "--conv-id", "0:1:synth_already_out:self",
        "--state-dir", str(state_dir), "--live",
    ])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    by_cid = {h["conv_id"]: h for h in out["handled"]}

    # Already-answered thread skipped without typing
    assert by_cid["0:1:synth_already_out:self"]["action"] == "none"
    assert by_cid["0:1:synth_already_out:self"]["reason"] == "already_replied"

    # Shared video + "คืนสเปรดยังไงครับ" + "Xm" -> closing reply sent with XM code & link!
    xm_res = by_cid["0:1:synth_video_xm:self"]
    assert xm_res["action"] == "replied"
    assert xm_res["user_handle"] == "synth_video_xm_peer"
    assert xm_res["folder"] == "requests"
    assert xm_res["broker"] == "xm" and xm_res["reply_kind"] == "closing"
    assert "SYNTH_XM_30" in xm_res["first_message_text"]
    assert "https://example.invalid/xm-partner" in xm_res["first_message_text"]
    assert all(len(p) <= 300 for p in xm_res["parts"])
    assert len(live_page.typed) == len(xm_res["parts"])

    # Video-only (no text) -> escalated to needs_human="video"
    vid_only_res = by_cid["0:1:synth_video_only:self"]
    assert vid_only_res["action"] == "needs_human"
    assert vid_only_res["reason"] == "video"


def test_fix6_human_voice_scripts_and_optional_closing_placeholders() -> None:
    """Fix 6: bl-dm.yaml contains zero [DRAFT], zero banned glyphs, zero % or currency amounts,
    polite ครับ voice, and clean rendering whether optional placeholders are provided or omitted."""
    cfg = load_config()
    banned_chars = ("—", "–", "·", "…", "«", "»", "→", "←", "×", "“", "”", "‘", "’")
    forbidden_money_re = re.compile(r"(%|\$|฿|\bUSD\b|\bTHB\b|บาท)", re.I)

    texts: list[str] = [str(cfg.get("fallback_defense_reply") or "")]
    for spec in (cfg.get("intents") or {}).values():
        texts.append(str(spec.get("offense_first_message") or ""))
        texts.append(str(spec.get("defense_reply") or ""))

    # Render closing scripts under all supported private.yaml combinations
    var_sets = [
        {"xm_code": "SYNTH_XM_01", "exness_link": "https://example.invalid/ex"},
        {
            "xm_code": "SYNTH_XM_01",
            "xm_link": "https://example.invalid/xm",
            "exness_link": "https://example.invalid/ex",
            "exness_partner_id": "123456789012345",
        },
        {"xm_link": "https://example.invalid/xm", "exness_partner_id": "123456789012345"},
    ]
    for pv in var_sets:
        ex_reply = cli.choose_reply("สนใจรีเบต exness ครับ", cfg, pv)["text"]
        xm_reply = cli.choose_reply("สนใจรีเบต xm ครับ", cfg, pv)["text"]
        # No unreplaced {placeholder} leaks when that broker's required/optional vars are passed
        assert "{" not in ex_reply and "}" not in ex_reply, (pv, ex_reply)
        assert "{" not in xm_reply and "}" not in xm_reply, (pv, xm_reply)
        texts.extend([ex_reply, xm_reply])

    # Diagnostic mode (empty private_vars) keeps all 4 placeholders visible in templates
    diag_ex = cli.choose_reply("สนใจรีเบต exness ครับ", cfg, {})["text"]
    diag_xm = cli.choose_reply("สนใจรีเบต xm ครับ", cfg, {})["text"]
    assert "{exness_link}" in diag_ex and "{exness_partner_id}" in diag_ex
    assert "{xm_code}" in diag_xm and "{xm_link}" in diag_xm

    for text in texts:
        assert text.strip()
        assert "[DRAFT]" not in text
        assert "ครับ" in text
        for ch in banned_chars:
            assert ch not in text, (ch, text)
        assert not forbidden_money_re.search(text), text
        for part in split_message(text):
            assert len(part) <= 300
