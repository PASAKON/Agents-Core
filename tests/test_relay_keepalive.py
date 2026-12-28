from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from tools import relay_keepalive as rk  # noqa: E402

LINE = ("manager.line.biz", "chat.line.biz")
XM = ("mypartners.xm.com",)


def test_signed_in_pages():
    assert rk.is_signed_in("https://manager.line.biz/", LINE)
    assert rk.is_signed_in("https://chat.line.biz/U123/chat", LINE)
    assert rk.is_signed_in("https://mypartners.xm.com/#/", XM)
    assert rk.is_signed_in("https://mypartners.xm.com/#/reports/lots", XM)


def test_signed_out_pages():
    assert not rk.is_signed_in("https://account.line.biz/login?redirectUri=x", LINE)
    assert not rk.is_signed_in("https://access.line.me/oauth2/v2.1/login", LINE)
    assert not rk.is_signed_in("https://mypartners.xm.com/#/login", XM)
    assert not rk.is_signed_in("https://my.xm.com/member/login", XM)
    assert not rk.is_signed_in("", XM)


def test_alert_is_rate_limited(monkeypatch):
    calls = []
    monkeypatch.setattr(rk.subprocess, "run", lambda *a, **kw: calls.append(a) or rk.subprocess.CompletedProcess(a, 0, "rq-1234abcd\n", ""))
    state: dict = {}
    home = rk.HOMES[0]
    assert rk.alert(home, "signed out", state, dry=False).startswith("alert sent")
    assert rk.alert(home, "signed out", state, dry=False).startswith("alert suppressed")
    assert len(calls) == 2  # relay request + letter, once


def test_outside_hours_does_nothing(monkeypatch, capsys):
    from datetime import datetime

    monkeypatch.setattr(rk, "now_th", lambda: datetime(2026, 12, 2, 3, 0, tzinfo=rk.TH))
    assert rk.main([]) == 0
    assert "outside" in capsys.readouterr().out


def test_keepalive_wake_page_order_and_nonfatal(monkeypatch):
    seen = []

    def fake_cdp(ws_url, method, params=None, timeout=20.0):
        seen.append((method, timeout))
        if method == "Runtime.runIfWaitingForDebugger":
            raise TimeoutError(method)
        return {"id": 1}

    monkeypatch.setattr(rk, "cdp", fake_cdp)
    rk.wake_page("ws://127.0.0.1:29386/devtools/page/1", timeout=3.0)
    assert [m for m, _ in seen] == ["Page.enable", "Runtime.runIfWaitingForDebugger", "Page.bringToFront"]
    assert all(t == 3.0 for _, t in seen)


def test_relogin_click_wake_page_order_and_nonfatal(monkeypatch):
    import importlib.util
    import types

    # Ensure relogin_click imports even in test envs without playwright installed.
    if "playwright.sync_api" not in sys.modules:
        pw_mod = types.ModuleType("playwright")
        sync_mod = types.ModuleType("playwright.sync_api")
        sync_mod.sync_playwright = lambda: None
        monkeypatch.setitem(sys.modules, "playwright", pw_mod)
        monkeypatch.setitem(sys.modules, "playwright.sync_api", sync_mod)

    path = Path(__file__).resolve().parent.parent / "scripts" / "browser" / "relogin_click.py"
    spec = importlib.util.spec_from_file_location("relogin_click", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    events = []

    class FakeCdp:
        def send(self, method):
            events.append(method)
            if method == "Page.bringToFront":
                raise RuntimeError("timed out")

        def detach(self):
            events.append("detach")

    class FakeCtx:
        def new_cdp_session(self, pg):
            return FakeCdp()

    class FakePage:
        context = FakeCtx()

    mod.wake_page(FakePage())
    assert events == ["Page.enable", "Runtime.runIfWaitingForDebugger", "Page.bringToFront", "detach"]


def test_keepalive_recovers_about_blank_before_signed_out_check(monkeypatch):
    calls = []
    targets = iter([
        {"url": "about:blank", "webSocketDebuggerUrl": "ws://127.0.0.1:9286/devtools/page/1"},
        {"url": "https://mypartners.xm.com/#/reports", "webSocketDebuggerUrl": "ws://127.0.0.1:9286/devtools/page/1"},
    ])

    class _NoopTunnel:
        def __init__(self, *_a):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_a):
            pass

    monkeypatch.setattr(rk, "Tunnel", _NoopTunnel)
    monkeypatch.setattr(rk, "page_target", lambda _port: next(targets))
    monkeypatch.setattr(rk.time, "sleep", lambda _s: None)
    monkeypatch.setattr(
        rk,
        "cdp",
        lambda _ws, method, params=None, timeout=20.0: calls.append((method, params)) or {"id": 1},
    )
    monkeypatch.setattr(rk, "alert", lambda *a, **kw: (_ for _ in ()).throw(AssertionError("should not alert")))

    xm_home = next(h for h in rk.HOMES if h["name"] == "xm-partners")
    state = {"alert:xm-partners": 123.0}
    res = rk.check_home(xm_home, state, dry=False)
    assert res == "ok (mypartners.xm.com, recovered from blank)"
    assert "alert:xm-partners" not in state
    assert [m for m, _ in calls] == [
        "Page.enable",
        "Runtime.runIfWaitingForDebugger",
        "Page.bringToFront",
        "Page.navigate",
    ]
    assert calls[3][1] == {"url": "https://mypartners.xm.com/"}


def test_xm_account_rebate_wake_page_order_and_nonfatal(monkeypatch):
    import importlib.util
    import types

    if "playwright.sync_api" not in sys.modules:
        pw_mod = types.ModuleType("playwright")
        sync_mod = types.ModuleType("playwright.sync_api")
        sync_mod.sync_playwright = lambda: None
        monkeypatch.setitem(sys.modules, "playwright", pw_mod)
        monkeypatch.setitem(sys.modules, "playwright.sync_api", sync_mod)

    path = Path(__file__).resolve().parent.parent / "scripts" / "browser" / "xm_account_rebate.py"
    spec = importlib.util.spec_from_file_location("xm_account_rebate", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    events = []

    class FakeCdp:
        def send(self, method):
            events.append(method)
            if method == "Runtime.runIfWaitingForDebugger":
                raise RuntimeError("timed out")

        def detach(self):
            events.append("detach")

    class FakeCtx:
        def new_cdp_session(self, pg):
            return FakeCdp()

    class FakePage:
        context = FakeCtx()

    mod.wake_page(FakePage())
    assert events == ["Page.enable", "Runtime.runIfWaitingForDebugger", "Page.bringToFront", "detach"]


def test_lunar_gateway_xm_tier2_cdp_js_wakes_and_recovers_blank():
    from tools import lunar_gateway_api as lga

    js = lga._build_xm_tier2_cdp_js("12345678")
    assert "Runtime.runIfWaitingForDebugger" in js
    assert "Page.bringToFront" in js
    assert 'href === "about:blank"' in js
    assert 'call("Page.navigate", { url: targetUrl }' in js
    assert "timeoutMs=5000" in js
    assert '"12345678"' in js
    # Ensure Node syntax check passes if node is installed
    import shutil, subprocess
    if shutil.which("node"):
        proc = subprocess.run(["node", "--check"], input=js, text=True, capture_output=True)
        assert proc.returncode == 0, proc.stderr
