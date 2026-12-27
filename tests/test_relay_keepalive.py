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
