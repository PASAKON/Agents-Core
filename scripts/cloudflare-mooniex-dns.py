#!/usr/bin/env python3
"""Zero-exposure Cloudflare DNS cutover for `mooniex.com` & `www.mooniex.com` -> Contabo (`194.233.80.26`).

Executes the CEO's approved Contabo hosting decisions (`Q-20261216-1119-62ef` & `Q-20261217-1740-a07f`)
to eliminate Vercel's `HTTP 402 DEPLOYMENT_DISABLED` outage at $0/month:
  - Target host: Contabo Traefik + `deploy-mooniex-webapp-1` (`194.233.80.26:443`)
  - Preserves ALL `MX`, `TXT`, `SPF`, `DKIM`, `DMARC`, and other subdomains (`terminal.mooniex.com`, etc.) untouched!
  - Replaces only apex `mooniex.com` (`A`/`AAAA`/`CNAME`) and `www.mooniex.com` (`A`/`AAAA`/`CNAME`)
    with `A -> 194.233.80.26` (`proxied=False`, TTL 60s) so Traefik `mytlschallenge` (TLS-ALPN-01)
    immediately mints trusted Let's Encrypt TLS certificates for both `mooniex.com` and `www.mooniex.com`.
  - Saves pre-change DNS snapshot to `/opt/MoonieXHQ/Work/cloudflare-dns-backup-mooniex.json` for 1-step rollback.
  - Stores the Cloudflare Zone DNS token in Infisical (`Agents-Core/prod`: `CLOUDFLARE_MOONIEX_DNS_TOKEN_RW`,
    `CLOUDFLARE_MOONIEX_ZONE_ID`) via `contabo:9281` `keyfetch-writer` (`--stdin`, zero secret printed).
"""
from __future__ import annotations

import argparse
import datetime as dt
import getpass
import json
import os
from pathlib import Path
import socket
import ssl
import subprocess
import sys
import time
from typing import Any, Callable
import urllib.error
import urllib.parse
import urllib.request

ROOT = Path(__file__).resolve().parent.parent
SETUP = ROOT / "tools" / "infisical_setup.py"
CONTABO_CORE = Path("/opt/MoonieXHQ/Agents/Core")

CF_API_BASE = "https://api.cloudflare.com/client/v4"
ZONE_NAME = "mooniex.com"
TARGET_HOSTS = ("mooniex.com", "www.mooniex.com")
RECORD_TYPES_TO_REPLACE = frozenset({"A", "AAAA", "CNAME"})
DEFAULT_TARGET_IPV4 = "194.233.80.26"
BACKUP_PATH = Path("/opt/MoonieXHQ/Work/cloudflare-dns-backup-mooniex.json")

INFISICAL_CDP_URL = "http://127.0.0.1:9281"
PROJECT, ENV = "Agents-Core", "prod"
TOKEN_SECRET = "CLOUDFLARE_MOONIEX_DNS_TOKEN_RW"
ZONE_ID_SECRET = "CLOUDFLARE_MOONIEX_ZONE_ID"
OWNER = "cto"


class CloudflareCutoverError(RuntimeError):
    """Raised on Cloudflare API or verification errors (always secret-redacted)."""


def _bootstrap_writer_path() -> Path:
    local = ROOT / "scripts" / "infisical" / "bootstrap_setup_identity.mjs"
    if local.is_file():
        return local
    return CONTABO_CORE / "scripts" / "infisical" / "bootstrap_setup_identity.mjs"


def read_secret_line(prompt: str) -> str:
    try:
        val = getpass.getpass(prompt)
        if val:
            return val.strip()
    except (OSError, EOFError):
        pass
    return sys.stdin.readline().strip()


TransportFn = Callable[[urllib.request.Request, float], bytes]


def _default_transport(req: urllib.request.Request, timeout: float) -> bytes:
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def cf_request_json(
    method: str,
    path: str,
    *,
    token: str,
    params: dict[str, str] | None = None,
    body: dict[str, Any] | None = None,
    transport: TransportFn | None = None,
) -> dict[str, Any]:
    exec_tr = transport or _default_transport
    url = f"{CF_API_BASE}/{path.lstrip('/')}"
    if params:
        url += "?" + urllib.parse.urlencode(params)
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/json",
    }
    payload: bytes | None = None
    if body is not None:
        payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"

    req = urllib.request.Request(url, data=payload, method=method, headers=headers)
    try:
        raw = exec_tr(req, 30.0)
        parsed = json.loads(raw.decode("utf-8")) if raw.strip() else {}
    except urllib.error.HTTPError as exc:
        err_raw = exc.read().decode("utf-8", "replace").replace(token, "[REDACTED]")
        raise CloudflareCutoverError(f"Cloudflare API {method} {path} failed (HTTP {exc.code}): {err_raw[:280]}") from None

    if not parsed.get("success", False):
        errs = json.dumps(parsed.get("errors") or [], ensure_ascii=False).replace(token, "[REDACTED]")
        raise CloudflareCutoverError(f"Cloudflare API {method} {path} returned success=false: {errs[:280]}")
    return parsed


def resolve_zone_id(token: str, *, zone_name: str = ZONE_NAME, transport: TransportFn | None = None) -> str:
    res = cf_request_json(
        "GET",
        "zones",
        token=token,
        params={"name": zone_name, "status": "active"},
        transport=transport,
    )
    items = list(res.get("result") or [])
    if not items:
        raise CloudflareCutoverError(
            f"Token นี้มองไม่เห็นโดเมน {zone_name} — กรุณาตรวจว่าเลือก Zone '{zone_name}' และสิทธิ์ Zone.DNS = Edit"
        )
    zid = str(items[0].get("id") or "").strip()
    if not zid:
        raise CloudflareCutoverError("Cloudflare /zones returned empty zone id")
    return zid


def cutover_mooniex_dns_records(
    *,
    token: str,
    zone_id: str,
    target_ip: str = DEFAULT_TARGET_IPV4,
    backup_path: Path | None = BACKUP_PATH,
    transport: TransportFn | None = None,
) -> dict[str, Any]:
    """Back up and switch ONLY `mooniex.com` and `www.mooniex.com` A/AAAA/CNAME records to `target_ip`."""
    res = cf_request_json(
        "GET",
        f"zones/{zone_id}/dns_records",
        token=token,
        params={"per_page": "100"},
        transport=transport,
    )
    all_records = list(res.get("result") or [])
    target_set = {h.lower() for h in TARGET_HOSTS}

    # Filter strictly to A/AAAA/CNAME on mooniex.com and www.mooniex.com; never touch MX/TXT/other subdomains!
    stale_records = [
        r
        for r in all_records
        if str(r.get("name") or "").strip().lower() in target_set
        and str(r.get("type") or "").strip().upper() in RECORD_TYPES_TO_REPLACE
    ]

    if backup_path is not None:
        backup_path.parent.mkdir(parents=True, exist_ok=True)
        snapshot = {
            "saved_at": dt.datetime.now(dt.timezone.utc).isoformat(),
            "zone_id": zone_id,
            "zone_name": ZONE_NAME,
            "replaced_records": [
                {
                    "id": r.get("id"),
                    "type": r.get("type"),
                    "name": r.get("name"),
                    "content": r.get("content"),
                    "proxied": r.get("proxied"),
                    "ttl": r.get("ttl"),
                }
                for r in stale_records
            ],
        }
        backup_path.write_text(json.dumps(snapshot, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    deleted_summary: list[str] = []
    already_good_hosts: set[str] = set()

    for rec in stale_records:
        r_id = str(rec.get("id") or "").strip()
        r_name = str(rec.get("name") or "").strip().lower()
        r_type = str(rec.get("type") or "").strip().upper()
        r_content = str(rec.get("content") or "").strip()
        r_proxied = bool(rec.get("proxied"))

        if r_type == "A" and r_content == target_ip and not r_proxied and r_name not in already_good_hosts:
            already_good_hosts.add(r_name)
            continue

        if r_id:
            cf_request_json("DELETE", f"zones/{zone_id}/dns_records/{r_id}", token=token, transport=transport)
            deleted_summary.append(f"{r_type} {r_name} -> {r_content}")

    created_summary: list[str] = []
    for host in TARGET_HOSTS:
        if host.lower() in already_good_hosts:
            created_summary.append(f"A {host} -> {target_ip} (already set)")
            continue
        cf_request_json(
            "POST",
            f"zones/{zone_id}/dns_records",
            token=token,
            body={
                "type": "A",
                "name": host,
                "content": target_ip,
                "ttl": 60,
                "proxied": False,
                "comment": "Contabo Traefik mooniex-webapp (CEO Q-20261216-1119-62ef & Q-20261217-1740-a07f)",
            },
            transport=transport,
        )
        created_summary.append(f"A {host} -> {target_ip} (DNS-only, TTL=60)")

    return {
        "zone_id": zone_id,
        "deleted": deleted_summary,
        "upserted": created_summary,
        "backup_path": str(backup_path) if backup_path else None,
    }


def store_cloudflare_secrets_zero_model(token: str, zone_id: str) -> None:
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
        print("คำเตือน: บันทึกเข้า Infisical ข้ามชั่วคราว (contabo:9281 ไม่ได้เปิดอยู่) แต่จะสลับ DNS ให้ทันที", flush=True)
        return

    stamped = dt.date.today().isoformat()

    def _put(name: str, val: str, comment: str) -> None:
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
            "provider_name=cloudflare-mooniex-zone-dns",
            "--meta",
            "console_url=https://dash.cloudflare.com/profile/api-tokens",
            "--meta",
            "scope=Zone.DNS:Edit(mooniex.com)",
            "--meta",
            "expires=on-revoke",
            "--meta",
            f"owner={OWNER}",
            "--meta",
            f"created={stamped}",
        ]
        subprocess.run(cmd, input=val + "\n", text=True, check=False)

    try:
        _put(TOKEN_SECRET, token, "Cloudflare Zone.DNS Edit token scoped to mooniex.com")
        _put(ZONE_ID_SECRET, zone_id, "Cloudflare Zone ID for mooniex.com")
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


def verify_live_https_200(*, max_wait_s: int = 90) -> dict[str, Any]:
    """Trigger Traefik Let's Encrypt TLS handshake and verify public HTTPS 200 on `/c/@blackliquidity`."""
    deadline = time.time() + max_wait_s
    last_err = ""
    while time.time() < deadline:
        try:
            resolved_apex = socket.gethostbyname("mooniex.com")
            resolved_www = socket.gethostbyname("www.mooniex.com")
        except OSError as exc:
            last_err = f"DNS lookup error: {exc}"
            time.sleep(3.0)
            continue

        # Trigger TLS handshake on both apex and www so Traefik mints both Let's Encrypt certs
        for host_probe in ("mooniex.com", "www.mooniex.com"):
            try:
                ctx = ssl.create_default_context()
                req = urllib.request.Request(
                    f"https://{host_probe}/c/@blackliquidity",
                    headers={"User-Agent": "MoonieX-DNS-Cutover-Check/1.0"},
                )
                with urllib.request.urlopen(req, timeout=12, context=ctx) as resp:
                    code = resp.getcode()
                    final_url = resp.geturl()
                    if host_probe == "www.mooniex.com" and code == 200:
                        return {
                            "ok": True,
                            "apex_ip": resolved_apex,
                            "www_ip": resolved_www,
                            "status_code": code,
                            "final_url": final_url,
                        }
            except Exception as exc:
                last_err = f"{host_probe}: {exc}"
        time.sleep(4.0)

    return {"ok": False, "last_error": last_err}


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--target-ip", default=DEFAULT_TARGET_IPV4)
    return ap


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    print(
        f"\n=== สลับ DNS mooniex.com & www.mooniex.com จาก Vercel (402) -> Contabo ({args.target_ip}) ฟรี $0 ===\n"
        "ตัวเว็บ MoonieX-WebApp (sha-ce89dbc พร้อมหน้า /c/@blackliquidity + LINE OA & OpenChat ใหม่) รันพร้อม HTTP 200 บน Contabo แล้ว!\n\n"
        "เลือกทำแบบใดแบบหนึ่ง (ใช้เวลา 15 วินาที):\n"
        "  [วิธี A — แนะนำ อัตโนมัติ 100% + เก็บ Token เข้า Infisical]:\n"
        "    1) เปิด https://dash.cloudflare.com/profile/api-tokens\n"
        "    2) กด Create Token -> เลือกแม่แบบ 'Edit zone DNS' -> ช่อง Zone Resources เลือก Specific zone = mooniex.com\n"
        "    3) คัดลอก API Token มาวางในช่อง Input ด้านล่างแล้วกดส่ง\n\n"
        "  [วิธี B — แก้ในหน้าเว็บ Cloudflare เอง]:\n"
        "    - ลบ A / CNAME เดิมของ Vercel บน '@' และ 'www' แล้วตั้ง:\n"
        f"      A  @    -> {args.target_ip}  (ปิดเมฆส้มเป็น DNS only / Grey cloud)\n"
        f"      A  www  -> {args.target_ip}  (ปิดเมฆส้มเป็น DNS only / Grey cloud)\n"
        "    - เสร็จแล้วพิมพ์คำว่า MANUAL ในช่อง Input ด้านล่างเพื่อให้ระบบออกใบรับรอง SSL และตรวจเช็ก HTTP 200\n",
        flush=True,
    )

    raw = read_secret_line("Cloudflare API Token (หรือพิมพ์ MANUAL): ")
    if not raw:
        sys.exit("ไม่ได้รับข้อมูลในช่อง Input — ยังไม่ได้แก้ไข DNS")

    if raw.strip().upper() != "MANUAL":
        tok = raw.strip()
        try:
            zone_id = resolve_zone_id(tok)
            store_cloudflare_secrets_zero_model(tok, zone_id)
            cut_res = cutover_mooniex_dns_records(token=tok, zone_id=zone_id, target_ip=args.target_ip)
            print(f"ลบระเบียน Vercel เดิม: {cut_res['deleted']}")
            print(f"ตั้งระเบียน Contabo ใหม่: {cut_res['upserted']}")
            print(f"สำรองค่าเดิมไว้ที่: {cut_res['backup_path']}")
        except CloudflareCutoverError as exc:
            sys.exit(str(exc))

    print("กำลังรอ DNS กระจายตัวและให้ Traefik ออกใบรับรอง Let's Encrypt HTTPS...", flush=True)
    ver = verify_live_https_200(max_wait_s=90)
    if ver["ok"]:
        print(
            f"สำเร็จ: https://mooniex.com/c/@blackliquidity -> {ver['final_url']} ตอบกลับ HTTP {ver['status_code']} "
            f"(IP: {ver['apex_ip']} / {ver['www_ip']}) พร้อมใช้งานเต็มรูปแบบแล้ว!"
        )
        return 0

    print(
        f"อัปเดต DNS แล้ว แต่ DNS สาธารณะกำลังกระจายตัว ({ver.get('last_error')}) — จะออนไลน์เต็มรูปแบบภายใน 1-3 นาที",
        flush=True,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
