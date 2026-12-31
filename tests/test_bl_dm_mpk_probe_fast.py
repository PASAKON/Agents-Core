"""Regression tests for #171 @mypasakon (:9292) 180s probe hang fix & #180 keyword sync."""
from __future__ import annotations

import json
from pathlib import Path
import sys
import urllib.request

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from lib.care import browser_sender  # noqa: E402
from tools import rebate_leads_export as rle  # noqa: E402
from tools.bl_dm.browser import BlDmBrowser  # noqa: E402


class _CountingNodes:
    def __init__(self, vals: list[str]) -> None:
        self._vals = vals
        self.attr_calls = 0

    def count(self) -> int:
        return len(self._vals)

    def nth(self, idx: int) -> "_CountingNodes":
        return self

    def get_attribute(self, name: str, timeout: int | None = None) -> str:
        self.attr_calls += 1
        return self._vals[0] if self._vals else ""


class _RootLocator:
    def __init__(self, vals: list[str]) -> None:
        self._vals = vals
        self.eval_calls = 0

    def evaluate(self, js: str, arg: object = None) -> list[str]:
        self.eval_calls += 1
        return list(self._vals)


class _FrameLocatorShape:
    """Mimics Playwright FrameLocator: NO `.evaluate` on itself, `.evaluate` on `locator(':root')`."""

    def __init__(self, vals: list[str]) -> None:
        self.root = _RootLocator(vals)
        self.nodes = _CountingNodes(vals)

    def locator(self, selector: str):
        if selector == ":root":
            return self.root
        return self.nodes


class _RealFrame:
    def __init__(self, url: str, body_count: int = 1) -> None:
        self.url = url
        self._body_count = body_count

    def evaluate(self, js: str, arg: object = None) -> list[str]:
        return ["dm-new-conv-item"]

    def locator(self, selector: str):
        count = self._body_count if selector == "body" else 0
        return type("_L", (), {"count": lambda self: count})()


class _FakePageWithFrameAndLocator:
    def __init__(self, frame: _RealFrame, fl: _FrameLocatorShape) -> None:
        self.url = "https://www.tiktok.com/business-suite/messages"
        self.frames = [frame]
        self._fl = fl
        self.frame_locator_calls = 0

    def frame_locator(self, selector: str):
        self.frame_locator_calls += 1
        return self._fl


def test_census_of_uses_root_locator_eval_on_framelocator() -> None:
    fl = _FrameLocatorShape(["dm-new-conv-item", "dm-new-conv-item", "dm-new-search"])
    browser = BlDmBrowser(page=object(), dry_run=True)
    got = browser._census_of(fl)
    assert got == {"dm-new-conv-item": 2, "dm-new-search": 1}
    assert fl.root.eval_calls == 1
    assert fl.nodes.attr_calls == 0


def test_resolve_chat_root_prefers_loaded_real_frame_over_framelocator() -> None:
    real_frame = _RealFrame("https://www.tiktok.com/messages?allow_label=true&lang=en&scene=business", body_count=1)
    fl = _FrameLocatorShape(["dm-new-conv-item"])
    page = _FakePageWithFrameAndLocator(real_frame, fl)
    browser = BlDmBrowser(page=page, dry_run=True)
    resolved = browser._resolve_chat_root()
    assert resolved is real_frame
    assert browser._chat_frame_selector == "page.frames by url"
    assert page.frame_locator_calls == 0


def test_close_chrome_browser_ui_targets_opens_about_blank_when_all_frozen(monkeypatch: pytest.MonkeyPatch) -> None:
    seen_urls: list[str] = []

    class _FakeResp:
        def __init__(self, body: bytes) -> None:
            self._body = body

        def read(self) -> bytes:
            return self._body

    def _fake_urlopen(req, timeout: float = 2.0):
        url = req.full_url if hasattr(req, "full_url") else str(req)
        seen_urls.append(url)
        if url.endswith("/json/list"):
            payload = [
                {"id": "tab-1", "type": "page", "url": "https://www.tiktok.com/messages", "webSocketDebuggerUrl": "ws://127.0.0.1:9292/devtools/page/tab-1"},
            ]
            return _FakeResp(json.dumps(payload).encode("utf-8"))
        return _FakeResp(b"{}")

    monkeypatch.setattr(urllib.request, "urlopen", _fake_urlopen)
    monkeypatch.setattr(browser_sender, "_probe_cdp_page_responsive", lambda ws_url, timeout_s=1.5: False)

    closed = browser_sender.close_chrome_browser_ui_targets("http://127.0.0.1:9292", probe_frozen_pages=True)
    assert closed == 1
    new_tab_urls = [u for u in seen_urls if "/json/new?" in u]
    assert new_tab_urls == ["http://127.0.0.1:9292/json/new?about:blank"]
    assert all("chat.line.biz" not in u for u in new_tab_urls)


def test_tiktok_keywords_sync_attributions_in_rebate_leads_export() -> None:
    cfg = rle.load_keywords_config(ROOT / "config" / "tiktok-keywords.yaml")
    for text, expected_clip in (
        ("รีเบต31", "K-20261231-003"),
        ("สเปรด01", "K-20261231-001-C1"),
        ("กราฟทอง03", "K-20261231-002-C3"),
        ("ตรุษจีน88", "K-20261230-005"),
        ("ทองตรุษจีน", "K-20261230-008"),
    ):
        hit = rle.match_keyword(text, cfg)
        assert hit is not None, f"expected match for {text}"
        assert hit["clip_id"] == expected_clip, f"{text} matched {hit['clip_id']} != {expected_clip}"


def test_close_bounds_blocking_cdp_teardown_and_releases_lock() -> None:
    import threading
    import time

    unblock = threading.Event()
    released = False
    browser_close_called = False
    removed_listeners: list[str] = []

    class _BlockingPage:
        def remove_listener(self, event: str, fn: object) -> None:
            removed_listeners.append(event)

        def close(self) -> None:
            unblock.wait(timeout=30.0)

    class _BlockingPw:
        def stop(self) -> None:
            unblock.wait(timeout=30.0)

    class _NoCloseBrowser:
        def close(self) -> None:
            nonlocal browser_close_called
            browser_close_called = True

    b = BlDmBrowser(page=_BlockingPage(), dry_run=True)
    b._pw = _BlockingPw()
    b._browser = _NoCloseBrowser()
    b._own_page = True
    b._lock_held = True
    b._close_timeout_s = 0.25

    orig_release = b._release_home_lock

    def _track_release() -> None:
        nonlocal released
        released = True
        b._lock_held = False

    b._release_home_lock = _track_release  # type: ignore[method-assign]
    t0 = time.monotonic()
    try:
        b.close()
        elapsed = time.monotonic() - t0
        assert elapsed < 1.5, f"close() hung for {elapsed:.2f}s"
        assert released is True
        assert browser_close_called is False
        assert removed_listeners == ["response"]
        # Second close() is a fast idempotent no-op.
        t1 = time.monotonic()
        b.close()
        assert (time.monotonic() - t1) < 0.2
    finally:
        b._release_home_lock = orig_release  # type: ignore[method-assign]
        unblock.set()


def test_close_real_sync_playwright_greenlet_and_wedged_driver_watchdog() -> None:
    import os
    import signal
    import sys
    import time

    import pytest

    pw_mod = pytest.importorskip("playwright.sync_api")

    class _DummyPage:
        pass

    # 1. Normal stop on calling greenlet thread must exit driver cleanly (returncode == 0, no greenlet.error).
    pw1 = pw_mod.sync_playwright().start()
    proc1 = BlDmBrowser._extract_playwright_driver_proc(pw1)
    assert proc1 is not None
    b1 = BlDmBrowser(page=_DummyPage(), dry_run=True)
    b1._pw = pw1
    b1.close()
    assert proc1.returncode == 0

    # 2. Wedged Playwright node driver (SIGSTOP on POSIX) must be terminated by watchdog within budget.
    if sys.platform == "win32" or not hasattr(signal, "SIGSTOP"):
        return
    pw2 = pw_mod.sync_playwright().start()
    proc2 = BlDmBrowser._extract_playwright_driver_proc(pw2)
    assert proc2 is not None
    released2 = False
    b2 = BlDmBrowser(page=_DummyPage(), dry_run=True)
    b2._pw = pw2
    b2._close_timeout_s = 0.35

    def _track_rel2() -> None:
        nonlocal released2
        released2 = True

    b2._release_home_lock = _track_rel2  # type: ignore[method-assign]
    os.kill(proc2.pid, signal.SIGSTOP)
    t0 = time.monotonic()
    b2.close()
    dt = time.monotonic() - t0
    assert dt < 2.0, f"wedged Playwright driver hung close() for {dt:.2f}s"
    assert released2 is True
    assert proc2.returncode is not None
