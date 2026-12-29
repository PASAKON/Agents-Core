#!/usr/bin/env python3
"""Keep the winbox XM Partner (9286) and LINE OA (9285) relay Chromes signed in.

CEO 1 Dec 2026 ~23:4x TH (via COO), plan A-D:
  A) check each Chrome every 30 min, 07:00-23:00 TH.
  B) keepalive: reload the dashboard page that is already open (CDP Page.reload).
  D) no saved passwords, no typed credentials.
CEO 29 Dec 2026 (#126): a request may reach his phone only when a login is really needed. 19 of the 24
requests of that week showed a blank tab or a stopped Chrome. So a page is one of three things:
  signed_in   the site's own page: reload it, and close our own request if one is still open
  login       a login page, read twice: press the Login button once (click first, CEO 10 Dec);
              only a login page that is still there raises one relay request + one letter to the COS
  not_ready   blank, New Tab, error page, unknown host: open the start page and look again;
              still not ready, or Chrome is down -> a letter to the CTO, never a request to the CEO
An open request is never opened a second time. Letters: at most one per 6 h per Chrome.

Unattended and gentle on winbox (the CookieRun bot may be running): everything goes through
CDP over an ssh tunnel -- no window is activated, nothing is clicked on the desktop, one page
reload per Chrome per run. Prints titles and hosts only, never cookies or full URLs.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent.parent
STATE_FILE = ROOT / "state" / "relay_keepalive.json"
TH = timezone(timedelta(hours=7))
WINBOX_CONSOLE = r"C:\Users\passg\MoonieXHQ\Projects\MoonieX\Console"
BY = "cto-af348bcd"
ALERT_EVERY_S = 6 * 3600
WAKE_TIMEOUT_S = 5.0
SETTLE_S = 30.0  # how long a page may take before it counts as not ready
SETTLE_STEP_S = 5.0
LOGIN_WORDS = ("login", "signin", "sign-in", "auth")
WINBOX_AGENTS = r"C:\Users\passg\mooniex\repo\MoonieX-Agents"
HOURS_TH = range(7, 23)  # runs at 07:00 .. 22:30 TH

HOMES = [
    {
        "name": "line-oa-win",
        "port": 9285,
        "local": 29385,
        "account": "LINE OA SomPong (winbox)",
        "ok_hosts": ("manager.line.biz", "chat.line.biz"),
        "login_hosts": ("account.line.biz", "access.line.me"),
        "start_url": "https://manager.line.biz/",
        "sso": True,
    },
    {
        "name": "xm-partners",
        "port": 9286,
        "local": 29386,
        "account": "XM Partner (winbox)",
        "ok_hosts": ("mypartners.xm.com",),
        "login_hosts": ("my.xm.com",),
        "start_url": "https://mypartners.xm.com/",
        "sso": False,
    },
]

SSO_CLICK_JS = (
    "(()=>{const m=document.querySelector('i18n-message[key=\"login.button.loginWithLine\"]');"
    "const b=m&&m.closest('button');if(!b)return 'nobutton';b.click();return 'clicked'})()"
)


def now_th() -> datetime:
    return datetime.now(TH)


def load_state() -> dict:
    try:
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_state(state: dict) -> None:
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=1, sort_keys=True), encoding="utf-8")
    tmp.replace(STATE_FILE)


def page_state(url: str, home: dict) -> str:
    """signed_in | login | not_ready. Only a page that shows a login counts as signed out."""
    parts = urlsplit((url or "").strip())
    host = parts.hostname or ""
    if parts.scheme not in ("http", "https") or not host:
        return "not_ready"  # about:blank, chrome://newtab, chrome-error://
    route = (parts.path + "#" + parts.fragment.split("?")[0]).lower()
    if host in home["login_hosts"]:
        return "login"
    if host not in home["ok_hosts"]:
        return "not_ready"
    if any(w in route for w in LOGIN_WORDS):
        return "login"
    return "not_ready" if parts.path.rstrip("/").lower().endswith("/error") else "signed_in"


def is_signed_in(url: str, ok_hosts: tuple[str, ...]) -> bool:
    return page_state(url, {"ok_hosts": ok_hosts, "login_hosts": ()}) == "signed_in"


def page_target(local_port: int, home: dict | None = None) -> dict | None:
    """The tab to judge: a signed-in one first, then a login page, then any other tab."""
    with urllib.request.urlopen(f"http://127.0.0.1:{local_port}/json/list", timeout=10) as resp:
        pages = [t for t in json.load(resp) if t.get("type") == "page"]
    if home:
        order = {"signed_in": 0, "login": 1, "not_ready": 2}
        pages.sort(key=lambda t: order[page_state(t.get("url", ""), home)])
    return pages[0] if pages else None


def open_tab(local_port: int, url: str) -> None:
    req = urllib.request.Request(f"http://127.0.0.1:{local_port}/json/new?{url}", method="PUT")
    urllib.request.urlopen(req, timeout=10).close()


def settled(home: dict) -> tuple[str, dict | None]:
    """Read the page until two readings in a row agree on signed_in or login, for at most SETTLE_S."""
    last, target = "not_ready", None
    for _ in range(int(SETTLE_S / SETTLE_STEP_S)):
        time.sleep(SETTLE_STEP_S)
        target = page_target(home["local"], home)
        now = page_state((target or {}).get("url", ""), home)
        if now == last and now != "not_ready":
            return now, target
        last = now
    return "not_ready", target


def cdp(ws_url: str, method: str, params: dict | None = None, timeout: float = 20.0) -> dict:
    from websockets.sync.client import connect

    with connect(ws_url, open_timeout=timeout, max_size=None) as ws:
        ws.send(json.dumps({"id": 1, "method": method, "params": params or {}}))
        deadline = time.time() + timeout
        while time.time() < deadline:
            msg = json.loads(ws.recv(timeout=max(0.1, deadline - time.time())))
            if msg.get("id") == 1:
                return msg
    raise TimeoutError(method)


def local_ws(target: dict, local_port: int, remote_port: int) -> str:
    return str(target["webSocketDebuggerUrl"]).replace(f":{remote_port}/", f":{local_port}/", 1).replace(
        "localhost", "127.0.0.1"
    )


class Tunnel:
    def __init__(self, local: int, remote: int):
        self.cmd = [
            "ssh", "-N", "-S", "none", "-o", "ControlMaster=no", "-o", "ConnectTimeout=10", "-o", "ExitOnForwardFailure=yes",
            "-o", "ServerAliveInterval=15", "-L", f"{local}:127.0.0.1:{remote}", "winbox",
        ]
        self.proc: subprocess.Popen | None = None
        self.local = local

    def __enter__(self):
        self.proc = subprocess.Popen(self.cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(40):
            time.sleep(0.25)
            if self.proc.poll() is not None:
                raise RuntimeError("ssh tunnel to winbox failed")
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{self.local}/json/version", timeout=2).close()
                return self
            except OSError:
                continue
        return self  # Chrome itself may be down; the caller finds out

    def __exit__(self, *_exc):
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.proc.kill()


def winbox_relay(args: str) -> subprocess.CompletedProcess:
    cmd = (f"cd /d {WINBOX_CONSOLE} && set CXO_ROLE=cto&& set CXO_SESSION_ID=af348bcd&& "
           f"node scripts\\relay-request.mjs {args}")
    return subprocess.run(["ssh", "-o", "ConnectTimeout=10", "winbox", cmd], capture_output=True, text=True, timeout=60)


def letter(to: str, subject: str, msg: str) -> None:
    subprocess.run(
        ["bash", str(ROOT / "scripts/hub/org-python.sh"), "tools/send_to_cxo.py", "--from", "cto",
         "--kind", "blocker", "--prio", "urgent", "--subject", subject, to, msg],
        cwd=str(ROOT), capture_output=True, text=True, timeout=120,
    )


def too_soon(state: dict, key: str) -> bool:
    return time.time() - float(state.get(key) or 0) < ALERT_EVERY_S


def request_is_open(rq: str) -> bool | None:
    """True or False from the Console on winbox, None when it cannot be asked."""
    try:
        out = winbox_relay("list")
    except (OSError, subprocess.TimeoutExpired):
        return None
    return rq in out.stdout.split() if out.returncode == 0 else None


def alert(home: dict, why: str, state: dict, dry: bool) -> str:
    """The CEO's login is needed: one relay request, one letter to the COS."""
    key, rq_key = f"alert:{home['name']}", f"rq:{home['name']}"
    if too_soon(state, key):
        return "alert suppressed (sent < 6 h ago)"
    if dry:
        return f"DRY alert: {why}"
    if state.get(rq_key) and request_is_open(state[rq_key]) is not False:
        return f"still waiting on {state[rq_key]}, nothing new sent"
    try:
        out = winbox_relay(f'open --home {home["name"]} --port {home["port"]} '
                           f'--account "{home["account"]}" --why "keepalive: {why}" --by {BY}')
        found = [w for w in out.stdout.split() if w.startswith("rq-")]
        fault = "" if found else f"exit {out.returncode}"
    except (OSError, subprocess.TimeoutExpired) as err:
        found, fault = [], type(err).__name__
    if not found:
        return tell_cto(home, f"{why}, and the relay request could not be opened ({fault})", state, dry)
    rq = found[-1]
    letter("coo", f"login needed: {home['account']}",
           f"Relay keepalive: {home['account']} needs the CEO's login: {why}. "
           f"Relay request {rq} is on his phone (terminal.mooniex.com/relay). Please tell him.")
    state[key], state[rq_key] = time.time(), rq
    return f"alert sent: {rq}"


def tell_cto(home: dict, why: str, state: dict, dry: bool) -> str:
    """A fault of ours, not a login: the CTO hears it, the CEO does not."""
    key = f"fault:{home['name']}"
    if too_soon(state, key):
        return f"{why}; CTO told < 6 h ago"
    if dry:
        return f"DRY fault: {why}"
    letter("cto", f"winbox Chrome: {home['account']}",
           f"Relay keepalive: {home['account']} (winbox:{home['port']}): {why}. No login request was sent to the CEO.")
    state[key] = time.time()
    return f"{why}; CTO told"


def recovered(home: dict, state: dict) -> None:
    """Signed in again: take our own request off the CEO's phone."""
    rq = state.get(f"rq:{home['name']}")
    if rq:
        try:
            if request_is_open(rq):
                winbox_relay(f"close {rq} --reason dismissed --by {BY}")
        except (OSError, subprocess.TimeoutExpired):
            return  # keep the id, try again at the next check
    for key in ("alert", "fault", "rq"):
        state.pop(f"{key}:{home['name']}", None)


def click_login(home: dict, target: dict, state: dict) -> str:
    """Press the site's own Login button once. Never types or reads a credential."""
    key = f"click:{home['name']}"
    if home["sso"]:  # LINE: one tap per Thai day
        day = now_th().strftime("%Y-%m-%d")
        if state.get(key) == day:
            return "already tapped today"
        state[key] = day
        res = cdp(local_ws(target, home["local"], home["port"]), "Runtime.evaluate",
                  {"expression": SSO_CLICK_JS, "returnByValue": True})
        return str((res.get("result") or {}).get("result", {}).get("value"))
    if too_soon(state, key):  # a wrong saved password must not lock the account
        return "already clicked < 6 h ago"
    state[key] = time.time()
    try:
        out = subprocess.run(
            ["ssh", "-o", "ConnectTimeout=10", "winbox",
             f"cd /d {WINBOX_AGENTS} && .venv\\Scripts\\python.exe scripts\\browser\\relogin_click.py xm"],
            capture_output=True, text=True, timeout=90)
        return f"exit {out.returncode}"
    except (OSError, subprocess.TimeoutExpired) as err:
        return type(err).__name__


def wake_page(ws_url: str, timeout: float = WAKE_TIMEOUT_S) -> None:
    """Wake a stalled/backgrounded Chrome target before sending page commands."""
    for method in ("Page.enable", "Runtime.runIfWaitingForDebugger", "Page.bringToFront"):
        try:
            cdp(ws_url, method, timeout=timeout)
        except Exception:
            pass  # best-effort: never stop keepalive because one wake command timed out


def check_home(home: dict, state: dict, dry: bool) -> str:
    with Tunnel(home["local"], home["port"]):
        try:
            target = page_target(home["local"], home)
        except OSError:
            return tell_cto(home, "Chrome is not running", state, dry)
        now = page_state((target or {}).get("url", ""), home)
        if dry:
            return f"{now} (checked)"
        did = "reloaded"
        if now == "not_ready":  # blank, New Tab, error page: open the site ourselves
            if target:
                ws = local_ws(target, home["local"], home["port"])
                wake_page(ws)
                cdp(ws, "Page.navigate", {"url": home["start_url"]}, timeout=15.0)
            else:
                open_tab(home["local"], home["start_url"])
            did = "recovered from blank"
        else:
            ws = local_ws(target, home["local"], home["port"])
            wake_page(ws)
            cdp(ws, "Page.reload", {"ignoreCache": False})
        now, target = settled(home)
        if now == "login":
            clicked = click_login(home, target, state)
            now, target = settled(home)
            did = f"signed back in by one click ({clicked})"
            if now == "login":
                host = urlsplit(target.get("url", "")).hostname
                return alert(home, f"login page still there after a click (page host {host})", state, dry)
        if now == "signed_in":
            recovered(home, state)
            return f"ok ({urlsplit(target.get('url', '')).hostname}, {did})"
        return tell_cto(home, "the page did not load", state, dry)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--dry-run", action="store_true", help="check only: no reload, no tap, no alert")
    ap.add_argument("--any-hour", action="store_true", help="ignore the 07:00-23:00 TH window")
    args = ap.parse_args(argv)
    if not args.any_hour and now_th().hour not in HOURS_TH:
        print("outside 07:00-23:00 TH; nothing to do")
        return 0
    state = load_state()
    rc = 0
    for home in HOMES:
        try:
            line = check_home(home, state, args.dry_run)
        except Exception as err:  # one Chrome's failure never stops the other
            line = f"error: {type(err).__name__}: {str(err)[:120]}"
            rc = 1
        print(f"{now_th():%Y-%m-%d %H:%M} TH {home['name']}: {line}")
    if not args.dry_run:
        save_state(state)
    return rc


if __name__ == "__main__":
    sys.exit(main())
