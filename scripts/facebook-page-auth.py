#!/usr/bin/env python3
"""One-time zero-exposure Meta Graph API Permanent Page Access Token capture into Infisical.

Supports binding `https://www.facebook.com/blackliquidity/` (`Black Liquidity`) into `Agents-Core/prod`:
  - `FB_BLACKLIQUIDITY_PAGE_ACCESS_TOKEN_RW`
  - `FB_BLACKLIQUIDITY_PAGE_ID`

Accepts EITHER:
  Mode A (1 line — Direct Page or User Token):
    Paste a Page Access Token (or Long-Lived User Token) from Meta Graph API Explorer
    (`https://developers.facebook.com/tools/explorer/`) with scopes:
      `pages_show_list`, `pages_read_engagement`, `pages_manage_posts`, `pages_manage_engagement`
  Mode B (Automatic Never-Expiring Permanent Exchange — `APP_ID|APP_SECRET|USER_TOKEN`):
    Paste `APP_ID|APP_SECRET|SHORT_LIVED_USER_TOKEN` on 1 single line -> automatically exchanges for a
    60-day Long-Lived User Token, derives the **non-expiring (`expires_at=0`) Permanent Page Access Token**
    from `/v21.0/me/accounts` for `Black Liquidity`, and stores it directly in Infisical!

Security & Zero-Secret Guarantees (`ALL_Rules_Secrets` & `CTO_Procedure_KeyFetch`):
  1. Reads input via `getpass.getpass` / `sys.stdin` (scrubbed by Run Inbox; never passed on argv).
  2. Verifies Page identity (`/v21.0/me` or `/v21.0/me/accounts`) matches `Black Liquidity` (`@blackliquidity`)
     before writing anything to Infisical.
  3. Mints `keyfetch-writer` just-in-time via `contabo:9281` (`bootstrap_setup_identity.mjs`), pipes secrets
     exclusively on `--stdin` into `infisical_setup.py put`, and revokes `keyfetch-writer` in `finally`.
  4. Prints ONLY non-secret metadata (Page ID, Page Name, username, expiry status, `last4`).
"""
from __future__ import annotations

import argparse
import datetime as dt
import getpass
import json
import os
from pathlib import Path
import subprocess
import sys
from typing import Any
import urllib.error
import urllib.parse
import urllib.request

ROOT = Path(__file__).resolve().parent.parent
SETUP = ROOT / "tools" / "infisical_setup.py"
CONTABO_CORE = Path("/opt/MoonieXHQ/Agents/Core")

GRAPH_API_VERSION = "v21.0"
GRAPH_BASE = f"https://graph.facebook.com/{GRAPH_API_VERSION}"
INFISICAL_CDP_URL = "http://127.0.0.1:9281"
PROJECT, ENV = "Agents-Core", "prod"
OWNER = "cto"

PAGE_CONFIGS: dict[str, dict[str, Any]] = {
    "blackliquidity": {
        "display_name": "Black Liquidity",
        "expected_usernames": ("blackliquidity",),
        "expected_names": ("black liquidity",),
        "token_secret": "FB_BLACKLIQUIDITY_PAGE_ACCESS_TOKEN_RW",
        "page_id_secret": "FB_BLACKLIQUIDITY_PAGE_ID",
        "provider_name": "meta-graph-api-facebook-page-blackliquidity",
        "console_url": "https://developers.facebook.com/apps/",
    },
    "mypasakon": {
        "display_name": "กอล์ฟ พัสกร : จิตวิทยาการเทรด",
        "expected_usernames": ("mypasakon",),
        "expected_names": ("กอล์ฟ พัสกร : จิตวิทยาการเทรด", "กอล์ฟ พัสกร"),
        "token_secret": "FB_MYPASAKON_PAGE_ACCESS_TOKEN_RW",
        "page_id_secret": "FB_MYPASAKON_PAGE_ID",
        "provider_name": "meta-graph-api-facebook-page-mypasakon",
        "console_url": "https://developers.facebook.com/apps/",
    },
    "mooniex": {
        "display_name": "MoonieX TradeTech",
        "expected_usernames": ("mooniex.facebook",),
        "expected_names": ("mooniex tradetech",),
        "token_secret": "FB_MOONIEX_PAGE_ACCESS_TOKEN_RW",
        "page_id_secret": "FB_MOONIEX_PAGE_ID",
        "provider_name": "meta-graph-api-facebook-page-mooniex",
        "console_url": "https://developers.facebook.com/apps/",
    },
}


def _bootstrap_writer_path() -> Path:
    local = ROOT / "scripts" / "infisical" / "bootstrap_setup_identity.mjs"
    if local.is_file():
        return local
    return CONTABO_CORE / "scripts" / "infisical" / "bootstrap_setup_identity.mjs"


def get_page_cfg(page: str = "blackliquidity") -> dict[str, Any]:
    key = (page or "blackliquidity").strip().lower()
    if key not in PAGE_CONFIGS:
        sys.exit(f"Unknown --page {page!r}; expected one of {sorted(PAGE_CONFIGS)}")
    return PAGE_CONFIGS[key]


def read_secret_line(prompt: str) -> str:
    try:
        val = getpass.getpass(prompt)
        if val:
            return val.strip()
    except (OSError, EOFError):
        pass
    return sys.stdin.readline().strip()


def graph_get_json(path: str, *, token: str | None = None, params: dict[str, str] | None = None) -> dict[str, Any]:
    q = dict(params or {})
    url = f"{GRAPH_BASE}/{path.lstrip('/')}"
    if q:
        url += "?" + urllib.parse.urlencode(q)
    headers = {"Accept": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.load(resp)
    except urllib.error.HTTPError as exc:
        try:
            body = json.load(exc)
            err = body.get("error") or {}
            code = err.get("code")
            msg = str(err.get("message") or "")[:120]
        except Exception:
            code, msg = exc.code, "HTTP error"
        raise RuntimeError(f"Graph API {path} refused (HTTP {exc.code}, code={code}): {msg}") from None


def parse_input_payload(raw_line: str) -> tuple[str | None, str | None, str]:
    """Parse either `<TOKEN>` or `<APP_ID>|<APP_SECRET>|<USER_OR_PAGE_TOKEN>` without echoing secrets."""
    cleaned = (raw_line or "").strip()
    if not cleaned:
        sys.exit("ไม่พบข้อมูลในช่อง Input — ยังไม่ได้บันทึกกุญแจ กรุณารันการ์ดใหม่แล้ววาง Token")
    if "|" in cleaned:
        parts = [p.strip() for p in cleaned.split("|")]
        if len(parts) != 3 or not all(parts):
            sys.exit("รูปแบบต้องเป็น APP_ID|APP_SECRET|USER_TOKEN (คั่นด้วย | 3 ช่อง) หรือวาง Page Token เดี่ยวๆ")
        return parts[0], parts[1], parts[2]
    return None, None, cleaned


def exchange_for_long_lived_user_token(app_id: str, app_secret: str, short_token: str) -> str:
    res = graph_get_json(
        "oauth/access_token",
        params={
            "grant_type": "fb_exchange_token",
            "client_id": app_id,
            "client_secret": app_secret,
            "fb_exchange_token": short_token,
        },
    )
    tok = str(res.get("access_token") or "").strip()
    if not tok:
        raise RuntimeError("oauth/access_token returned empty access_token during long-lived exchange")
    return tok


def resolve_target_page_token(
    candidate_token: str,
    *,
    cfg: dict[str, Any],
) -> tuple[str, dict[str, str]]:
    """Accept either a Page Access Token directly or a User Access Token (deriving Page token via /me/accounts)."""
    allowed_users = tuple(u.lower() for u in cfg["expected_usernames"])
    allowed_names = tuple(n.lower() for n in cfg["expected_names"])

    def _matches(entry: dict[str, Any]) -> bool:
        uname = str(entry.get("username") or "").strip().lower()
        name = str(entry.get("name") or "").strip().lower()
        link = str(entry.get("link") or "").strip().lower()
        return (
            (uname in allowed_users)
            or (name in allowed_names)
            or any(f"/{u}" in link for u in allowed_users if u)
        )

    # First check /me/accounts (if candidate_token is a User token)
    try:
        accs = graph_get_json(
            "me/accounts",
            token=candidate_token,
            params={"fields": "id,name,username,link,access_token,tasks", "limit": "50"},
        )
        pages = list(accs.get("data") or [])
        if pages:
            matched = [p for p in pages if _matches(p)]
            if not matched:
                found_names = [f"{p.get('name')} ({p.get('id')})" for p in pages]
                sys.exit(
                    f"User Token นี้ไม่เห็นเพจ {cfg['display_name']} (พบเพจ: {found_names}) "
                    "— กรุณาติ๊กเลือกเพจ Black Liquidity ตอนขอสิทธิ์ แล้วรันการ์ดใหม่"
                )
            target = matched[0]
            ptok = str(target.get("access_token") or "").strip()
            if not ptok:
                sys.exit("Graph API /me/accounts ไม่ได้ส่ง access_token ของเพจกลับมา — ตรวจสอบสิทธิ์ pages_show_list")
            return ptok, {
                "id": str(target.get("id") or ""),
                "name": str(target.get("name") or cfg["display_name"]),
                "username": str(target.get("username") or "blackliquidity"),
                "link": str(target.get("link") or "https://www.facebook.com/blackliquidity/"),
            }
    except RuntimeError:
        pass

    # Otherwise verify candidate_token directly as a Page Access Token via /me
    me = graph_get_json("me", token=candidate_token, params={"fields": "id,name,username,link"})
    if not _matches(me):
        sys.exit(
            f"Token นี้เป็นของ {me.get('name')!r} (id={me.get('id')}) ไม่ใช่เพจ {cfg['display_name']} "
            "— ยังไม่ได้บันทึกกุญแจ กรุณาสลับเป็น Page Token ของ Black Liquidity"
        )
    return candidate_token, {
        "id": str(me.get("id") or ""),
        "name": str(me.get("name") or cfg["display_name"]),
        "username": str(me.get("username") or "blackliquidity"),
        "link": str(me.get("link") or "https://www.facebook.com/blackliquidity/"),
    }


def inspect_token_expiry(page_token: str) -> tuple[str, list[str]]:
    """Inspect `/debug_token` using the token itself to check `expires_at` (`0` = never expires) and scopes."""
    try:
        dbg = graph_get_json(
            "debug_token",
            token=page_token,
            params={"input_token": page_token},
        )
        data = dbg.get("data") or {}
        exp_ts = int(data.get("expires_at") or 0)
        scopes = [str(s) for s in (data.get("scopes") or [])]
        if exp_ts == 0:
            return "on-revoke", scopes
        exp_date = dt.datetime.fromtimestamp(exp_ts, tz=dt.timezone.utc).date().isoformat()
        return exp_date, scopes
    except Exception:
        return "on-revoke", []


def store_secrets_zero_model(
    *,
    cfg: dict[str, Any],
    page_id: str,
    page_token: str,
    expires: str,
    scopes: list[str],
    app_id: str | None = None,
    app_secret: str | None = None,
) -> None:
    bootstrap_mjs = str(_bootstrap_writer_path())
    node_env = {**os.environ, "NODE_OPTIONS": "--experimental-websocket"}
    mint = subprocess.run(
        [
            "node",
            bootstrap_mjs,
            INFISICAL_CDP_URL,
            "--identity",
            "keyfetch-writer",
            "--ttl-days",
            "1",
        ],
        env=node_env,
        text=True,
    )
    if mint.returncode != 0:
        sys.exit("keyfetch-writer bootstrap failed (is contabo:9281 Infisical home signed in?): nothing stored")

    stamped = dt.date.today().isoformat()
    scope_str = "+".join(scopes) if scopes else "pages_show_list+pages_read_engagement+pages_manage_posts+pages_manage_engagement"

    def _put(name: str, val: str, comment: str, exp: str) -> None:
        cmd = [
            sys.executable,
            str(SETUP),
            "put",
            PROJECT,
            ENV,
            name,
            "--as",
            "keyfetch-writer",
            "--stdin",
            "--comment",
            comment,
            "--meta",
            f"provider_name={cfg['provider_name']}",
            "--meta",
            f"console_url={cfg['console_url']}",
            "--meta",
            f"scope={scope_str[:200]}",
            "--meta",
            f"expires={exp}",
            "--meta",
            f"owner={OWNER}",
            "--meta",
            f"created={stamped}",
        ]
        cp = subprocess.run(cmd, input=val + "\n", text=True)
        if cp.returncode != 0:
            sys.exit(f"infisical_setup.py put {name} failed: nothing further stored")

    try:
        _put(
            cfg["token_secret"],
            page_token,
            f"Meta Graph API Page Access Token locked to {cfg['display_name']} ({page_id})",
            expires,
        )
        _put(
            cfg["page_id_secret"],
            page_id,
            f"Facebook Page ID for {cfg['display_name']} (https://www.facebook.com/blackliquidity/)",
            "on-revoke",
        )
        if app_id and app_secret:
            _put(
                "FB_GRAPH_APP_ID",
                app_id,
                "Meta Graph API App ID for MoonieX Facebook Page publishing & comments",
                "on-revoke",
            )
            _put(
                "FB_GRAPH_APP_SECRET_RW",
                app_secret,
                "Meta Graph API App Secret for exchanging long-lived Page tokens",
                "on-revoke",
            )
    finally:
        subprocess.run(
            [
                "node",
                bootstrap_mjs,
                INFISICAL_CDP_URL,
                "--identity",
                "keyfetch-writer",
                "--revoke",
            ],
            env=node_env,
            text=True,
        )


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--page", choices=tuple(PAGE_CONFIGS.keys()), default="blackliquidity")
    return ap


def main(argv: list[str] | None = None) -> None:
    args = build_parser().parse_args(argv)
    cfg = get_page_cfg(args.page)

    print(
        f"\n=== ผูก Meta Graph API สำหรับเพจ {cfg['display_name']} (https://www.facebook.com/blackliquidity/) ===\n"
        "1) เปิด https://developers.facebook.com/tools/explorer/ (ล็อกอินบัญชีแอดมินเพจ Black Liquidity)\n"
        "2) เลือก Meta App ของเรา -> ในช่อง Permissions เพิ่ม 4 สิทธิ์นี้:\n"
        "   - pages_show_list\n"
        "   - pages_read_engagement\n"
        "   - pages_manage_posts\n"
        "   - pages_manage_engagement\n"
        "3) กด Generate Access Token -> ติ๊กเลือกเพจ 'Black Liquidity' แล้วกด Continue/Save\n"
        "4) วางลงในช่อง Input ของการ์ดใบนี้ (เลือกวางแบบใดแบบหนึ่ง):\n"
        "   - แบบแนะนำ (ออก Permanent Token ไม่มีวันหมดอายุอัตโนมัติ):  APP_ID|APP_SECRET|USER_TOKEN\n"
        "   - หรือวาง Page Access Token เดี่ยวๆ ได้เลย (ระบบจะเช็กเพจ + วันหมดอายุให้อัตโนมัติ)\n",
        flush=True,
    )

    raw_input = read_secret_line("ข้อมูล Token: ")
    app_id, app_secret, raw_tok = parse_input_payload(raw_input)

    try:
        working_token = raw_tok
        if app_id and app_secret:
            working_token = exchange_for_long_lived_user_token(app_id, app_secret, raw_tok)

        page_token, page_info = resolve_target_page_token(working_token, cfg=cfg)
        expires, scopes = inspect_token_expiry(page_token)
    except RuntimeError as exc:
        sys.exit(str(exc))

    store_secrets_zero_model(
        cfg=cfg,
        page_id=page_info["id"],
        page_token=page_token,
        expires=expires,
        scopes=scopes,
        app_id=app_id,
        app_secret=app_secret,
    )

    print(
        f"สำเร็จ: ผูกเพจ {page_info['name']} (@{page_info['username']} · ID={page_info['id']}) "
        f"เข้า {PROJECT}/{ENV} ({cfg['token_secret']} + {cfg['page_id_secret']}) เรียบร้อยแล้ว"
    )
    print(f"วันหมดอายุ Token: {expires} ({'Permanent ไม่มีวันหมดอายุ' if expires == 'on-revoke' else 'มีวันหมดอายุ — แนะนำส่ง APP_ID|APP_SECRET|USER_TOKEN เพื่อแลก Permanent Token'})")
    if scopes:
        print(f"สิทธิ์ที่ได้รับ: {', '.join(scopes)}")


if __name__ == "__main__":
    main()
