#!/usr/bin/env python3
"""tools/ios_app_icons.py — Official iOS App Store icon registry, 30-day freshness checker, and data-URI emitter.

Governs trademark-safe official iOS App Store icons across MYPASAKON, BLACK LIQUIDITY,
and other MoonieX channels (skill: CMO_Standard_IOSAppIcons).

Key invariants (CEO rulings 2026-12-17):
1. Official Apple App Store 512x512 icons ONLY, pinned by verified Apple `trackId` + `sellerName`
   (never trust unpinned country=us keyword search — e.g. searching "Exness" on country=us returns
   fake clone apps because Exness Global Limited publishes on country=th).
2. Dated filename standard: `(<AppName>-iOS-512)_(<DD-MM-YYYY>).jpg` + `IOS_ICONS_MANIFEST.json`.
3. Mandatory 30-day freshness check (`check` / `data-uri`): whenever an icon's `verified_date` is
   >= 30 days old at edit time, query `https://itunes.apple.com/lookup?id=<trackId>&country=<country>`
   live. If MD5 is unchanged, bump `verified_date` + `refresh_after` (+30d). If the brand updated its
   icon, write a NEW dated file without deleting old dated versions (CXO_Rules_GDrive_Filing Rule 11)
   and mark `needs_drive_sync=True`.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import sys
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Dict, Optional

HQ_ROOT = Path(__file__).resolve().parents[3]
PRIMARY_SHARED_DIR = HQ_ROOT / "Assets" / "MoonieX" / "IOSAppIcons"
FALLBACK_STAGING_DIR = HQ_ROOT / "Assets" / "BlackLiquidity" / "ios-app-icons"
MANIFEST_NAME = "IOS_ICONS_MANIFEST.json"
MAX_AGE_DAYS_DEFAULT = 30

# Pinned official Apple App Store trackIds & expected seller substrings (verified 2026-12-17).
OFFICIAL_REGISTRY: Dict[str, Dict[str, Any]] = {
    "XM": {
        "track_id": 1072084799,
        "country": "th",
        "expected_seller": "Trading Point",
        "legacy_alias": "xm_appstore_512.jpg",
    },
    "Exness": {
        "track_id": 1359763701,
        "country": "th",
        "expected_seller": "Exness Global",
        "legacy_alias": "exness_appstore_512.jpg",
    },
    "Bitunix": {
        "track_id": 6446243957,
        "country": "th",
        "expected_seller": "UCC Technologies",
        "legacy_alias": "bitunix_appstore_512.jpg",
    },
    "MT5": {
        "track_id": 413251709,
        "country": "th",
        "expected_seller": "MetaQuotes",
        "legacy_alias": "mt5_appstore_512.jpg",
    },
    "MT4": {
        "track_id": 496212596,
        "country": "th",
        "expected_seller": "MetaQuotes",
        "legacy_alias": "mt4_appstore_512.jpg",
    },
    "TradingView": {
        "track_id": 1205990992,
        "country": "th",
        "expected_seller": "TradingView",
        "legacy_alias": "tradingview_appstore_512.jpg",
    },
    "TikTok": {
        "track_id": 1235601864,
        "country": "th",
        "expected_seller": "TIKTOK",
        "legacy_alias": "tiktok_appstore_512.jpg",
    },
    "LINE": {
        "track_id": 443904275,
        "country": "th",
        "expected_seller": "LY Corporation",
        "legacy_alias": "line_appstore_512.jpg",
    },
    "Facebook": {
        "track_id": 284882215,
        "country": "th",
        "expected_seller": "Meta Platforms",
        "legacy_alias": "facebook_appstore_512.jpg",
    },
    "Instagram": {
        "track_id": 389801252,
        "country": "th",
        "expected_seller": "Instagram",
        "legacy_alias": "instagram_appstore_512.jpg",
    },
    "YouTube": {
        "track_id": 544007664,
        "country": "th",
        "expected_seller": "Google",
        "legacy_alias": "youtube_appstore_512.jpg",
    },
    "Telegram": {
        "track_id": 686449807,
        "country": "th",
        "expected_seller": "Telegram",
        "legacy_alias": "telegram_appstore_512.jpg",
    },
    "ChatGPT": {
        "track_id": 6448311069,
        "country": "th",
        "expected_seller": "OpenAI",
        "legacy_alias": "chatgpt_appstore_512.jpg",
    },
    "Claude": {
        "track_id": 6473753684,
        "country": "th",
        "expected_seller": "Anthropic",
        "legacy_alias": "claude_appstore_512.jpg",
    },
}


def resolve_icon_dir(explicit: Optional[str] = None) -> Path:
    if explicit:
        return Path(explicit).expanduser().resolve()
    if PRIMARY_SHARED_DIR.exists():
        return PRIMARY_SHARED_DIR
    return FALLBACK_STAGING_DIR


def dated_filename(app_name: str, d: date) -> str:
    return f"({app_name}-iOS-512)_({d.strftime('%d-%m-%Y')}).jpg"


def md5_bytes(data: bytes) -> str:
    return hashlib.md5(data).hexdigest()


def load_manifest(icon_dir: Path) -> Dict[str, Any]:
    mpath = icon_dir / MANIFEST_NAME
    if mpath.exists():
        return json.loads(mpath.read_text(encoding="utf-8"))
    return {
        "schema_version": 1,
        "drive_folder_path": "ALL DRAFT/ASSETS/ALL Assets/iOS App Icons",
        "drive_parent_all_assets_id": "1GGow7ah2IGPymXC1Tz31Aqifdsi8NGNm",
        "drive_folder_id": None,
        "max_age_days": MAX_AGE_DAYS_DEFAULT,
        "icons": {},
    }


def save_manifest(icon_dir: Path, manifest: Dict[str, Any]) -> None:
    icon_dir.mkdir(parents=True, exist_ok=True)
    mpath = icon_dir / MANIFEST_NAME
    mpath.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def lookup_itunes_by_id(track_id: int, country: str = "th") -> Dict[str, Any]:
    url = f"https://itunes.apple.com/lookup?id={track_id}&country={urllib.parse.quote(country)}"
    req = urllib.request.Request(url, headers={"User-Agent": "MoonieX-iOSIconChecker/1.0"})
    with urllib.request.urlopen(req, timeout=15) as resp:
        payload = json.loads(resp.read().decode("utf-8"))
    results = payload.get("results") or []
    if not results:
        raise RuntimeError(f"Apple App Store lookup returned 0 results for trackId={track_id} country={country}")
    return results[0]


def download_artwork_512(app_meta: Dict[str, Any]) -> tuple[str, bytes]:
    art_url = app_meta.get("artworkUrl512") or ""
    if not art_url and app_meta.get("artworkUrl100"):
        art_url = app_meta["artworkUrl100"].replace("100x100bb", "512x512bb")
    if not art_url:
        raise RuntimeError(f"Missing artworkUrl512 in iTunes response for {app_meta.get('trackId')}")
    req = urllib.request.Request(art_url, headers={"User-Agent": "MoonieX-iOSIconChecker/1.0"})
    with urllib.request.urlopen(req, timeout=20) as resp:
        img = resp.read()
    if len(img) < 1024:
        raise RuntimeError(f"Downloaded artwork too small ({len(img)} B) from {art_url}")
    return art_url, img


def canonical_app_key(raw: str) -> str:
    low = raw.strip().lower()
    for k in OFFICIAL_REGISTRY:
        if k.lower() == low:
            return k
    return raw.strip()


def sync_one_icon(
    icon_dir: Path,
    manifest: Dict[str, Any],
    app_name: str,
    track_id: int,
    country: str = "th",
    expected_seller: Optional[str] = None,
    legacy_alias: Optional[str] = None,
    today: Optional[date] = None,
) -> Dict[str, Any]:
    today = today or date.today()
    meta = lookup_itunes_by_id(track_id, country=country)
    seller = meta.get("sellerName") or ""
    if expected_seller and expected_seller.lower() not in seller.lower():
        raise RuntimeError(
            f"Seller mismatch for {app_name} (trackId={track_id}): expected {expected_seller!r}, got {seller!r}"
        )
    art_url, img_bytes = download_artwork_512(meta)
    new_md5 = md5_bytes(img_bytes)

    existing = manifest.setdefault("icons", {}).get(app_name)
    refresh_str = (today + timedelta(days=MAX_AGE_DAYS_DEFAULT)).isoformat()

    if existing and existing.get("md5") == new_md5 and (icon_dir / existing["current_file"]).exists():
        existing["verified_date"] = today.isoformat()
        existing["refresh_after"] = refresh_str
        existing["artwork_url_512"] = art_url
        status = "unchanged_verified_fresh"
    else:
        fname = dated_filename(app_name, today)
        fpath = icon_dir / fname
        # Never overwrite a different-MD5 file with the same date name
        if fpath.exists() and md5_bytes(fpath.read_bytes()) != new_md5:
            suffix = 2
            while True:
                cand = icon_dir / f"({app_name}-iOS-512)_({today.strftime('%d-%m-%Y')})_v{suffix}.jpg"
                if not cand.exists() or md5_bytes(cand.read_bytes()) == new_md5:
                    fpath = cand
                    fname = cand.name
                    break
                suffix += 1
        fpath.write_bytes(img_bytes)
        if legacy_alias:
            (icon_dir / legacy_alias).write_bytes(img_bytes)

        history = list(existing.get("history", [])) if existing else []
        if existing and existing.get("current_file") and existing.get("md5") != new_md5:
            history.append(
                {
                    "file": existing["current_file"],
                    "md5": existing.get("md5"),
                    "verified_date": existing.get("verified_date"),
                    "drive_file_id": existing.get("drive_file_id"),
                }
            )
            status = "icon_updated_new_version"
        else:
            status = "seeded"

        manifest["icons"][app_name] = {
            "app_name": app_name,
            "track_id": int(meta["trackId"]),
            "bundle_id": meta.get("bundleId"),
            "track_name": meta.get("trackName"),
            "seller_name": seller,
            "country": country,
            "current_file": fname,
            "legacy_alias": legacy_alias,
            "md5": new_md5,
            "size_bytes": len(img_bytes),
            "artwork_url_512": art_url,
            "verified_date": today.isoformat(),
            "refresh_after": refresh_str,
            "drive_file_id": existing.get("drive_file_id") if (existing and status == "seeded") else None,
            "needs_drive_sync": True,
            "history": history,
        }
    return {"app_name": app_name, "status": status, "entry": manifest["icons"][app_name]}


def cmd_seed_or_check(args: argparse.Namespace) -> int:
    icon_dir = resolve_icon_dir(args.dir)
    if not icon_dir.exists():
        print(f"ERROR: icon dir {icon_dir} does not exist yet (awaiting CEO folder approval).", file=sys.stderr)
        return 2
    manifest = load_manifest(icon_dir)
    today = date.today()
    max_age = args.max_age_days

    targets = (
        [canonical_app_key(a) for a in args.apps]
        if getattr(args, "apps", None)
        else list(OFFICIAL_REGISTRY.keys())
    )
    results = []
    for app_name in targets:
        reg = OFFICIAL_REGISTRY.get(app_name)
        entry = manifest.get("icons", {}).get(app_name)
        need_live = args.force or entry is None
        if entry and not need_live:
            vdate = datetime.strptime(entry["verified_date"], "%Y-%m-%d").date()
            age_days = (today - vdate).days
            fpath = icon_dir / entry["current_file"]
            if not fpath.exists() or age_days >= max_age:
                need_live = True
            else:
                results.append(
                    {
                        "app_name": app_name,
                        "status": "fresh_cached",
                        "age_days": age_days,
                        "current_file": entry["current_file"],
                        "md5": entry["md5"],
                        "refresh_after": entry["refresh_after"],
                    }
                )
                continue

        if not reg and not entry:
            print(f"ERROR: {app_name!r} is not in OFFICIAL_REGISTRY; pass `fetch --track-id <id>`.", file=sys.stderr)
            return 1

        track_id = reg["track_id"] if reg else entry["track_id"]
        country = reg["country"] if reg else entry.get("country", "th")
        expected_seller = reg["expected_seller"] if reg else entry.get("seller_name")
        legacy_alias = reg.get("legacy_alias") if reg else entry.get("legacy_alias")

        res = sync_one_icon(
            icon_dir=icon_dir,
            manifest=manifest,
            app_name=app_name,
            track_id=track_id,
            country=country,
            expected_seller=expected_seller,
            legacy_alias=legacy_alias,
            today=today,
        )
        results.append(
            {
                "app_name": app_name,
                "status": res["status"],
                "current_file": res["entry"]["current_file"],
                "md5": res["entry"]["md5"],
                "verified_date": res["entry"]["verified_date"],
                "refresh_after": res["entry"]["refresh_after"],
            }
        )

    save_manifest(icon_dir, manifest)
    print(json.dumps({"icon_dir": str(icon_dir), "checked": len(results), "results": results}, ensure_ascii=False, indent=2))
    return 0


def cmd_fetch(args: argparse.Namespace) -> int:
    icon_dir = resolve_icon_dir(args.dir)
    if not icon_dir.exists():
        print(f"ERROR: icon dir {icon_dir} does not exist yet.", file=sys.stderr)
        return 2
    manifest = load_manifest(icon_dir)
    app_name = canonical_app_key(args.app_name)
    reg = OFFICIAL_REGISTRY.get(app_name)
    track_id = args.track_id or (reg["track_id"] if reg else None)
    country = args.country or (reg["country"] if reg else "th")
    expected_seller = args.expected_seller or (reg["expected_seller"] if reg else None)
    legacy_alias = reg.get("legacy_alias") if reg else None
    if not track_id:
        print("ERROR: --track-id is required for apps outside OFFICIAL_REGISTRY (verify seller first).", file=sys.stderr)
        return 1
    res = sync_one_icon(
        icon_dir=icon_dir,
        manifest=manifest,
        app_name=app_name,
        track_id=int(track_id),
        country=country,
        expected_seller=expected_seller,
        legacy_alias=legacy_alias,
    )
    save_manifest(icon_dir, manifest)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


def cmd_data_uri(args: argparse.Namespace) -> int:
    icon_dir = resolve_icon_dir(args.dir)
    manifest = load_manifest(icon_dir)
    app_name = canonical_app_key(args.app_name)
    entry = manifest.get("icons", {}).get(app_name)
    today = date.today()
    need_refresh = entry is None
    if entry:
        vdate = datetime.strptime(entry["verified_date"], "%Y-%m-%d").date()
        if (today - vdate).days >= args.max_age_days or not (icon_dir / entry["current_file"]).exists():
            need_refresh = True
    if need_refresh:
        reg = OFFICIAL_REGISTRY.get(app_name)
        if not reg and not entry:
            print(f"ERROR: unknown app {app_name!r}", file=sys.stderr)
            return 1
        sync_one_icon(
            icon_dir=icon_dir,
            manifest=manifest,
            app_name=app_name,
            track_id=reg["track_id"] if reg else entry["track_id"],
            country=reg["country"] if reg else entry.get("country", "th"),
            expected_seller=reg["expected_seller"] if reg else entry.get("seller_name"),
            legacy_alias=reg.get("legacy_alias") if reg else entry.get("legacy_alias"),
            today=today,
        )
        save_manifest(icon_dir, manifest)
        entry = manifest["icons"][app_name]

    img_bytes = (icon_dir / entry["current_file"]).read_bytes()
    b64 = base64.b64encode(img_bytes).decode("ascii")
    sys.stdout.write(f"data:image/jpeg;base64,{b64}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="Official iOS App Store icon manager & 30-day freshness gate")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_chk = sub.add_parser("check", help="Verify 30-day freshness of cached icons (auto-refreshes stale/missing icons)")
    p_chk.add_argument("apps", nargs="*", help="Optional subset of app names (default: all 14 pinned apps)")
    p_chk.add_argument("--dir", help="Explicit local icon cache directory")
    p_chk.add_argument("--max-age-days", type=int, default=MAX_AGE_DAYS_DEFAULT)
    p_chk.add_argument("--force", action="store_true", help="Force live Apple lookup even if < 30 days old")
    p_chk.set_defaults(func=cmd_seed_or_check)

    p_fet = sub.add_parser("fetch", help="Fetch/update one official app icon by pinned name or --track-id")
    p_fet.add_argument("app_name", help="Canonical brand/app name, e.g. XM, Exness, MT5, TikTok")
    p_fet.add_argument("--track-id", type=int, help="Official Apple App Store trackId")
    p_fet.add_argument("--country", default="th", help="App Store storefront country code (default: th)")
    p_fet.add_argument("--expected-seller", help="Expected developer/seller substring to block clone apps")
    p_fet.add_argument("--dir", help="Explicit local icon cache directory")
    p_fet.set_defaults(func=cmd_fetch)

    p_uri = sub.add_parser("data-uri", help="Print base64 data URI for Chromium/Playwright (enforces 30-day check)")
    p_uri.add_argument("app_name", help="Canonical app name, e.g. XM, Exness, MT5, TikTok, LINE")
    p_uri.add_argument("--dir", help="Explicit local icon cache directory")
    p_uri.add_argument("--max-age-days", type=int, default=MAX_AGE_DAYS_DEFAULT)
    p_uri.set_defaults(func=cmd_data_uri)

    args = ap.parse_args()
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
