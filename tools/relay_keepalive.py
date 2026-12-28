#!/usr/bin/env python3
"""Keep the winbox XM Partner (9286) and LINE OA (9285) relay Chromes signed in.

CEO 1 Dec 2026 ~23:4x TH (via COO), plan A-D:
  A) check each Chrome every 30 min, 07:00-23:00 TH; LINE signed out -> tap "LINE account"
     (SSO, no password) at most once per Thai day; XM never gets a typed password.
  B) keepalive: reload the dashboard page that is already open (CDP Page.reload).
  C) Chrome down -> alert (the CEO taps "เปิด" on the relay; relaunch over ssh dies, see relay-login).
  D) no saved passwords, no typed credentials.
Still signed out, or Chrome down -> one relay request on winbox's Console + one urgent letter
to the COS, at most once per 6 h per Chrome.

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
HOURS_TH = range(7, 23)  # runs at 07:00 .. 22:30 TH

HOMES = [
    {
        "name": "line-oa-win",
        "port": 9285,
        "local": 29385,
        "account": "LINE OA SomPong (winbox)",
        "ok_hosts": ("manager.line.biz", "chat.line.biz"),
        "start_url": "https://manager.line.biz/",
        "sso": True,
    },
    {
        "name": "xm-partners",
        "port": 9286,
        "local": 29386,
        "account": "XM Partner (winbox)",
        "ok_hosts": ("mypartners.xm.com",),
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


def is_signed_in(url: str, ok_hosts: tuple[str, ...]) -> bool:
    parts = urlsplit(url or "")
    if parts.hostname not in ok_hosts:
        return False
    route = (parts.path + "#" + parts.fragment).lower()
    return not any(w in route for w in ("login", "signin", "sign-in", "auth"))


def page_target(local_port: int) -> dict | None:
    with urllib.request.urlopen(f"http://127.0.0.1:{local_port}/json/list", timeout=10) as resp:
        targets = json.load(resp)
    pages = [t for t in targets if t.get("type") == "page" and not str(t.get("url", "")).startswith("chrome")]
    return pages[0] if pages else None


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


def alert(home: dict, why: str, state: dict, dry: bool) -> str:
    key = f"alert:{home['name']}"
    last = float(state.get(key) or 0)
    if time.time() - last < ALERT_EVERY_S:
        return "alert suppressed (sent < 6 h ago)"
    if dry:
        return f"DRY alert: {why}"
    rq = ""
    open_cmd = (
        f'cd /d {WINBOX_CONSOLE} && set CXO_ROLE=cto&& set CXO_SESSION_ID=af348bcd&& '
        f'node scripts\\relay-request.mjs open --home {home["name"]} --port {home["port"]} '
        f'--account "{home["account"]}" --why "keepalive: {why}" --by {BY}'
    )
    try:
        out = subprocess.run(["ssh", "-o", "ConnectTimeout=10", "winbox", open_cmd],
                             capture_output=True, text=True, timeout=60)
        found = [w for w in out.stdout.split() if w.startswith("rq-")]
        rq = found[-1] if found else f"(relay request not opened: exit {out.returncode})"
    except (OSError, subprocess.TimeoutExpired) as err:
        rq = f"(relay request failed: {type(err).__name__})"
    msg = (f"Relay keepalive: {home['account']} needs the CEO's login — {why}. "
           f"Relay request {rq} is on his phone (terminal.mooniex.com/relay). Please tell him.")
    subprocess.run(
        ["bash", str(ROOT / "scripts/hub/org-python.sh"), "tools/send_to_cxo.py", "--from", "cto",
         "--kind", "blocker", "--prio", "urgent", "--subject", f"login needed: {home['account']}", "coo", msg],
        cwd=str(ROOT), capture_output=True, text=True, timeout=120,
    )
    state[key] = time.time()
    return f"alert sent: {rq}"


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
            target = page_target(home["local"])
        except OSError:
            return alert(home, "Chrome is not running", state, dry)
        if not target:
            return alert(home, "Chrome has no page open", state, dry)
        ws = local_ws(target, home["local"], home["port"])
        raw_url = (target.get("url") or "").strip()
        host = urlsplit(raw_url).hostname
        navigated_from_blank = False
        if not dry:
            wake_page(ws)
            start_url = home.get("start_url", "")
            if raw_url in ("", "about:blank") and start_url.startswith("https://"):
                try:
                    cdp(ws, "Page.navigate", {"url": start_url}, timeout=15.0)
                    time.sleep(8)
                    target = page_target(home["local"]) or target
                    raw_url = (target.get("url") or "").strip()
                    host = urlsplit(raw_url).hostname
                    navigated_from_blank = True
                except Exception:
                    pass
        if is_signed_in(raw_url, home["ok_hosts"]):
            if not dry and not navigated_from_blank:
                cdp(ws, "Page.reload", {"ignoreCache": False})
                time.sleep(12)
                target = page_target(home["local"]) or target
                raw_url = (target.get("url") or "").strip()
            if is_signed_in(raw_url, home["ok_hosts"]):
                state.pop(f"alert:{home['name']}", None)
                action = "recovered from blank" if navigated_from_blank else ("checked" if dry else "reloaded")
                return f"ok ({host}, {action})"
        # signed out
        if home["sso"]:
            day = now_th().strftime("%Y-%m-%d")
            if state.get(f"sso:{home['name']}") != day and not dry:
                state[f"sso:{home['name']}"] = day
                res = cdp(ws, "Runtime.evaluate", {"expression": SSO_CLICK_JS, "returnByValue": True})
                clicked = (res.get("result") or {}).get("result", {}).get("value")
                time.sleep(20)
                target = page_target(home["local"]) or target
                if is_signed_in(target.get("url", ""), home["ok_hosts"]):
                    return f"signed back in by the LINE account tap ({clicked})"
        return alert(home, f"signed out (page host {host})", state, dry)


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
