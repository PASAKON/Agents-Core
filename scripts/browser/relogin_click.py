#!/usr/bin/env python3
"""Click-first re-login for a signed-out Browser Home whose profile keeps the password
(CEO 10 Dec 2026, via COO: XM Partner + LINE on winbox need only the Login button clicked).

It never types, reads or prints a credential. It finds the tab on the site, and if it sits on the
login page it clicks the site's login button once (Chrome fills the saved password on a real click),
waits, and reports where the tab landed. Titles and host+path only, never full URLs.

Usage (on the host that runs the Chrome, e.g. winbox):
  python scripts/browser/relogin_click.py xm            # mypartners.xm.com on 127.0.0.1:9286
  python scripts/browser/relogin_click.py line --port <n>
  python scripts/browser/relogin_click.py --port <n> --host <site host> --button "<regex>"
Exit: 0 signed in (already, or after the click) · 3 a human step is needed (password empty, OTP,
QR, captcha, or still on the login page): open a relay-login request · 2 no Chrome / no tab.
"""
import argparse, re, sys
from playwright.sync_api import sync_playwright

SITES = {
    "xm": {"port": 9286, "host": "mypartners.xm.com", "login": r"#/login",
           "button": r"^\s*(Login|Log in|เข้าสู่ระบบ)\s*$"},
    "line": {"port": None, "host": "line.biz", "login": r"/login|access\.line\.me",
             "button": r"^\s*(LINE Login|Log in|Login|เข้าสู่ระบบ)\s*$"},
}
HUMAN = re.compile(r"OTP|verification code|รหัสยืนยัน|QR|captcha|2-step|ยืนยันตัวตน", re.I)


def where(pg):
    m = re.match(r"https?://([^/?#]+)([^?#]*)", pg.url)
    path = (m.group(2) if m else "")[:60]
    frag = pg.url.split("#", 1)[1][:30] if "#" in pg.url else ""
    return f"{m.group(1) if m else '?'}{path}{'#' + frag if frag else ''} · {pg.title()[:60]}"


def wake_page(pg) -> None:
    """Wake a stalled/backgrounded Chrome tab before waiting or clicking.

    Playwright's sync CDPSession.send() has no per-call timeout parameter; each
    command is wrapped in try/except so a failure never aborts login detection.
    """
    cdp = None
    try:
        cdp = pg.context.new_cdp_session(pg)
    except Exception:
        return
    try:
        for method in ("Page.enable", "Runtime.runIfWaitingForDebugger", "Page.bringToFront"):
            try:
                cdp.send(method)
            except Exception:
                pass  # best-effort: never abort login check on one wake failure
    finally:
        try:
            cdp.detach()
        except Exception:
            pass


def main():
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser()
    ap.add_argument("site", nargs="?", choices=sorted(SITES))
    ap.add_argument("--port", type=int)
    ap.add_argument("--host")
    ap.add_argument("--button")
    ap.add_argument("--login-re")
    a = ap.parse_args()
    s = dict(SITES.get(a.site, {}))
    port = a.port or s.get("port")
    host = a.host or s.get("host")
    button = re.compile(a.button or s.get("button") or r"^\s*(Login|Log in|เข้าสู่ระบบ)\s*$", re.I)
    login_re = re.compile(a.login_re or s.get("login") or r"login", re.I)
    if not port or not host:
        sys.exit("need --port and --host (or a known site with its port)")
    with sync_playwright() as p:
        try:
            br = p.chromium.connect_over_cdp(f"http://127.0.0.1:{port}")
        except Exception as e:
            print(f"NO CHROME on 127.0.0.1:{port} ({type(e).__name__})"); return 2
        pages = [pg for c in br.contexts for pg in c.pages if host in pg.url]
        if not pages:
            print(f"NO TAB for {host} on :{port}"); return 2
        pg = pages[0]
        wake_page(pg)
        pg.wait_for_timeout(3000)  # an SPA may flash its login route while refreshing the token
        if not login_re.search(pg.url):
            print(f"SIGNED IN already · {where(pg)}"); return 0
        if HUMAN.search(pg.inner_text("body")[:4000]):
            print(f"HUMAN STEP (OTP/QR/captcha on page) · {where(pg)}"); return 3
        btn = pg.get_by_role("button", name=button)
        if btn.count() == 0:
            btn = pg.locator("button, a, input[type=submit]").filter(has_text=button)
        if btn.count() == 0:
            print(f"NO LOGIN BUTTON · {where(pg)}"); return 3
        btn.first.click()
        for _ in range(20):
            pg.wait_for_timeout(1000)
            if not login_re.search(pg.url):
                print(f"SIGNED IN after one click · {where(pg)}"); return 0
            if HUMAN.search(pg.inner_text("body")[:4000]):
                break
        print(f"HUMAN STEP after the click (password not saved, OTP or QR) · {where(pg)}"); return 3


if __name__ == "__main__":
    sys.exit(main())
