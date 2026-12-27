"""Offline tests for tools/flow_shoot.py frozen Flow tab wake and attach diagnostics."""
from __future__ import annotations

import pytest

from tools import flow_shoot as fs


def test_wake_frozen_flow_tabs_activates_only_frozen_flow_pages_and_recovers() -> None:
    browser = fs.FlowBrowser(cdp_url="http://127.0.0.1:9226")
    tabs = [
        {
            "id": "tab-frozen",
            "type": "page",
            "url": "https://flow.google.com/project/abc/edit/123",
            "webSocketDebuggerUrl": "ws://127.0.0.1:9226/devtools/page/tab-frozen",
        },
        {
            "id": "tab-healthy",
            "type": "page",
            "url": "https://flow.google.com/project/abc",
            "webSocketDebuggerUrl": "ws://127.0.0.1:9226/devtools/page/tab-healthy",
        },
        {
            "id": "tab-other",
            "type": "page",
            "url": "https://example.com/",
            "webSocketDebuggerUrl": "ws://127.0.0.1:9226/devtools/page/tab-other",
        },
        {
            "id": "worker-1",
            "type": "service_worker",
            "url": "https://flow.google.com/sw.js",
            "webSocketDebuggerUrl": "ws://127.0.0.1:9226/devtools/page/worker-1",
        },
    ]

    ping_counts: dict[str, int] = {}
    activated: list[str] = []
    slept: list[float] = []

    def fake_ping(ws_url: str, timeout: float):
        assert timeout > 0
        ping_counts[ws_url] = ping_counts.get(ws_url, 0) + 1
        if ws_url.endswith("tab-frozen") and ping_counts[ws_url] == 1:
            raise TimeoutError("frozen renderer")
        return (0.1, True)

    unresponsive = browser._wake_frozen_flow_tabs(
        list_tabs_fn=lambda: tabs,
        ping_fn=fake_ping,
        activate_fn=lambda tid: activated.append(tid),
        sleep_fn=lambda s: slept.append(s),
    )

    assert unresponsive == []
    assert browser._unresponsive_tab_ids == []
    assert activated == ["tab-frozen"]
    assert len(slept) == 1 and slept[0] > 0
    assert ping_counts["ws://127.0.0.1:9226/devtools/page/tab-frozen"] == 2
    assert ping_counts["ws://127.0.0.1:9226/devtools/page/tab-healthy"] == 1
    assert "ws://127.0.0.1:9226/devtools/page/tab-other" not in ping_counts
    assert "ws://127.0.0.1:9226/devtools/page/worker-1" not in ping_counts


def test_wake_frozen_flow_tabs_reports_still_unresponsive_tab_ids() -> None:
    browser = fs.FlowBrowser(cdp_url="http://127.0.0.1:9226")
    tabs = [
        {
            "id": "tab-stuck",
            "type": "page",
            "url": "https://flow.google.com/project/xyz/edit/999",
            "webSocketDebuggerUrl": "ws://127.0.0.1:9226/devtools/page/tab-stuck",
        },
    ]
    activated: list[str] = []
    unresponsive = browser._wake_frozen_flow_tabs(
        list_tabs_fn=lambda: tabs,
        ping_fn=lambda ws_url, timeout: (timeout, False),
        activate_fn=lambda tid: activated.append(tid),
        sleep_fn=lambda _s: None,
    )
    assert activated == ["tab-stuck"]
    assert unresponsive == ["tab-stuck"]
    assert browser._unresponsive_tab_ids == ["tab-stuck"]


def test_both_attach_except_blocks_log_exception_and_unresponsive_tabs() -> None:
    src = (fs.Path(fs.__file__)).read_text(encoding="utf-8")
    assert src.count('cannot attach to Chrome: {type(exc).__name__}: {exc}') == 2
    assert src.count('unresponsive flow tab id(s):') == 2
    assert "/json/close/" not in src
