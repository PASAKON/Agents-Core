"""Unit tests for v2.1 lib/cgo_store.py + tools/cgo_intel_store.py (Q-20261228-1118-c6b2)."""
from __future__ import annotations

import json
from pathlib import Path
import sys

import yaml

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from lib import cgo_store as cs  # noqa: E402
from tools import cgo_intel_store as cis  # noqa: E402


def test_12_calendar_fields_fri_sat_night_holiday_long_weekend_payday():
    cal = cs.load_calendar_config(ROOT / "config" / "calendar" / "th-calendar-2026-2027.yaml")

    # Fri 2027-01-01 20:00 TH (13:00 UTC): New Year's Day, Fri night, 3-day long weekend (Fri-Sun), payday (day 1)
    f1 = cs.compute_calendar_fields("2027-01-01T13:00:00Z", calendar_cfg=cal, prev_post_ts_same_channel="2027-01-01T10:00:00Z")
    assert set(f1.keys()) == {
        "post_ts_th", "post_hour_th", "slot_bucket", "day_of_week",
        "is_weekend", "is_fri_sat_night", "is_th_holiday", "holiday_name",
        "is_long_weekend", "is_payday_window", "market_session_flag",
        "hours_since_prev_post_same_channel",
    }
    assert f1["post_hour_th"] == 20
    assert f1["slot_bucket"] == "PRIME_18_21"
    assert f1["day_of_week"] == "Fri"
    assert f1["is_weekend"] is False
    assert f1["is_fri_sat_night"] is True
    assert f1["is_th_holiday"] is True and f1["holiday_name"] == "New Year's Day"
    assert f1["is_long_weekend"] is True
    assert f1["is_payday_window"] is True
    assert f1["market_session_flag"] == "FX_OPEN"
    assert f1["hours_since_prev_post_same_channel"] == 3.0

    # Sat 2027-01-02 19:00 TH (12:00 UTC): FX_CLOSED_WEEKEND + is_weekend + is_fri_sat_night
    f2 = cs.compute_calendar_fields("2027-01-02T12:00:00Z", calendar_cfg=cal)
    assert f2["day_of_week"] == "Sat"
    assert f2["is_weekend"] is True
    assert f2["is_fri_sat_night"] is True
    assert f2["market_session_flag"] == "FX_CLOSED_WEEKEND"


def test_trimmed_median_cavi_and_dual_curve_evergreen_shield():
    # Trimmed median strips Satoshi outlier when N >= 5
    vals = [400, 500, 600, 700, 69600]
    assert cs.trimmed_median(vals) == 600.0
    assert cs.compute_cavi(1200, vals) == 2.0

    # D+7 shield protects MPK MT5 MCP clip (48.8% search) even when D+3 < 1000!
    assert cs.classify_curve(
        entity_type="own", d3_views=450, d7_views=520, search_pct=48.8, saves_per_1k=8.0, m3_channel_median=600
    ) == "EVERGREEN_WATCH"
    assert cs.classify_curve(
        entity_type="own", d3_views=400, d7_views=600, search_pct=2.0, m3_channel_median=600
    ) == "EVERGREEN_WATCH"  # 600/400 = 1.50 >= 1.40
    assert cs.classify_curve(
        entity_type="own", d3_views=400, d7_views=420, search_pct=1.0, saves_per_1k=2.0, m3_channel_median=600
    ) == "FLOP"
    assert cs.classify_curve(
        entity_type="own", d3_views=600, d7_views=800, d30_views=1600, positive_weekly_deltas_14_21_30=2, m3_channel_median=600
    ) == "EVERGREEN_COMPOUNDER"
    assert cs.classify_curve(
        entity_type="own", d3_views=3000, d7_views=3500, d30_views=6000, m3_channel_median=1000
    ) == "SUPER_HIT"
    assert cs.classify_curve(
        entity_type="own", d3_views=2500, d7_views=2800, d30_views=3000, m3_channel_median=1000
    ) == "VIRAL_SPIKE"
    assert cs.classify_curve(entity_type="own", d3_views=None) == "PENDING_WINDOW"


def test_store_ingest_null_not_zero_score_and_export_latest(tmp_path: Path):
    sd = tmp_path / "store"
    cal = cs.load_calendar_config(ROOT / "config" / "calendar" / "th-calendar-2026-2027.yaml")
    rl = {
        "by_channel_clip": [
            {"video_id": "v_own_1", "d7": {"dm_inquiries": 4, "line_inquiries": 1, "signup_verified": None}},
        ]
    }
    # Day 3 snapshot for own clip
    pull_d3 = {
        "pull_date": "2026-12-28",
        "videos": [
            {
                "video_id": "v_own_1",
                "post_time_utc": "2026-12-25T12:00:00Z",
                "views": 480,
                "likes": 20,
                "saves": 12,
                "traffic_sources": {"search": 48.8},
            }
        ],
    }
    res_own = cis.ingest_own_pull(
        pull_d3, channel_id="mypasakon", platform="tiktok", store_dir=sd, calendar_cfg=cal, rebate_leads=rl
    )
    assert res_own["registry_upserted"] == 1 and res_own["snapshots_added"] == 1

    # Competitor ingest: unexposed metrics MUST remain None (never 0!)
    comp_fetch = {
        "snapshot_date_th": "2026-12-28",
        "items": [
            {
                "channel_id": "black_liquidity",
                "platform": "tiktok",
                "account_handle": "smartrisk_official",
                "content_id": "comp_99",
                "post_time_utc": "2026-12-25T11:00:00Z",
                "views": 12000,
                "likes": 450,
            }
        ],
    }
    cis.ingest_competitor_fetch(comp_fetch, store_dir=sd, calendar_cfg=cal)
    snaps = cs.load_all_snapshots(sd)
    comp_snap = next(s for s in snaps if s["content_id"] == "comp_99")
    assert comp_snap["metrics_ext"]["hold_3s"] is None
    assert comp_snap["metrics_ext"]["search_pct"] is None
    assert comp_snap["sales_attribution"]["signups"] is None

    own_snap = next(s for s in snaps if s["content_id"] == "v_own_1")
    assert own_snap["sales_attribution"]["inquiries"] == 5
    assert own_snap["sales_attribution"]["signups"] is None

    scored = cis.score_store(sd)
    assert scored["scored_items"] == 2
    assert scored["curve_counts"]["EVERGREEN_WATCH"] == 1

    latest_path = tmp_path / "latest.yaml"
    doc = cis.export_latest_yaml(sd, out_path=latest_path, date_str="2026-12-28")
    loaded = yaml.safe_load(latest_path.read_text(encoding="utf-8"))
    assert loaded["schema_version"] == "cgo-daily-intel.v2.1"
    assert loaded["registry_count"] == 2
    assert "EVERGREEN_WATCH" in doc["curves"]
    assert cs.is_snapshot_due(14, 6) == (True, "evergreen_d14")
    assert cs.is_snapshot_due(14, 2)[0] is False
