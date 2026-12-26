#!/usr/bin/env python3
"""One-time PKCE Google OAuth consent for MoonieX YouTube Data/Analytics/Reporting APIs.

Supports multiple hard-locked channels via `--channel {jadetally,blackliquidity}` (default: `jadetally`):
  - `jadetally`:      `@JadeTally` (`UCR_-P9I4Cyp5iDCltw7fk5w`) -> `YOUTUBE_JADETALLY_REFRESH_TOKEN_RW`
  - `blackliquidity`: `BLACK LIQUIDITY` (`@blackliquidityth` · `UCOAepnUB9kmEj75ofIrbgjg`, rebranded
                      from `TRADER UNCUT` under `pass.gob1@gmail.com`, Q-20261217-1831-3de6)
                      -> `YOUTUBE_BLACKLIQUIDITY_REFRESH_TOKEN_RW`

Runs on Contabo inside a Run Inbox card (--expects-input, timeout 1800 s). The CEO authorizes
the target channel from his phone and pastes the resulting `http://localhost:8765/?state=...&code=...`
redirect URL into the card's input box:

    python3 scripts/youtube-jadetally-auth.py --channel blackliquidity

Security & zero-secret guarantees (ALL_Rules_Secrets & CTO_Procedure_KeyFetch):
1. OAuth client credentials (`YOUTUBE_JADETALLY_CLIENT_ID_RW` / `YOUTUBE_JADETALLY_CLIENT_SECRET_RW`)
   are injected in memory via `tools/infisical_setup.py run Agents-Core prod --as contabo`.
2. The single-use redirect URL is read via `getpass.getpass` (echo off; Run Inbox also scrubs stdin).
3. Before writing anything to Infisical, `channels?part=snippet,statistics&mine=true` verifies that
   the token belongs strictly to the selected channel's locked Channel ID.
4. `keyfetch-writer` is minted just-in-time through `contabo:9281` (`bootstrap_setup_identity.mjs`),
   the channel's `YOUTUBE_<CHANNEL>_REFRESH_TOKEN_RW` is piped on `--stdin` into `Agents-Core/prod`,
   and `keyfetch-writer` is revoked immediately in `finally`. No secret or token ever touches stdout/disk.
"""
from __future__ import annotations

import argparse
import base64
import datetime as dt
import getpass
import hashlib
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
from typing import Any
import urllib.error
import urllib.parse
import urllib.request

ROOT = Path(__file__).resolve().parent.parent
SETUP = ROOT / "tools" / "infisical_setup.py"
CONTABO_CORE = Path("/opt/MoonieXHQ/Agents/Core")


def _bootstrap_writer_path() -> Path:
    local = ROOT / "scripts" / "infisical" / "bootstrap_setup_identity.mjs"
    if local.is_file():
        return local
    return CONTABO_CORE / "scripts" / "infisical" / "bootstrap_setup_identity.mjs"


PROJECT, ENV = "Agents-Core", "prod"
CLIENT_NAMES = ("YOUTUBE_JADETALLY_CLIENT_ID_RW", "YOUTUBE_JADETALLY_CLIENT_SECRET_RW")

JADETALLY_CHANNEL_ID = "UCR_-P9I4Cyp5iDCltw7fk5w"
JADETALLY_HANDLE = "@JadeTally"
TOKEN_NAME = "YOUTUBE_JADETALLY_REFRESH_TOKEN_RW"

BLACKLIQUIDITY_CHANNEL_ID = "UCOAepnUB9kmEj75ofIrbgjg"
BLACKLIQUIDITY_HANDLE = "@blackliquidityth"
BLACKLIQUIDITY_TOKEN_NAME = "YOUTUBE_BLACKLIQUIDITY_REFRESH_TOKEN_RW"

CHANNEL_CONFIGS: dict[str, dict[str, str]] = {
    "jadetally": {
        "channel_id": JADETALLY_CHANNEL_ID,
        "handle": JADETALLY_HANDLE,
        "display_name": "Jade Tally",
        "chooser_hint": "Brand Account 'Jade Tally' (@JadeTally)",
        "token_name": TOKEN_NAME,
        "provider_name": "google-oauth-moonez-project-youtube-jadetally",
    },
    "blackliquidity": {
        "channel_id": BLACKLIQUIDITY_CHANNEL_ID,
        "handle": BLACKLIQUIDITY_HANDLE,
        "display_name": "BLACK LIQUIDITY",
        "chooser_hint": "บัญชี pass.gob1@gmail.com แล้วเลือกช่อง 'BLACK LIQUIDITY' (@blackliquidityth · UCOAepnUB9kmEj75ofIrbgjg)",
        "token_name": BLACKLIQUIDITY_TOKEN_NAME,
        "provider_name": "google-oauth-moonez-project-youtube-blackliquidity",
    },
}

SCOPES = (
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube.force-ssl",
    "https://www.googleapis.com/auth/yt-analytics.readonly",
    "https://www.googleapis.com/auth/yt-analytics-monetary.readonly",
)
REQUIRED_SCOPE_SUFFIXES = (
    "youtube.upload",
    "youtube.force-ssl",
    "yt-analytics.readonly",
)

REDIRECT = "http://localhost:8765/"
AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
CHANNELS_MINE_URL = "https://www.googleapis.com/youtube/v3/channels?part=snippet,statistics&mine=true"
ANALYTICS_PROBE_URL = "https://youtubeanalytics.googleapis.com/v2/reports"
REPORTING_PROBE_URL = "https://youtubereporting.googleapis.com/v1/jobs"
INFISICAL_CDP_URL = "http://127.0.0.1:9281"
OWNER = "cto"


def get_channel_config(channel: str = "jadetally") -> dict[str, str]:
    key = (channel or "jadetally").strip().lower()
    if key not in CHANNEL_CONFIGS:
        sys.exit(f"Unknown --channel {channel!r}; expected one of {sorted(CHANNEL_CONFIGS)}")
    return CHANNEL_CONFIGS[key]


def resolve_expected_channel_id(channel: str, channel_id_override: str | None = None) -> str:
    cfg = get_channel_config(channel)
    locked = cfg["channel_id"]
    if channel_id_override and channel_id_override != locked:
        if channel.strip().lower() != "jadetally":
            sys.exit(
                f"HARD CHANNEL LOCK REFUSED: --channel {channel} is locked to {locked}, "
                f"cannot override with {channel_id_override!r}"
            )
        return channel_id_override
    return locked


def consent_url(client_id: str, state: str, verifier: str) -> str:
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    return AUTH_URL + "?" + urllib.parse.urlencode(
        {
            "client_id": client_id,
            "redirect_uri": REDIRECT,
            "response_type": "code",
            "scope": " ".join(SCOPES),
            "access_type": "offline",
            "prompt": "select_account consent",
            "state": state,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        }
    )


def code_from_redirect(pasted: str, state: str) -> str:
    """Extract authorization `code` from redirect URL or exit with a safe non-secret reason."""
    q = urllib.parse.parse_qs(urllib.parse.urlparse(pasted.strip()).query)
    if "error" in q:
        sys.exit(f"Google answered {q['error'][0]!r}: nothing stored")
    if q.get("state", [""])[0] != state:
        sys.exit("that address is not from this link (state differs): run the card again")
    if not q.get("code", [""])[0]:
        sys.exit("no code in that address: copy the whole address bar after pressing Allow")
    return q["code"][0]


def http_json(method: str, url: str, *, data: bytes | None = None, headers: dict[str, str] | None = None) -> dict[str, Any]:
    req = urllib.request.Request(url, data=data, headers=headers or {}, method=method)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.load(resp)
    except urllib.error.HTTPError as exc:
        try:
            body = json.load(exc)
            err = body.get("error")
        except Exception:
            err = None
        if isinstance(err, dict):
            code = err.get("status") or err.get("message", "")[:80]
        else:
            code = str(err or "")[:80]
        host = urllib.parse.urlparse(url).netloc
        raise RuntimeError(f"{host} refused: HTTP {exc.code} {code}".rstrip()) from None


def read_redirect_line(prompt: str) -> str:
    try:
        return getpass.getpass(prompt)
    except (OSError, EOFError):
        return sys.stdin.readline()


def ensure_client_exists() -> None:
    for name in CLIENT_NAMES:
        have = subprocess.run(
            [sys.executable, str(SETUP), "last4", PROJECT, ENV, name, "--as", "contabo"],
            capture_output=True,
            text=True,
        )
        if have.returncode != 0:
            sys.exit(f"Missing {name} in {PROJECT}/{ENV}: copy OAuth client into Infisical first")


def verify_youtube_channel(
    access_token: str,
    expected_channel_id: str,
    *,
    channel: str = "jadetally",
) -> dict[str, str]:
    cfg = get_channel_config(channel)
    payload = http_json(
        "GET",
        CHANNELS_MINE_URL,
        headers={"authorization": f"Bearer {access_token}"},
    )
    items = payload.get("items") or []
    if not items:
        sys.exit(
            f"บัญชีที่เลือกไม่มีช่อง YouTube (items=0) — ยังไม่ได้บันทึกกุญแจ กรุณากดรันการ์ดใหม่แล้วเลือก {cfg['chooser_hint']}"
        )
    ch = items[0]
    cid = str(ch.get("id") or "")
    sn = ch.get("snippet") or {}
    st = ch.get("statistics") or {}
    title = str(sn.get("title") or "")
    handle = str(sn.get("customUrl") or "")
    if cid != expected_channel_id:
        sys.exit(
            f"เลือกผิดช่อง: ได้ช่อง {title!r} ({handle or 'no-handle'} · {cid}) "
            f"ไม่ใช่ {cfg['display_name']} ({expected_channel_id}) — ยังไม่ได้บันทึกกุญแจ "
            f"กรุณารันการ์ดใหม่แล้วเลือก {cfg['chooser_hint']}"
        )
    return {
        "id": cid,
        "title": title,
        "custom_url": handle,
        "subscribers": str(st.get("subscriberCount") or "0"),
        "videos": str(st.get("videoCount") or "0"),
        "views": str(st.get("viewCount") or "0"),
    }


def verify_jadetally_channel(access_token: str, expected_channel_id: str) -> dict[str, str]:
    """Backward-compatible alias for `verify_youtube_channel(..., channel='jadetally')`."""
    return verify_youtube_channel(access_token, expected_channel_id, channel="jadetally")


def probe_optional_apis(access_token: str) -> dict[str, str]:
    headers = {"authorization": f"Bearer {access_token}"}
    today = dt.date.today()
    start = (today - dt.timedelta(days=28)).isoformat()
    end = today.isoformat()
    analytics_url = (
        ANALYTICS_PROBE_URL
        + "?"
        + urllib.parse.urlencode(
            {
                "ids": "channel==MINE",
                "startDate": start,
                "endDate": end,
                "metrics": "views,estimatedMinutesWatched",
            }
        )
    )
    statuses: dict[str, str] = {}
    try:
        http_json("GET", analytics_url, headers=headers)
        statuses["youtube_analytics_v2"] = "OK"
    except RuntimeError as exc:
        statuses["youtube_analytics_v2"] = str(exc)

    try:
        http_json("GET", REPORTING_PROBE_URL, headers=headers)
        statuses["youtube_reporting_v1"] = "OK"
    except RuntimeError as exc:
        statuses["youtube_reporting_v1"] = str(exc)
    return statuses


def build_infisical_put_command(
    *,
    channel: str,
    expected_channel_id: str,
    expires: str,
    today: str | None = None,
) -> list[str]:
    cfg = get_channel_config(channel)
    stamped = today or dt.date.today().isoformat()
    return [
        sys.executable,
        str(SETUP),
        "put",
        PROJECT,
        ENV,
        cfg["token_name"],
        "--as",
        "keyfetch-writer",
        "--stdin",
        "--comment",
        f"YouTube OAuth refresh token locked to {cfg['handle']} ({expected_channel_id}) for tools/yt_jadetally.py --channel {channel}",
        "--meta",
        f"provider_name={cfg['provider_name']}",
        "--meta",
        "console_url=https://myaccount.google.com/connections",
        "--meta",
        "scope=youtube.upload+youtube.force-ssl+yt-analytics.readonly+yt-analytics-monetary.readonly",
        "--meta",
        f"expires={expires}",
        "--meta",
        f"owner={OWNER}",
        "--meta",
        f"created={stamped}",
    ]


def store_refresh_token_zero_model(
    refresh_token: str,
    *,
    expires: str,
    expected_channel_id: str,
    channel: str = "jadetally",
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

    try:
        put_cmd = build_infisical_put_command(
            channel=channel,
            expected_channel_id=expected_channel_id,
            expires=expires,
        )
        put = subprocess.run(
            put_cmd,
            input=refresh_token + "\n",
            text=True,
        )
        if put.returncode != 0:
            sys.exit("infisical_setup.py put failed: nothing stored")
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


def consent(expected_channel_id: str = JADETALLY_CHANNEL_ID, *, channel: str = "jadetally") -> None:
    cfg = get_channel_config(channel)
    cid, csec = (os.environ.get(n, "").strip() for n in CLIENT_NAMES)
    if not cid or not csec:
        sys.exit(f"{' / '.join(CLIENT_NAMES)} missing from environment: run via infisical_setup.py")

    state, verifier = secrets.token_urlsafe(16), secrets.token_urlsafe(64)
    print("\n1) เปิดลิงก์นี้บนมือถือ (กดค้างแล้วคัดลอกไปเปิดใน Safari/Chrome):\n")
    print(consent_url(cid, state, verifier))
    print(
        f"\n2) เลือก {cfg['chooser_hint']}"
        "\n   - ถ้า Google เตือนว่าแอปยังไม่ได้ยืนยัน: กด ขั้นสูง (Advanced) -> ไปต่อ (Go to make.com)"
        "\n   - กด อนุญาต / Continue จนครบ"
        "\n3) หน้าเว็บจะเด้งไป http://localhost:8765/... (ขึ้นว่าโหลดไม่ได้ = ปกติ!)"
        "\n   คัดลอก URL ทั้งบรรทัดจากแถบที่อยู่ด้านบน"
        "\n4) วาง URL ในช่อง Input ของการ์ดใบนี้แล้วกดส่ง (ตัวอักษรจะซ่อนอัตโนมัติ)\n",
        flush=True,
    )

    code = code_from_redirect(read_redirect_line("ที่อยู่: "), state)
    try:
        tok = http_json(
            "POST",
            TOKEN_URL,
            data=urllib.parse.urlencode(
                {
                    "client_id": cid,
                    "client_secret": csec,
                    "code": code,
                    "code_verifier": verifier,
                    "redirect_uri": REDIRECT,
                    "grant_type": "authorization_code",
                }
            ).encode("utf-8"),
            headers={"content-type": "application/x-www-form-urlencoded"},
        )
    except RuntimeError as exc:
        sys.exit(str(exc))

    granted = str(tok.get("scope") or "")
    missing = [s for s in REQUIRED_SCOPE_SUFFIXES if s not in granted]
    if missing:
        sys.exit(f"Google did not grant required scopes ({', '.join(missing)}): nothing stored, run again")

    refresh_token = str(tok.get("refresh_token") or "").strip()
    if not refresh_token:
        sys.exit("Google returned no refresh_token: remove the app at myaccount.google.com/connections and run again")

    try:
        channel_info = verify_youtube_channel(
            str(tok.get("access_token") or ""),
            expected_channel_id,
            channel=channel,
        )
    except RuntimeError as exc:
        sys.exit(str(exc))

    testing = "refresh_token_expires_in" in tok
    expires = (dt.date.today() + dt.timedelta(days=6)).isoformat() if testing else "on-revoke"

    store_refresh_token_zero_model(
        refresh_token,
        expires=expires,
        expected_channel_id=expected_channel_id,
        channel=channel,
    )

    probes = probe_optional_apis(str(tok.get("access_token") or ""))
    print(
        f"สำเร็จ: ผูกช่อง {channel_info['title']} ({channel_info['custom_url']} · {channel_info['id']}) "
        f"เข้า {PROJECT}/{ENV} {cfg['token_name']} เรียบร้อยแล้ว"
    )
    print(
        f"สถานะช่อง: subscribers={channel_info['subscribers']} · videos={channel_info['videos']} · views={channel_info['views']}"
    )
    print(
        f"สถานะ API: data_v3=OK · analytics_v2={probes['youtube_analytics_v2']} · reporting_v1={probes['youtube_reporting_v1']}"
    )
    if testing:
        print(
            "คำเตือน: OAuth Consent Screen ของโปรเจกต์ moonez-project ยังอยู่โหมด Testing (หมดอายุใน 7 วัน) "
            "— ต้องสลับเป็น In production แล้วออก token ใหม่"
        )


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument(
        "--channel",
        choices=tuple(CHANNEL_CONFIGS.keys()),
        default="jadetally",
        help="Target YouTube channel profile (default: jadetally)",
    )
    ap.add_argument("--channel-id", default=None, help="Optional locked Channel ID override (jadetally only)")
    ap.add_argument("--inner", action="store_true", help=argparse.SUPPRESS)
    return ap


def main(argv: list[str] | None = None) -> None:
    args = build_parser().parse_args(argv)
    expected_id = resolve_expected_channel_id(args.channel, args.channel_id)
    if args.inner:
        consent(expected_id, channel=args.channel)
        return
    ensure_client_exists()
    os.execv(
        sys.executable,
        [
            sys.executable,
            str(SETUP),
            "run",
            PROJECT,
            ENV,
            "--as",
            "contabo",
            "--",
            sys.executable,
            str(Path(__file__).resolve()),
            "--inner",
            "--channel",
            args.channel,
            "--channel-id",
            expected_id,
        ],
    )


if __name__ == "__main__":
    main()
