from __future__ import annotations

import sys
from pathlib import Path

import pytest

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


def _home(name):
    return next(h for h in rk.HOMES if h["name"] == name)


def test_page_state_counts_only_a_login_page_as_signed_out():
    xm, line = _home("xm-partners"), _home("line-oa-win")
    for url in ("", "about:blank", "chrome://newtab/", "chrome-error://chromewebdata/", "https://example.com/login"):
        assert rk.page_state(url, xm) == "not_ready", url
    assert rk.page_state("https://chat.line.biz/error", line) == "not_ready"
    assert rk.page_state("https://mypartners.xm.com/#/login?back=x", xm) == "login"
    assert rk.page_state("https://account.line.biz/login?redirectUri=x", line) == "login"
    assert rk.page_state("https://mypartners.xm.com/#/?from=login", xm) == "signed_in"


class Winbox:
    """A made-up winbox: `pages` is what the tab shows, one entry per look (the last one stays)."""

    def __init__(self, monkeypatch, pages, *, click_to=None, chrome=True, open_requests=()):
        self.pages, self.click_to, self.calls, self.letters, self.clicks = list(pages), click_to, [], [], 0
        self.open_requests = set(open_requests)
        self.relay = []

        class Tunnel:
            def __init__(self, *_a): ...
            def __enter__(self): return self
            def __exit__(self, *_a): ...

        def page_target(_port, _home=None):
            if not chrome:
                raise ConnectionRefusedError
            url = self.pages.pop(0) if len(self.pages) > 1 else self.pages[0]
            return None if url is None else {"url": url, "webSocketDebuggerUrl": "ws://127.0.0.1:1/devtools/page/1"}

        def cdp(_ws, method, params=None, timeout=20.0):
            self.calls.append(method)
            if method == "Runtime.evaluate":
                self._click()
            return {"id": 1}

        def run(cmd, **_kw):
            line, out, rc = cmd[-1], "", 0
            if "relogin_click.py" in line:
                self._click()
            elif "relay-request.mjs open" in line:
                self.relay.append("open")
                self.open_requests.add("rq-0000000a")
                out = "rq-0000000a\n"
            elif "relay-request.mjs list" in line:
                out = "\n".join(f"{r}  open" for r in self.open_requests)
            elif "relay-request.mjs close" in line:
                self.relay.append("close")
                self.open_requests.discard(line.split("close ")[1].split()[0])
            else:
                self.letters.append(cmd[-2])
            return rk.subprocess.CompletedProcess(cmd, rc, out, "")

        monkeypatch.setattr(rk, "Tunnel", Tunnel)
        monkeypatch.setattr(rk, "page_target", page_target)
        monkeypatch.setattr(rk, "open_tab", lambda _p, url: self.calls.append(f"new {url}"))
        monkeypatch.setattr(rk, "cdp", cdp)
        monkeypatch.setattr(rk.subprocess, "run", run)
        monkeypatch.setattr(rk.time, "sleep", lambda _s: None)

    def _click(self):
        self.clicks += 1
        if self.click_to:
            self.pages = [self.click_to]


XM_OK, XM_LOGIN = "https://mypartners.xm.com/#/", "https://mypartners.xm.com/#/login"


@pytest.mark.parametrize("start", ["about:blank", "chrome://newtab/", "chrome-error://chromewebdata/", None])
def test_empty_tab_opens_the_site_and_never_asks_the_ceo(monkeypatch, start):
    box, state = Winbox(monkeypatch, [start, XM_OK]), {}
    assert rk.check_home(_home("xm-partners"), state, dry=False).startswith("ok (mypartners.xm.com, recovered")
    assert ("Page.navigate" in box.calls) or ("new https://mypartners.xm.com/" in box.calls)
    assert not box.relay and not box.letters and not box.clicks and not state


def test_xm_after_a_restart_is_one_click_and_no_request(monkeypatch):
    # 29 Dec 2026 07:07 TH: New Tab, then the login page, then one click signs in.
    box = Winbox(monkeypatch, ["chrome://newtab/", XM_LOGIN], click_to=XM_OK)
    assert "one click" in rk.check_home(_home("xm-partners"), {}, dry=False)
    assert box.clicks == 1 and not box.relay and not box.letters


def test_a_login_flash_while_loading_is_not_a_logout(monkeypatch):
    box = Winbox(monkeypatch, [XM_OK, XM_LOGIN, XM_OK])
    assert rk.check_home(_home("xm-partners"), {}, dry=False).startswith("ok")
    assert not box.clicks and not box.relay


@pytest.mark.parametrize("name,login", [("xm-partners", XM_LOGIN), ("line-oa-win", "https://account.line.biz/login")])
def test_a_login_that_survives_the_click_asks_once(monkeypatch, name, login):
    box, state = Winbox(monkeypatch, [login]), {}
    assert rk.check_home(_home(name), state, dry=False) == "alert sent: rq-0000000a"
    assert box.relay == ["open"] and box.letters == ["coo"] and box.clicks == 1
    assert "suppressed" in rk.check_home(_home(name), state, dry=False)
    state[f"alert:{name}"] = 0  # 6 h later, still open on his phone: nothing new, no second click today
    assert "still waiting on rq-0000000a" in rk.check_home(_home(name), dict(state, **{f"click:{name}": state[f"click:{name}"]}), dry=False)
    assert box.relay == ["open"] and box.letters == ["coo"] and box.clicks == 1


def test_recovery_takes_the_request_off_the_phone(monkeypatch):
    box = Winbox(monkeypatch, [XM_OK], open_requests=["rq-0000000a"])
    state = {"rq:xm-partners": "rq-0000000a", "alert:xm-partners": 1.0}
    assert rk.check_home(_home("xm-partners"), state, dry=False).startswith("ok")
    assert box.relay == ["close"] and not box.open_requests and not state


@pytest.mark.parametrize("pages,chrome", [([XM_OK], False), (["chrome-error://chromewebdata/"], True)])
def test_a_fault_of_ours_goes_to_the_cto_only(monkeypatch, pages, chrome):
    box, state = Winbox(monkeypatch, pages, chrome=chrome), {}
    assert "CTO told" in rk.check_home(_home("xm-partners"), state, dry=False)
    assert "CTO told < 6 h ago" in rk.check_home(_home("xm-partners"), state, dry=False)
    assert box.letters == ["cto"] and not box.relay and not box.clicks


def test_a_request_the_console_refused_is_not_announced(monkeypatch):
    box = Winbox(monkeypatch, [XM_LOGIN])
    run = rk.subprocess.run
    monkeypatch.setattr(rk.subprocess, "run", lambda cmd, **kw: rk.subprocess.CompletedProcess(cmd, 3, "", "NOT opened")
                        if "relay-request.mjs open" in cmd[-1] else run(cmd, **kw))
    assert "could not be opened (exit 3)" in rk.check_home(_home("xm-partners"), {}, dry=False)
    assert box.letters == ["cto"]


def test_dry_run_touches_nothing(monkeypatch):
    box = Winbox(monkeypatch, [XM_LOGIN])
    assert rk.check_home(_home("xm-partners"), {}, dry=True) == "login (checked)"
    assert not box.calls and not box.relay and not box.letters and not box.clicks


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
