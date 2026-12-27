"""Regression tests for Issue #1125: flow_edit read_balance retries once on project page."""
from __future__ import annotations

from tools import flow_edit

PROJECT_URL = "https://flow.google.com/fx/tools/flow/project/abc123"


class _FakeKeyboard:
    def press(self, key: str) -> None:
        pass


class _FakePage:
    def __init__(self, texts: list[str]) -> None:
        self.url = f"{PROJECT_URL}/edit/clip-1"
        self.keyboard = _FakeKeyboard()
        self._texts = list(texts)
        self.goto_calls: list[str] = []
        self.inner_text_calls = 0

    def wait_for_timeout(self, ms: int) -> None:
        pass

    def evaluate(self, js: str) -> None:
        pass

    def goto(self, url: str, wait_until: str = "domcontentloaded", timeout: int = 35000) -> None:
        self.goto_calls.append(url)
        self.url = url

    def inner_text(self, selector: str) -> str:
        idx = min(self.inner_text_calls, len(self._texts) - 1)
        self.inner_text_calls += 1
        return self._texts[idx]


def _backend_with(page: _FakePage) -> flow_edit.PlaywrightFlowEditBackend:
    backend = flow_edit.PlaywrightFlowEditBackend()
    backend._ensure_page = lambda url: page  # type: ignore[method-assign]
    return backend


def test_read_balance_returns_immediately_when_visible():
    pg = _FakePage(["เครดิต Google Flow 1,250 เครดิต"])
    assert _backend_with(pg).read_balance(PROJECT_URL) == 1250
    assert pg.goto_calls == []
    assert pg.inner_text_calls == 1


def test_read_balance_falls_back_to_project_page_once_after_edit():
    pg = _FakePage(["edit page without popup", "เครดิต Google Flow 980 เครดิต"])
    assert _backend_with(pg).read_balance(PROJECT_URL) == 980
    assert pg.goto_calls == [PROJECT_URL]
    assert pg.inner_text_calls == 2


def test_read_balance_fails_closed_when_project_page_also_empty():
    pg = _FakePage(["edit page without popup", "project page still missing"])
    assert _backend_with(pg).read_balance(PROJECT_URL) is None
    assert pg.goto_calls == [PROJECT_URL]
    assert pg.inner_text_calls == 2
