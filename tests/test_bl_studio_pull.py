"""Offline unit tests for tools/bl_studio_pull.py modeled on state/cgo/bl/raw-schema/."""
from __future__ import annotations

import csv
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools import bl_studio_pull as sp  # noqa: E402

LIVE_CONTENT_URL = "https://www.tiktok.com/tiktok/creator/manage/item_list/v1/"

CONTENT_FIXTURE = {
    "status_code": 0,
    "item_list": [
        {
            "item_id": "7721748192206834965",
            "create_time": "1797859607",
            "desc": "ก่อนโอนเงินค่าคอร์ส หยุดเช็ก 3 สัญญาณนี้ก่อน #BL",
            "duration": 135613,
            "play_count": "310",
            "like_count": "5",
            "comment_count": "0",
            "share_count": "2",
            "favorite_count": "0",
            "is_limited": False,
        }
    ],
}

ANALYTICS_FIXTURE = {
    "video_info": {"aweme_id": "7721748192206834965", "video": {"duration": 135613}},
    "video_per_duration_realtime": {"value": {"value": 18.91}},
    "video_finish_rate_realtime": {"value": {"value": 0.0177}},
    "video_retention_rate_realtime": {
        "value": {
            "list": [
                {"timestamp": "0", "value": 1},
                {"timestamp": "1000", "value": 0.84},
                {"timestamp": "2000", "value": 0.74},
                {"timestamp": "3000", "value": 0.58},
                {"timestamp": "4000", "value": 0.44},
                {"timestamp": "5000", "value": 0.34},
                {"timestamp": "10000", "value": 0.24},
            ]
        }
    },
    "video_traffic_source_percent_realtime": {
        "value": {
            "value": [
                {"key": "For You", "value": 0.932},
                {"key": "Personal Profile", "value": 0.056},
                {"key": "Search", "value": 0.006},
            ]
        }
    },
    "follower_num": {"value": 2818},
    "unique_viewer_num": {"value": 67800},
}

PENALTY_CLEAN_FIXTURE = {
    "status_code": 0,
    "top_penalty_details": {
        "is_adult_group": False,
        "penalty_source": 0,
        "penalty_trigger": 0,
        "penalty_type": 0,
    },
}

PENALTY_BLOCKED_FIXTURE = {
    "status_code": 0,
    "top_penalty_details": {
        "is_adult_group": False,
        "penalty_source": 2,
        "penalty_trigger": 1,
        "penalty_type": 3,
    },
}


def test_classify_live_content_list_endpoint():
    assert sp.classify_xhr_payload(LIVE_CONTENT_URL, CONTENT_FIXTURE) == "content_list"
    assert "/tiktok/creator/manage/item_list/v1/" in sp.__doc__
    assert "/tiktok/v1/creator/item_list/" not in sp.__doc__


def test_hold_metrics_and_3s_to_5s_drop():
    parsed = sp.extract_video_analytics_from_raw(ANALYTICS_FIXTURE)
    assert parsed["hold_3s_pct"] == 58.0
    assert parsed["hold_5s_pct"] == 34.0
    assert parsed["hold_10s_pct"] == 24.0
    assert parsed["drop_3s_to_5s_pts"] == -24.0


def test_fyp_ineligibility_flags_clean_vs_penalized():
    clean_pen = sp.extract_penalty_from_raw(PENALTY_CLEAN_FIXTURE)
    assert sp.compute_fyp_flags(clean_pen, {"is_limited": False}) == {
        "fyp_ineligible": False,
        "fyp_ineligible_reason": "",
    }
    bad_pen = sp.extract_penalty_from_raw(PENALTY_BLOCKED_FIXTURE)
    flagged = sp.compute_fyp_flags(bad_pen, {"is_limited": True})
    assert flagged["fyp_ineligible"] is True
    assert "penalty:3/2/1" in flagged["fyp_ineligible_reason"]
    assert "is_limited" in flagged["fyp_ineligible_reason"]

    adult_flag = sp.compute_fyp_flags({"type": 0, "source": 0, "trigger": 0, "is_adult_group": True})
    assert adult_flag["fyp_ineligible"] is True
    assert "is_adult_group" in adult_flag["fyp_ineligible_reason"]


def test_raw_schema_replay_writes_new_csv_columns(tmp_path: Path):
    raw_dir = tmp_path / "raw"
    raw_dir.mkdir()
    (raw_dir / "content_list.json").write_text(json.dumps(CONTENT_FIXTURE), encoding="utf-8")
    (raw_dir / "video_analytics.json").write_text(json.dumps(ANALYTICS_FIXTURE), encoding="utf-8")
    (raw_dir / "penalty_details.json").write_text(json.dumps(PENALTY_BLOCKED_FIXTURE), encoding="utf-8")

    payload = sp.pull_from_raw_schema_dir(
        raw_dir,
        reference_utc=datetime(2026, 12, 25, tzinfo=timezone.utc),
        account_handle="@black_liquidity",
    )
    video = payload["videos"][0]
    assert video["hold_5s_pct"] == 34.0
    assert video["hold_10s_pct"] == 24.0
    assert video["drop_3s_to_5s_pts"] == -24.0
    assert video["fyp_ineligible"] is True

    _jp, cp = sp.write_pull_outputs(payload, out_dir=tmp_path / "out", date_str="2026-12-25")
    with cp.open(encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    assert rows[0]["hold_5s_pct"] == "34.0"
    assert rows[0]["hold_10s_pct"] == "24.0"
    assert rows[0]["drop_3s_to_5s_pts"] == "-24.0"
    assert rows[0]["fyp_ineligible"] == "True"


def test_account_profiles_and_env_override(monkeypatch, tmp_path: Path):
    bl = sp.resolve_account_defaults("black_liquidity")
    assert bl["cdp_url"] == "http://127.0.0.1:9282"
    assert bl["lock_key"] == "home:contabo:9282"
    assert bl["handle"] == "@black_liquidity"

    monkeypatch.setenv("STUDIO_CDP_PORT_MYPASAKON", "9399")
    mpk = sp.resolve_account_defaults("mypasakon")
    assert mpk["cdp_url"] == "http://127.0.0.1:9399"
    assert mpk["lock_key"] == "home:contabo:9399"
    assert mpk["handle"] == "@mypasakon"

    raw_dir = tmp_path / "raw"
    raw_dir.mkdir()
    (raw_dir / "content_list.json").write_text(json.dumps(CONTENT_FIXTURE), encoding="utf-8")
    out_dir = tmp_path / "mpk-out"
    rc = sp.main([
        "--account", "mypasakon",
        "--from-raw-dir", str(raw_dir),
        "--out-dir", str(out_dir),
        "--date", "2026-12-25",
    ])
    assert rc == sp.EXIT_OK
    saved = json.loads((out_dir / "pull-2026-12-25.json").read_text(encoding="utf-8"))
    assert saved["account"] == "@mypasakon"


def test_wait_lock_queues_and_mypasakon_uses_its_own_browser_home(monkeypatch, capsys):
    from tools import bl_studio_pull as pull

    seen = {}

    def held(key, **kw):
        seen.update(key=key, **kw)
        raise pull.home_lock.HomeLockHeld(key, {"owner": "someone"})

    monkeypatch.setattr(pull.home_lock, "acquire", held)
    monkeypatch.delenv("STUDIO_CDP_URL_MYPASAKON", raising=False)
    monkeypatch.delenv("STUDIO_CDP_PORT_MYPASAKON", raising=False)
    assert pull.main(["--account", "mypasakon", "--owner", "cgo-test", "--wait-lock", "900"]) == pull.EXIT_LOCK_ERROR
    assert seen["key"] == "home:contabo:9292" and seen["wait_s"] == 900
    pull.main(["--account", "black_liquidity", "--owner", "cgo-test"])
    assert seen["key"] == "home:contabo:9282" and seen["wait_s"] == 0
