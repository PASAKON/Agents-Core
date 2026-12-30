"""Unit tests for v2.1 tools/competitor_fetch.py + cgo_daily.py fyp_ineligible fix."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools import cgo_daily  # noqa: E402
from tools import competitor_fetch as cf  # noqa: E402


def test_tiktok_awaiting_api_key_zero_silent_fallback(monkeypatch):
    monkeypatch.delenv("SCRAPECREATORS_API_KEY", raising=False)
    targets = [{"channel_id": "black_liquidity", "platform": "tiktok", "handle": "smartrisk_official", "category": "dark"}]
    res = cf.fetch_tiktok_competitors(targets)
    assert res["status"] == "awaiting_api_key"
    assert res["items"] == []
    assert res["calls"] == 0
    assert "zero silent fallback" in res["note"]


def test_tiktok_enforces_10_usd_cap_before_http_call():
    called = []

    def fake_get(url, headers=None):
        called.append(url)
        return {"aweme_list": []}

    targets = [{"channel_id": "black_liquidity", "platform": "tiktok", "handle": "smartrisk_official", "category": "dark"}]
    with pytest.raises(cf.SpendCapExceeded, match="intel_scraper_usd cap reached"):
        cf.fetch_tiktok_competitors(
            targets,
            api_key="dummy-key",
            spent_month_usd=9.999,
            month_cap_usd=10.0,
            est_cost_per_call_usd=0.003,
            http_get=fake_get,
        )
    assert called == []  # refused BEFORE any HTTP call!


def test_tiktok_parses_posts_and_leaves_unexposed_null():
    def fake_get(url, headers=None):
        assert headers["x-api-key"] == "dummy"
        return {
            "aweme_list": [
                {
                    "aweme_id": "7700112233",
                    "create_time": 1798196400,
                    "statistics": {"play_count": 50000, "digg_count": 1200, "comment_count": 40, "share_count": 90, "collect_count": 300},
                    "author": {"stats": {"followerCount": 100000}},
                    "video": {"duration": 45000},
                }
            ]
        }

    targets = [{"channel_id": "black_liquidity", "platform": "tiktok", "handle": "smartrisk_official", "category": "dark"}]
    res = cf.fetch_tiktok_competitors(targets, api_key="dummy", http_get=fake_get)
    assert res["status"] == "ok" and res["calls"] == 1 and res["est_spend_usd"] == 0.003
    item = res["items"][0]
    assert item["content_id"] == "7700112233" and item["views"] == 50000 and item["saves"] == 300 and item["duration_s"] == 45.0


def test_youtube_free_adapter_and_cap_yaml():
    assert cf.load_scraper_cap_usd(ROOT / "config" / "spend-budgets.yaml") == 10.0

    def fake_yt(url):
        if "/channels?" in url:
            return {"items": [{"contentDetails": {"relatedPlaylists": {"uploads": "UU123"}}, "statistics": {"subscriberCount": "50000"}}]}
        if "/playlistItems?" in url:
            return {"items": [{"contentDetails": {"videoId": "abc123"}}]}
        return {"items": [{"id": "abc123", "snippet": {"publishedAt": "2026-12-27T10:00:00Z"}, "statistics": {"viewCount": "8800", "likeCount": "300", "commentCount": "12"}}]}

    targets = [{"channel_id": "jadetally", "platform": "yt_shorts", "handle": "@jadetally", "category": "drama"}]
    res = cf.fetch_youtube_uploads(targets, api_key="yt-dummy", http_get=fake_yt)
    assert res["status"] == "ok" and res["auth_mode"] == "api_key" and res["calls"] == 3
    item = res["items"][0]
    assert item["views"] == 8800 and item["shares"] is None and item["saves"] is None


def test_youtube_oauth_readonly_fallback_and_missing_key_reason(monkeypatch):
    import types

    monkeypatch.delenv("YOUTUBE_API_KEY", raising=False)
    for k in (
        "YOUTUBE_JADETALLY_CLIENT_ID_RW",
        "YOUTUBE_JADETALLY_CLIENT_SECRET_RW",
        "YOUTUBE_JADETALLY_REFRESH_TOKEN_RW",
    ):
        monkeypatch.delenv(k, raising=False)

    fake_inf = types.SimpleNamespace(
        Org=lambda host: {"host": host},
        self_host=lambda: "contabo",
        _project=lambda org, name: {"id": "p1"},
        _get_secret=lambda *a, **k: None,
    )
    monkeypatch.setitem(sys.modules, "tools.infisical_setup", fake_inf)
    key, reason = cf._resolve_youtube_api_key_with_reason()
    assert key == "" and reason == "infisical_key_missing"

    targets = [{"channel_id": "jadetally", "platform": "yt_shorts", "handle": "@jadetally", "category": "drama"}]
    miss = cf.fetch_youtube_uploads(targets)
    assert miss["status"] == "awaiting_api_key"
    assert "infisical_key_missing" in miss["note"]
    assert "oauth_env_missing" in miss["note"]

    seen_auth: list[tuple[str, dict]] = []

    def fake_yt_oauth(url, headers=None):
        seen_auth.append((url, dict(headers or {})))
        assert "key=" not in url
        assert headers and headers["Authorization"] == "Bearer oauth-tok-123"
        if "/channels?" in url:
            return {"items": [{"contentDetails": {"relatedPlaylists": {"uploads": "UU123"}}, "statistics": {"subscriberCount": "50000"}}]}
        if "/playlistItems?" in url:
            return {"items": [{"contentDetails": {"videoId": "vid1"}}]}
        return {"items": [{"id": "vid1", "snippet": {"publishedAt": "2026-12-30T10:00:00Z"}, "statistics": {"viewCount": "999", "likeCount": "10", "commentCount": "2"}}]}

    res = cf.fetch_youtube_uploads(targets, http_get=fake_yt_oauth, bearer_fn=lambda: "oauth-tok-123")
    assert res["status"] == "ok" and res["auth_mode"] == "oauth_readonly" and res["calls"] == 3
    assert res["items"][0]["views"] == 999
    assert len(seen_auth) == 3


def test_cgo_daily_zero_penalty_dict_not_flagged_fyp_ineligible(tmp_path: Path):
    """Regression for CGO live digest 2026-12-28: clean penalty dict {0,0,0,False} is truthy in Python!"""
    assert cgo_daily._has_real_penalty({"fyp_ineligible": False, "penalty": {"type": 0, "source": 0, "trigger": 0, "is_adult_group": False}}) is False
    assert cgo_daily._has_real_penalty({"fyp_ineligible": False, "penalty": {"type": 0, "source": 0, "trigger": 0, "is_adult_group": True}}) is True
    assert cgo_daily._has_real_penalty({"fyp_ineligible": False, "penalty": {"type": 3, "source": 0, "trigger": 0, "is_adult_group": False}}) is True
    assert cgo_daily._has_real_penalty({"fyp_ineligible": True, "penalty": None}) is True
    assert cgo_daily._has_real_penalty({"fyp_ineligible": False, "penalty": "0"}) is False

    cfg = cgo_daily.load_config(ROOT / "config" / "cgo-daily.yaml")
    now = datetime(2026, 12, 28, 1, 0, tzinfo=timezone.utc)
    pull_dir = tmp_path / "state" / "cgo" / "bl"
    pull_dir.mkdir(parents=True)
    (pull_dir / "pull-2026-12-28.json").write_text(
        json.dumps({
            "videos": [
                {
                    "video_id": "7724043260112506132",
                    "post_time_utc": (now - timedelta(hours=5)).isoformat().replace("+00:00", "Z"),
                    "views": 500,
                    "fyp_ineligible": False,
                    "penalty": {"type": 0, "source": 0, "trigger": 0, "is_adult_group": False},
                    "traffic_sources": {"for_you": 92.6},
                }
            ]
        }),
        encoding="utf-8",
    )
    digest = cgo_daily.build_daily_digest(date_str="2026-12-28", cfg=cfg, step_statuses={}, root=tmp_path, now=now)
    assert not [a for a in digest["anomalies"] if a["kind"] == "fyp_ineligible"]
