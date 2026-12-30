#!/usr/bin/env python3
"""Read-Only Multi-Platform Competitor Fetcher (v2.1 — CEO Q-20261228-1118-c6b2).

Phase 1 (Free): YouTube Data API v3 (`YOUTUBE_API_KEY`, stdlib `urllib.request`, 0 new deps).
Phase 2 (CFO-capped): ScrapeCreators TikTok API `/v1/tiktok/user/posts` (`SCRAPECREATORS_API_KEY`)
  - Isolated pool `intel_scraper_usd` (`month_cap: 10.0` in `config/spend-budgets.yaml`).
  - Auto top-up OFF, **zero silent fallback** (never scrapes via browser when key is missing or cap hit).
  - Returns explicit `status="awaiting_api_key"` when env key is unset; raises `SpendCapExceeded`
    if projected spend exceeds remaining monthly cap BEFORE making any HTTP call.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import importlib
import json
import os
from pathlib import Path
import sys
from typing import Any, Callable, Mapping
import urllib.parse
import urllib.request

import yaml

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

BKK = timezone(timedelta(hours=7))
DEFAULT_ROSTER_PATH = ROOT / "config" / "competitors" / "roster.yaml"
DEFAULT_BUDGETS_PATH = ROOT / "config" / "spend-budgets.yaml"
SCRAPECREATORS_URL = "https://api.scrapecreators.com/v1/tiktok/user/posts"
YOUTUBE_API_BASE = "https://www.googleapis.com/youtube/v3"


class SpendCapExceeded(RuntimeError):
    """Raised before an HTTP call when `intel_scraper_usd` monthly cap would be breached."""


def load_roster(path: Path | None = None) -> dict[str, Any]:
    p = Path(path) if path is not None else DEFAULT_ROSTER_PATH
    raw = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    return raw if isinstance(raw, dict) else {}


def load_scraper_cap_usd(budgets_path: Path | None = None) -> float:
    p = Path(budgets_path) if budgets_path is not None else DEFAULT_BUDGETS_PATH
    raw = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    pool = ((raw.get("pools") or {}).get("intel_scraper_usd") or {})
    return float(pool.get("month_cap", 10.0))


def _default_http_get_json(url: str, headers: Mapping[str, str] | None = None, timeout: float = 20.0) -> dict[str, Any]:
    req = urllib.request.Request(url, headers=dict(headers or {}), method="GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _targets_for_date(roster: Mapping[str, Any], *, date_th: str, platform_filter: str | None = None) -> list[dict[str, Any]]:
    day_of_month = int(date_th.split("-")[2])
    sweep_days = set(int(d) for d in ((roster.get("lifecycle") or {}).get("comeback_sweep_days_of_month") or (1, 15)))
    include_bench = day_of_month in sweep_days

    out: list[dict[str, Any]] = []
    channels = roster.get("channels") or {}
    for ch_id, ch_cfg in channels.items():
        if not isinstance(ch_cfg, Mapping):
            continue
        platforms = ch_cfg.get("platforms") or {}
        for plat, entries in platforms.items():
            if platform_filter and plat != platform_filter:
                continue
            for entry in entries or ():
                if not isinstance(entry, Mapping):
                    continue
                status = str(entry.get("status") or "").upper()
                if status == "ACTIVE" or (status == "BENCH" and include_bench):
                    out.append({
                        "channel_id": str(ch_id),
                        "platform": str(plat),
                        "handle": str(entry.get("handle") or "").strip().lstrip("@"),
                        "category": str(entry.get("category") or ""),
                        "status": status,
                    })
    return out


def _resolve_youtube_api_key_with_reason(api_key: str | None = None) -> tuple[str, str]:
    """Read YOUTUBE_API_KEY from arg, env, or Infisical Agents-Core/prod (never prints values)."""
    if api_key is not None:
        clean = api_key.strip()
        return (clean, "arg") if clean else ("", "arg_empty")
    env_key = os.environ.get("YOUTUBE_API_KEY", "").strip()
    if env_key:
        return env_key, "env"
    try:
        inf = sys.modules.get("tools.infisical_setup") or importlib.import_module("tools.infisical_setup")
        org = inf.Org(inf.self_host())
        proj = inf._project(org, "Agents-Core")
        secret = inf._get_secret(org, proj["id"], "prod", "YOUTUBE_API_KEY", "/")
        val = (secret or {}).get("secretValue")
        clean = val.strip() if isinstance(val, str) else ""
        return (clean, "infisical") if clean else ("", "infisical_key_missing")
    except (Exception, SystemExit) as exc:
        return "", f"infisical_error:{type(exc).__name__}"


def _resolve_youtube_api_key(api_key: str | None = None) -> str:
    """Backward-compatible helper returning YOUTUBE_API_KEY string or ''."""
    key, _ = _resolve_youtube_api_key_with_reason(api_key)
    return key


def _resolve_youtube_oauth_bearer(bearer_fn: Callable[[], str] | None = None) -> tuple[str, str]:
    """Read-only OAuth Bearer fallback using existing Agents-Core/prod YouTube credentials (no extra scopes)."""
    if bearer_fn is not None:
        try:
            tok = str(bearer_fn() or "").strip()
            return (tok, "oauth_readonly") if tok else ("", "oauth_empty")
        except Exception as exc:
            return "", f"oauth_error:{type(exc).__name__}"
    required = (
        "YOUTUBE_JADETALLY_CLIENT_ID_RW",
        "YOUTUBE_JADETALLY_CLIENT_SECRET_RW",
        "YOUTUBE_JADETALLY_REFRESH_TOKEN_RW",
    )
    missing = [name for name in required if not os.environ.get(name, "").strip()]
    if missing:
        return "", "oauth_env_missing"
    try:
        yt_mod = sys.modules.get("tools.yt_jadetally") or importlib.import_module("tools.yt_jadetally")
        tok = str(yt_mod.YouTubeClient(channel="jadetally").access_token() or "").strip()
        return (tok, "oauth_readonly") if tok else ("", "oauth_empty")
    except (Exception, SystemExit) as exc:
        return "", f"oauth_error:{type(exc).__name__}"


def fetch_youtube_uploads(
    targets: list[dict[str, Any]],
    *,
    api_key: str | None = None,
    max_results: int = 15,
    http_get: Callable[..., dict[str, Any]] | None = None,
    bearer_fn: Callable[[], str] | None = None,
) -> dict[str, Any]:
    """YouTube Data API v3 free-quota adapter (`$0`). Uses YOUTUBE_API_KEY or read-only OAuth Bearer."""
    yt_targets = [t for t in targets if t["platform"] in ("yt_shorts", "yt_long")]
    if not yt_targets:
        return {"status": "ok", "items": [], "calls": 0, "note": "no_active_youtube_targets"}
    key, key_reason = _resolve_youtube_api_key_with_reason(api_key)
    auth_mode = "api_key"
    req_headers: dict[str, str] = {}
    if not key:
        bearer, oauth_reason = _resolve_youtube_oauth_bearer(bearer_fn=bearer_fn)
        if not bearer:
            return {
                "status": "awaiting_api_key",
                "items": [],
                "calls": 0,
                "note": f"YOUTUBE_API_KEY unset ({key_reason}); oauth={oauth_reason}",
            }
        auth_mode = "oauth_readonly"
        req_headers = {"Authorization": f"Bearer {bearer}"}

    getter = http_get or _default_http_get_json

    def _call_get(url: str) -> dict[str, Any]:
        if req_headers:
            return getter(url, headers=req_headers)
        return getter(url)

    def _qs(params: dict[str, Any]) -> str:
        if auth_mode == "api_key":
            params = {**params, "key": key}
        return urllib.parse.urlencode(params)

    items: list[dict[str, Any]] = []
    calls = 0
    errors: list[dict[str, str]] = []
    for t in yt_targets:
        handle = t["handle"]
        try:
            q_ch = _qs({"part": "contentDetails,statistics", "forHandle": handle})
            ch_res = _call_get(f"{YOUTUBE_API_BASE}/channels?{q_ch}")
            calls += 1
            ch_items = ch_res.get("items") or []
            if not ch_items:
                errors.append({"handle": handle, "error": "channel_not_found"})
                continue
            uploads_id = ((ch_items[0].get("contentDetails") or {}).get("relatedPlaylists") or {}).get("uploads")
            followers = (ch_items[0].get("statistics") or {}).get("subscriberCount")
            if not uploads_id:
                errors.append({"handle": handle, "error": "missing_uploads_playlist"})
                continue
            q_pl = _qs({"part": "contentDetails", "playlistId": uploads_id, "maxResults": max_results})
            pl_res = _call_get(f"{YOUTUBE_API_BASE}/playlistItems?{q_pl}")
            calls += 1
            vids = [str((x.get("contentDetails") or {}).get("videoId") or "") for x in (pl_res.get("items") or ())]
            vids = [v for v in vids if v]
            if not vids:
                continue
            q_vd = _qs({"part": "snippet,statistics,contentDetails", "id": ",".join(vids)})
            vd_res = _call_get(f"{YOUTUBE_API_BASE}/videos?{q_vd}")
            calls += 1
            for vr in vd_res.get("items") or ():
                st = vr.get("statistics") or {}
                sn = vr.get("snippet") or {}
                items.append({
                    "channel_id": t["channel_id"],
                    "platform": t["platform"],
                    "format_type": "long_video" if t["platform"] == "yt_long" else "short_video",
                    "category": t["category"],
                    "account_handle": handle,
                    "follower_count": int(followers) if followers is not None else None,
                    "content_id": str(vr.get("id") or ""),
                    "post_time_utc": sn.get("publishedAt"),
                    "views": int(st["viewCount"]) if "viewCount" in st else None,
                    "likes": int(st["likeCount"]) if "likeCount" in st else None,
                    "comments": int(st["commentCount"]) if "commentCount" in st else None,
                    "shares": None,
                    "saves": None,
                    "duration_s": None,
                })
        except Exception as exc:
            errors.append({"handle": handle, "error": f"{type(exc).__name__}"})
    status = "partial" if (errors and items) else ("error" if (errors and not items) else "ok")
    return {"status": status, "auth_mode": auth_mode, "items": items, "calls": calls, "errors": errors}


def fetch_tiktok_competitors(
    targets: list[dict[str, Any]],
    *,
    api_key: str | None = None,
    spent_month_usd: float = 0.0,
    month_cap_usd: float = 10.0,
    est_cost_per_call_usd: float = 0.003,
    http_get: Callable[..., dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """ScrapeCreators TikTok read-only adapter under CFO `$10/mo` `intel_scraper_usd` cap.

    Zero silent fallback: never scrapes via browser when key is unset or cap is reached.
    """
    tt_targets = [t for t in targets if t["platform"] == "tiktok"]
    if not tt_targets:
        return {"status": "ok", "items": [], "calls": 0, "est_spend_usd": 0.0}
    key = api_key if api_key is not None else os.environ.get("SCRAPECREATORS_API_KEY", "").strip()
    if not key:
        return {
            "status": "awaiting_api_key",
            "items": [],
            "calls": 0,
            "est_spend_usd": 0.0,
            "note": "SCRAPECREATORS_API_KEY unset (zero silent fallback)",
        }

    getter = http_get or _default_http_get_json
    items: list[dict[str, Any]] = []
    errors: list[dict[str, str]] = []
    calls = 0
    running_spend = float(spent_month_usd)

    for t in tt_targets:
        # HARD CFO pre-spend gate BEFORE every single HTTP call.
        if running_spend + est_cost_per_call_usd > month_cap_usd + 1e-9:
            raise SpendCapExceeded(
                f"intel_scraper_usd cap reached: spent=${running_spend:.4f} + next=${est_cost_per_call_usd:.4f} > cap=${month_cap_usd:.2f}"
            )
        handle = t["handle"]
        qs = urllib.parse.urlencode({"handle": handle})
        try:
            res = getter(f"{SCRAPECREATORS_URL}?{qs}", headers={"x-api-key": key})
            calls += 1
            running_spend += est_cost_per_call_usd
            posts = res.get("aweme_list") or res.get("posts") or res.get("items") or []
            for p in posts:
                if not isinstance(p, Mapping):
                    continue
                stats = p.get("statistics") or p.get("stats") or {}
                author = p.get("author") or {}
                author_stats = author.get("stats") or p.get("authorStats") or {}
                vid = str(p.get("aweme_id") or p.get("id") or "").strip()
                if not vid:
                    continue
                create_ts = p.get("create_time") or p.get("createTime")
                post_iso = (
                    datetime.fromtimestamp(float(create_ts), tz=timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
                    if isinstance(create_ts, (int, float)) and create_ts > 0
                    else (str(create_ts) if isinstance(create_ts, str) else None)
                )
                items.append({
                    "channel_id": t["channel_id"],
                    "platform": "tiktok",
                    "format_type": "short_video",
                    "category": t["category"],
                    "account_handle": handle,
                    "follower_count": author_stats.get("followerCount") if isinstance(author_stats, Mapping) else None,
                    "content_id": vid,
                    "post_time_utc": post_iso,
                    "views": stats.get("play_count", stats.get("playCount")),
                    "likes": stats.get("digg_count", stats.get("diggCount")),
                    "comments": stats.get("comment_count", stats.get("commentCount")),
                    "shares": stats.get("share_count", stats.get("shareCount")),
                    "saves": stats.get("collect_count", stats.get("collectCount")),
                    "duration_s": (float(p["video"]["duration"]) / 1000.0 if isinstance(p.get("video"), Mapping) and isinstance(p["video"].get("duration"), (int, float)) and p["video"]["duration"] > 1000 else None),
                })
        except SpendCapExceeded:
            raise
        except Exception as exc:
            errors.append({"handle": handle, "error": f"{type(exc).__name__}"})

    status = "partial" if (errors and items) else ("error" if (errors and not items) else "ok")
    return {
        "status": status,
        "items": items,
        "calls": calls,
        "est_spend_usd": round(calls * est_cost_per_call_usd, 4),
        "errors": errors,
    }


def run_competitor_fetch(
    *,
    date_th: str | None = None,
    roster_path: Path | None = None,
    budgets_path: Path | None = None,
    out_path: Path | None = None,
    spent_month_usd: float = 0.0,
    yt_http_get: Callable[..., dict[str, Any]] | None = None,
    tt_http_get: Callable[..., dict[str, Any]] | None = None,
) -> dict[str, Any]:
    sdate = date_th or datetime.now(BKK).strftime("%Y-%m-%d")
    roster = load_roster(roster_path)
    guard = roster.get("cfo_phase2_guard") or {}
    cap_usd = min(load_scraper_cap_usd(budgets_path), float(guard.get("month_cap_usd", 10.0)))
    cost_per_call = float(guard.get("est_cost_per_call_usd", 0.003))
    targets = _targets_for_date(roster, date_th=sdate)

    yt_res = fetch_youtube_uploads(targets, http_get=yt_http_get)
    tt_res = fetch_tiktok_competitors(
        targets,
        spent_month_usd=spent_month_usd,
        month_cap_usd=cap_usd,
        est_cost_per_call_usd=cost_per_call,
        http_get=tt_http_get,
    )
    payload = {
        "schema_version": "competitor-fetch.v2.1",
        "snapshot_date_th": sdate,
        "sources": {
            "competitor_youtube": {k: v for k, v in yt_res.items() if k != "items"},
            "competitor_tiktok": {k: v for k, v in tt_res.items() if k != "items"},
        },
        "items": list(yt_res.get("items") or []) + list(tt_res.get("items") or []),
    }
    if out_path is not None:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = out_path.with_suffix(out_path.suffix + ".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, out_path)
    return payload


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--date", default=None, help="Bangkok date YYYY-MM-DD")
    ap.add_argument("--roster", type=Path, default=DEFAULT_ROSTER_PATH)
    ap.add_argument("--budgets", type=Path, default=DEFAULT_BUDGETS_PATH)
    ap.add_argument("--out", type=Path, default=None)
    ap.add_argument("--spent-month-usd", type=float, default=0.0)
    args = ap.parse_args(argv)
    payload = run_competitor_fetch(
        date_th=args.date,
        roster_path=args.roster,
        budgets_path=args.budgets,
        out_path=args.out,
        spent_month_usd=args.spent_month_usd,
    )
    print(json.dumps(payload["sources"], ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
