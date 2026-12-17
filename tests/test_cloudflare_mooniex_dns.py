"""Offline unit tests for `scripts/cloudflare-mooniex-dns.py`."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import urllib.request

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPT_PATH = ROOT / "scripts" / "cloudflare-mooniex-dns.py"


def _load_cf_mod():
    spec = importlib.util.spec_from_file_location("cloudflare_mooniex_dns", SCRIPT_PATH)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_cutover_mooniex_dns_replaces_only_apex_and_www_vercel_records_and_preserves_mx_and_subdomains(
    tmp_path: Path,
) -> None:
    cf = _load_cf_mod()
    deleted_ids: list[str] = []
    created_bodies: list[dict] = []

    existing_records = [
        {"id": "rec_a1", "type": "A", "name": "mooniex.com", "content": "64.29.17.1", "proxied": False, "ttl": 1},
        {"id": "rec_a2", "type": "A", "name": "mooniex.com", "content": "216.198.79.1", "proxied": False, "ttl": 1},
        {
            "id": "rec_cname_www",
            "type": "CNAME",
            "name": "www.mooniex.com",
            "content": "dcd8c5e5718ac6bd.vercel-dns-017.com",
            "proxied": False,
            "ttl": 1,
        },
        # Must NEVER be touched: MX, TXT, and terminal.mooniex.com!
        {"id": "rec_mx", "type": "MX", "name": "mooniex.com", "content": "smtp.google.com", "proxied": False, "ttl": 3600},
        {"id": "rec_txt", "type": "TXT", "name": "mooniex.com", "content": "v=spf1 include:_spf.google.com ~all"},
        {"id": "rec_term", "type": "A", "name": "terminal.mooniex.com", "content": "100.118.171.23", "proxied": False},
    ]

    def fake_transport(req: urllib.request.Request, _timeout: float) -> bytes:
        method = req.get_method()
        url = req.full_url
        if method == "GET" and "/zones?" in url:
            return json.dumps({"success": True, "result": [{"id": "zone_mx_123", "name": "mooniex.com"}]}).encode("utf-8")
        if method == "GET" and "/dns_records" in url:
            return json.dumps({"success": True, "result": existing_records}).encode("utf-8")
        if method == "DELETE" and "/dns_records/" in url:
            rec_id = url.rsplit("/", 1)[-1]
            deleted_ids.append(rec_id)
            return json.dumps({"success": True, "result": {"id": rec_id}}).encode("utf-8")
        if method == "POST" and url.endswith("/dns_records"):
            body = json.loads((req.data or b"{}").decode("utf-8"))
            created_bodies.append(body)
            return json.dumps({"success": True, "result": {"id": f"new_{body['name']}", **body}}).encode("utf-8")
        raise AssertionError(f"Unexpected Cloudflare API call: {method} {url}")

    zid = cf.resolve_zone_id("dummy-cf-val", transport=fake_transport)
    assert zid == "zone_mx_123"

    backup_file = tmp_path / "cf_backup.json"
    res = cf.cutover_mooniex_dns_records(
        token="dummy-cf-val",
        zone_id=zid,
        target_ip="194.233.80.26",
        backup_path=backup_file,
        transport=fake_transport,
    )

    # Deleted ONLY the 3 Vercel records; MX, TXT, and terminal.mooniex.com were untouched!
    assert deleted_ids == ["rec_a1", "rec_a2", "rec_cname_www"]
    assert len(created_bodies) == 2
    assert {b["name"] for b in created_bodies} == {"mooniex.com", "www.mooniex.com"}
    assert all(b["type"] == "A" and b["content"] == "194.233.80.26" and b["proxied"] is False for b in created_bodies)

    # Rollback backup JSON contains the 3 replaced records and zero token strings
    backup_raw = backup_file.read_text(encoding="utf-8")
    assert "dummy-cf-val" not in backup_raw
    backup_obj = json.loads(backup_raw)
    assert len(backup_obj["replaced_records"]) == 3


def test_cloudflare_error_redacts_secret_token() -> None:
    cf = _load_cf_mod()
    placeholder = "dummy-sensitive-cf-bearer"

    def err_transport(_req: urllib.request.Request, _timeout: float) -> bytes:
        return json.dumps({"success": False, "errors": [{"message": f"Invalid auth {placeholder}"}]}).encode("utf-8")

    with pytest.raises(cf.CloudflareCutoverError) as exc_info:
        cf.resolve_zone_id(placeholder, transport=err_transport)
    assert placeholder not in str(exc_info.value)
    assert "[REDACTED]" in str(exc_info.value)
