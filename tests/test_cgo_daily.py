"""Offline tests for the zero-model daily CGO viral-loop pipeline (06:30 TH pull + digest + 08:50 TH wake)."""
from __future__ import annotations

import configparser
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
from typing import Any

from tools import cgo_daily

ROOT = Path(__file__).resolve().parent.parent


def _write_json(path: Path, obj: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")


def _cfg() -> dict[str, Any]:
    return cgo_daily.load_config(ROOT / "config" / "cgo-daily.yaml")


def test_pull_continues_on_captcha_and_signed_out_and_alerts_cgo_once(tmp_path: Path) -> None:
    cfg = _cfg()
    alerts: list[tuple[str, str]] = []
    calls: list[list[str]] = []
    now = datetime(2026, 12, 28, 0, 0, tzinfo=timezone.utc)  # 07:00 BKK

    def fake_run(cmd: list[str], *, timeout: float) -> Any:
        calls.append(list(cmd))
        if "--account" in cmd and "black_liquidity" in cmd:
            return SimpleNamespace(returncode=3, stdout="", stderr="CAPTCHA")
        if "--account" in cmd and "mypasakon" in cmd:
            return SimpleNamespace(returncode=4, stdout="SIGNED_OUT", stderr="")
        if "--channel" in cmd and "jadetally" in cmd:
            assert "--init-reach-job" not in cmd
            return SimpleNamespace(returncode=0, stdout=json.dumps({"summary": {"views": 500}}), stderr="")
        if "--channel" in cmd and "blackliquidity" in cmd:
            return SimpleNamespace(returncode=2, stdout="", stderr="insufficientAuthenticationScopes")
        raise AssertionError(f"unexpected cmd: {cmd}")

    d1 = cgo_daily.run_pull_pipeline(
        date_str="2026-12-28",
        cfg=cfg,
        root=tmp_path,
        run_cmd=fake_run,
        alert_sender=lambda s, b: alerts.append((s, b)) or True,
        now=now,
    )
    assert d1["step_statuses"]["tiktok_black_liquidity"]["exit_code"] == 3
    assert d1["step_statuses"]["tiktok_black_liquidity"]["reason"] == "captcha"
    assert d1["step_statuses"]["tiktok_mypasakon"]["exit_code"] == 4
    assert d1["step_statuses"]["tiktok_mypasakon"]["reason"] == "signed_out"
    assert d1["step_statuses"]["yt_jadetally"]["status"] == "ok"
    assert d1["step_statuses"]["yt_blackliquidity"]["status"] == "failed"
    assert d1["step_statuses"]["yt_mypasakon"]["status"] == "skipped"
    assert d1["step_statuses"]["yt_mypasakon"]["reason"] == "not_configured_in_yt_jadetally"
    assert len(alerts) == 2
    assert any("captcha" in s for s, _ in alerts)
    assert any("signed_out" in s for s, _ in alerts)
    # Digest written even with failures, and manifest placed in CMO shared daily dir
    assert (tmp_path / "state" / "cgo" / "daily-digest-2026-12-28.json").is_file()
    assert (tmp_path / "state" / "cgo" / "daily" / "2026-12-28" / "manifest.json").is_file()
    assert (tmp_path / "state" / "cgo" / "daily" / "2026-12-28" / "yt-jadetally.json").is_file()

    # Re-run same day: alerts deduped (still 2 total, no spam)
    cgo_daily.run_pull_pipeline(
        date_str="2026-12-28",
        cfg=cfg,
        root=tmp_path,
        run_cmd=fake_run,
        alert_sender=lambda s, b: alerts.append((s, b)) or True,
        now=now,
    )
    assert len(alerts) == 2
    # Both TikTok calls respected --wait-lock 1800
    assert any("--wait-lock" in c and "1800" in c for c in calls if "black_liquidity" in c)
    assert any("--wait-lock" in c and "1800" in c for c in calls if "mypasakon" in c)


def test_digest_anomalies_d3_d7_d30_retention_map_and_null_reasons(tmp_path: Path) -> None:
    cfg = _cfg()
    date_str = "2026-12-28"
    now = datetime(2026, 12, 28, 1, 0, tzinfo=timezone.utc)  # 08:00 BKK

    # Prior D+3 snapshot for a D+30 clip (posted 2026-11-28 -> D+3 was 2026-12-01)
    _write_json(tmp_path / "state" / "cgo" / "bl" / "pull-2026-12-01.json", {
        "videos": [{"video_id": "v_d30_ok", "views": 1000}],
    })

    _write_json(tmp_path / "state" / "cgo" / "bl" / f"pull-{date_str}.json", {
        "videos": [
            # [a] 24h anomalies: glued hashtag + fyp_ineligible + drop 3s->5s > 15 (negative field)
            {
                "video_id": "v_24h_bad",
                "post_time_utc": (now - timedelta(hours=6)).isoformat().replace("+00:00", "Z"),
                "caption": "ทดสอบ #forex#gold #a #b #c #d #e",
                "views": 200,
                "drop_3s_to_5s_pts": -22.0,
                "hold_3s_pct": 55.0,
                "hold_5s_pct": 33.0,
                "fyp_ineligible": True,
                "fyp_ineligible_reason": "unoriginal_content",
            },
            # [a] 24h ms-scaled retention curve drop (older BL format: t_s in ms!)
            {
                "video_id": "v_24h_ms",
                "post_time_utc": (now - timedelta(hours=10)).isoformat().replace("+00:00", "Z"),
                "caption": "clean #a #b",
                "views": 300,
                "duration_s": 60.0,
                "retention_curve": [
                    {"t_s": 0, "pct": 100.0},
                    {"t_s": 3000, "pct": 60.0},
                    {"t_s": 5000, "pct": 40.0},
                ],
            },
            # [b] D+3 PASS with full metrics
            {
                "video_id": "v_d3_pass",
                "post_time_utc": (now - timedelta(days=3)).isoformat().replace("+00:00", "Z"),
                "views": 1500,
                "new_followers": 15,
                "hold_3s_pct": 50.0,
                "hold_5s_pct": 40.0,
                "hold_10s_pct": 30.0,
                "drop_3s_to_5s_pts": -10.0,
            },
            # [b] D+3 FAIL with missing retention/followers -> MUST be null + reason (never 0)
            {
                "video_id": "v_d3_fail_missing",
                "post_time_utc": (now - timedelta(days=3)).isoformat().replace("+00:00", "Z"),
                "views": 400,
            },
            # [c] D+7
            {
                "video_id": "v_d7",
                "post_time_utc": (now - timedelta(days=7)).isoformat().replace("+00:00", "Z"),
                "views": 2000,
                "saves": 40,
                "traffic_sources": {"search": 12.5},
            },
            # [c] D+30 with historical D+3 snapshot
            {
                "video_id": "v_d30_ok",
                "post_time_utc": (now - timedelta(days=30)).isoformat().replace("+00:00", "Z"),
                "views": 3500,
                "saves": 70,
                "traffic_sources": {"search": 8.0},
            },
        ],
    })

    # YouTube Shorts 0-view streak >= 2
    _write_json(tmp_path / "state" / "cgo" / "daily" / date_str / "yt-jadetally.json", {
        "summary": {"views": 100},
        "shorts": [
            {"video_id": "yt3", "published_at": "2026-12-27T10:00:00Z", "views": 0},
            {"video_id": "yt2", "published_at": "2026-12-26T10:00:00Z", "views": 0},
            {"video_id": "yt1", "published_at": "2026-12-25T10:00:00Z", "views": 42},
        ],
    })

    # [d] First check WITHOUT retention_map.csv -> null + reason
    d_no_map = cgo_daily.build_daily_digest(date_str=date_str, cfg=cfg, root=tmp_path, now=now)
    assert d_no_map["top_retention_drops"] == {"items": None, "reason": "missing_retention_map_csv"}

    # Check [a] anomalies
    kinds = {(a["video_id"], a["kind"]) for a in d_no_map["anomalies"]}
    assert ("v_24h_bad", "hashtag_issue") in kinds
    assert ("v_24h_bad", "fyp_ineligible") in kinds
    assert ("v_24h_bad", "drop_3s_to_5s") in kinds
    assert ("v_24h_ms", "drop_3s_to_5s") in kinds
    assert any(a["kind"] == "yt_shorts_zero_views_streak" and a["value"] == 2 for a in d_no_map["anomalies"])

    # Check [b] D+3
    d3_map = {x["video_id"]: x for x in d_no_map["d3_due"]}
    assert d3_map["v_d3_pass"]["verdict"] == "PASS"
    assert d3_map["v_d3_pass"]["hold_10s_over_3s"] == 0.6
    assert d3_map["v_d3_pass"]["drop_3s_to_5s_pts"] == 10.0
    assert d3_map["v_d3_pass"]["follows_per_1k"] == 10.0

    assert d3_map["v_d3_fail_missing"]["verdict"] == "FAIL"
    assert d3_map["v_d3_fail_missing"]["hold_10s_over_3s"] is None
    assert d3_map["v_d3_fail_missing"]["hold_10s_over_3s_reason"] is not None
    assert d3_map["v_d3_fail_missing"]["follows_per_1k"] is None
    assert d3_map["v_d3_fail_missing"]["follows_reason"] is not None

    # Check [c] D+7 and D+30
    assert d_no_map["d7_due"][0]["search_pct"] == 12.5
    assert d_no_map["d7_due"][0]["saves_per_1k"] == 20.0
    assert d_no_map["d7_due"][0]["ratio_30d_over_3d"] is None
    assert d_no_map["d30_due"][0]["ratio_30d_over_3d"] == 3.5

    # Now add retention_map.csv -> top 3 steepest 1s drops
    rmap = tmp_path / "state" / "cgo" / "daily" / date_str / "retention_map.csv"
    rmap.write_text(
        "t_s,pct\n0,100\n1,82\n2,70\n3,68\n4,53\n5,49\n",
        encoding="utf-8",
    )
    d_with_map = cgo_daily.build_daily_digest(date_str=date_str, cfg=cfg, root=tmp_path, now=now)
    drops = d_with_map["top_retention_drops"]["items"]
    assert len(drops) == 3
    assert drops[0]["second"] == 0.0 and drops[0]["drop_pct"] == 18.0
    assert drops[1]["second"] == 3.0 and drops[1]["drop_pct"] == 15.0
    assert drops[2]["second"] == 1.0 and drops[2]["drop_pct"] == 12.0


def test_wake_gate_silent_when_clean_wakes_on_failure_and_dedupes(tmp_path: Path) -> None:
    cfg = _cfg()
    date_str = "2026-12-28"
    digest_path = tmp_path / "state" / "cgo" / f"daily-digest-{date_str}.json"
    sent: list[tuple[str, str]] = []

    # 1. Missing digest -> MUST wake (never treat missing data as "no changes")
    r_miss = cgo_daily.run_wake(
        date_str=date_str, cfg=cfg, root=tmp_path, sender_fn=lambda s, b: sent.append((s, b)) or True
    )
    assert r_miss["woken"] is True and "digest_missing" in r_miss["reasons"]
    # Second call same day -> deduped
    r_dup = cgo_daily.run_wake(
        date_str=date_str, cfg=cfg, root=tmp_path, sender_fn=lambda s, b: sent.append((s, b)) or True
    )
    assert r_dup["woken"] is False and len(sent) == 1

    # 2. Clean digest (0 new, 0 due, 0 anomalies, 0 failed) -> silent
    digest_29 = tmp_path / "state" / "cgo" / "daily-digest-2026-12-29.json"
    _write_json(digest_29, {
        "failed_steps": [], "anomalies": [], "new_clips": [], "d3_due": [], "d7_due": [], "d30_due": [],
    })
    sent2: list[tuple[str, str]] = []
    r_quiet = cgo_daily.run_wake(
        date_str="2026-12-29", cfg=cfg, root=tmp_path, sender_fn=lambda s, b: sent2.append((s, b)) or True
    )
    assert r_quiet["woken"] is False and r_quiet["action"] == "skipped_quiet"

    # 3. Failed step with 0 new clips -> MUST wake
    _write_json(digest_29, {
        "failed_steps": [{"step": "tiktok_black_liquidity", "reason": "captcha"}],
        "anomalies": [], "new_clips": [], "d3_due": [], "d7_due": [], "d30_due": [],
    })
    r_fail = cgo_daily.run_wake(
        date_str="2026-12-29", cfg=cfg, root=tmp_path, sender_fn=lambda s, b: sent2.append((s, b)) or True
    )
    assert r_fail["woken"] is True and "failed_steps=1" in r_fail["reasons"]
    assert "do NOT treat as no change" in sent2[0][1]


def test_systemd_units_and_installer_lifecycle(tmp_path: Path) -> None:
    for fname, cal in (
        ("org-cgo-daily.timer", "*-*-* 06:30:00 Asia/Bangkok"),
        ("org-cgo-daily-wake.timer", "*-*-* 08:50:00 Asia/Bangkok"),
    ):
        cp = configparser.ConfigParser(interpolation=None, strict=False)
        cp.optionxform = str  # type: ignore[assignment]
        cp.read_string((ROOT / "deploy" / "systemd" / fname).read_text(encoding="utf-8"))
        assert cp["Timer"]["OnCalendar"] == cal
        assert cp["Timer"]["Persistent"] == "true"

    svc_txt = (ROOT / "deploy" / "systemd" / "org-cgo-daily.service").read_text(encoding="utf-8")
    assert "-m tools.cgo_daily pull --json" in svc_txt
    assert "with-org-db-env.sh" in svc_txt
    assert "CPUQuota=" in svc_txt and "MemoryMax=" in svc_txt

    installer = ROOT / "scripts" / "install-cgo-daily.sh"
    assert subprocess.run(["bash", "-n", str(installer)], capture_output=True, text=True).returncode == 0

    sd = tmp_path / "systemd"
    fake_log = tmp_path / "systemctl.log"
    fake_ctl = tmp_path / "fake-systemctl"
    fake_ctl.write_text(f'#!/usr/bin/env bash\necho "$@" >> "{fake_log}"\nexit 0\n', encoding="utf-8")
    os.chmod(fake_ctl, 0o755)
    env = {**os.environ, "REPO_ROOT": str(ROOT), "SYSTEMD_DIR": str(sd), "SYSTEMCTL": str(fake_ctl), "PYTHON_BIN": sys.executable}

    assert subprocess.run(["bash", str(installer), "--dry-run"], env=env, capture_output=True, text=True).returncode == 0
    assert not sd.exists()
    assert subprocess.run(["bash", str(installer), "--apply"], env=env, capture_output=True, text=True).returncode == 0
    assert (sd / "org-cgo-daily.timer").is_file() and (sd / "org-cgo-daily-wake.timer").is_file()
    assert subprocess.run(["bash", str(installer), "--rollback"], env=env, capture_output=True, text=True).returncode == 0
    assert not (sd / "org-cgo-daily.timer").exists() and not (sd / "org-cgo-daily-wake.timer").exists()


def test_pull_dry_run_writes_zero_files_even_over_existing_digest(tmp_path: Path) -> None:
    cfg = _cfg()
    date_str = "2026-12-28"
    digest_path = tmp_path / "state" / "cgo" / f"daily-digest-{date_str}.json"
    original = {"date": date_str, "failed_steps": [{"step": "tiktok_black_liquidity", "reason": "captcha"}]}
    _write_json(digest_path, original)

    def snapshot(root: Path) -> dict[str, bytes]:
        return {str(p.relative_to(root)): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}

    dirs_before = {str(p.relative_to(tmp_path)) for p in tmp_path.rglob("*") if p.is_dir()}
    before = snapshot(tmp_path)

    plan = cgo_daily.run_pull_pipeline(date_str=date_str, cfg=cfg, root=tmp_path, dry_run=True)
    assert plan["dry_run"] is True
    assert snapshot(tmp_path) == before
    dirs_after = {str(p.relative_to(tmp_path)) for p in tmp_path.rglob("*") if p.is_dir()}
    assert dirs_after == dirs_before
    assert json.loads(digest_path.read_text(encoding="utf-8")) == original


def test_digest_reads_step_statuses_from_manifest_and_flags_missing_manifest(tmp_path: Path) -> None:
    cfg = _cfg()
    date_str = "2026-12-28"
    # 1. No manifest.json -> recorded as failed step
    d_no_manifest = cgo_daily.build_daily_digest(date_str=date_str, cfg=cfg, root=tmp_path)
    assert any(fs["step"] == "manifest" and "missing_manifest_json" in str(fs["reason"]) for fs in d_no_manifest["failed_steps"])

    # 2. manifest.json with failed pull -> preserved when digest rebuilds
    _write_json(tmp_path / "state" / "cgo" / "daily" / date_str / "manifest.json", {
        "date": date_str,
        "step_statuses": {
            "tiktok_black_liquidity": {"status": "failed", "exit_code": 3, "reason": "captcha"},
            "tiktok_mypasakon": {"status": "ok", "exit_code": 0, "reason": None},
        },
    })
    d_with_manifest = cgo_daily.build_daily_digest(date_str=date_str, cfg=cfg, root=tmp_path)
    assert len(d_with_manifest["failed_steps"]) == 1
    assert d_with_manifest["failed_steps"][0]["step"] == "tiktok_black_liquidity"
    assert d_with_manifest["failed_steps"][0]["reason"] == "captcha"


def test_wake_splits_already_sent_and_unavailable_exit_codes(tmp_path: Path) -> None:
    cfg = _cfg()
    # 1. Unavailable CGO room -> exit_code 1
    r_unavail = cgo_daily.run_wake(date_str="2026-12-28", cfg=cfg, root=tmp_path, sender_fn=lambda *_: False)
    assert r_unavail["action"] == "cgo_unavailable"
    assert r_unavail["woken"] is False
    assert r_unavail["exit_code"] == 1

    # 2. Success then repeat same day -> skipped_already_sent with exit_code 0
    r_ok = cgo_daily.run_wake(date_str="2026-12-28", cfg=cfg, root=tmp_path, sender_fn=lambda *_: True)
    assert r_ok["action"] == "woke_cgo" and r_ok["exit_code"] == 0
    r_dup = cgo_daily.run_wake(date_str="2026-12-28", cfg=cfg, root=tmp_path, sender_fn=lambda *_: True)
    assert r_dup["action"] == "skipped_already_sent" and r_dup["exit_code"] == 0


def test_timeout_sends_sigterm_first_and_releases_lock(tmp_path: Path) -> None:
    lock_file = tmp_path / "browser.lock"
    child_code = (
        "import pathlib, signal, time\n"
        f"lf = pathlib.Path({str(lock_file)!r})\n"
        "lf.write_text('held')\n"
        "def on_term(_s, _f):\n"
        "    raise SystemExit(143)\n"
        "signal.signal(signal.SIGTERM, on_term)\n"
        "try:\n"
        "    time.sleep(30)\n"
        "finally:\n"
        "    lf.unlink(missing_ok=True)\n"
    )
    raised = False
    try:
        cgo_daily._default_run_cmd([sys.executable, "-c", child_code], timeout=0.4, grace_s=5.0)
    except subprocess.TimeoutExpired:
        raised = True
    assert raised is True
    assert not lock_file.exists(), "child SIGTERM handler must release lock before exit"


def test_d30_older_than_30d_records_explicit_analytics_window_reason(tmp_path: Path) -> None:
    cfg = _cfg()
    date_str = "2026-12-28"
    now = datetime(2026, 12, 28, 1, 0, tzinfo=timezone.utc)
    _write_json(tmp_path / "state" / "cgo" / "bl" / f"pull-{date_str}.json", {
        "videos": [{
            "video_id": "v_d30_old",
            "post_time_utc": (now - timedelta(days=30, hours=2)).isoformat().replace("+00:00", "Z"),
            "views": 5000,
            "saves": 50,
            "older_than_30d": True,
            "within_30d": False,
        }],
    })
    d = cgo_daily.build_daily_digest(date_str=date_str, cfg=cfg, root=tmp_path, now=now)
    assert len(d["d30_due"]) == 1
    assert d["d30_due"][0]["search_pct"] is None
    assert d["d30_due"][0]["search_reason"] == "outside_bl_studio_pull_30d_analytics_window"
    assert any(m["field"] == "d30_per_video_analytics" for m in d["missing_data"])


def test_zero_video_count_marks_step_failed(tmp_path: Path) -> None:
    cfg = _cfg()
    date_str = "2026-12-28"
    now = datetime(2026, 12, 28, 1, 0, tzinfo=timezone.utc)
    _write_json(tmp_path / "state" / "cgo" / "bl" / f"pull-{date_str}.json", {
        "account_window": {"follower_num": 2962},
        "videos": [],
    })
    _write_json(tmp_path / "state" / "cgo" / "mpk" / f"pull-{date_str}.json", {
        "account_window": {"follower_num": 83024},
        "videos": [{"video_id": "v1", "post_time_utc": (now - timedelta(hours=2)).isoformat().replace("+00:00", "Z"), "views": 10}],
    })
    statuses = {
        "tiktok_black_liquidity": {"status": "ok", "exit_code": 0, "reason": None},
        "tiktok_mypasakon": {"status": "ok", "exit_code": 0, "reason": None},
    }
    d = cgo_daily.build_daily_digest(date_str=date_str, cfg=cfg, root=tmp_path, step_statuses=statuses, now=now)
    assert d["accounts"]["black_liquidity"]["video_count"] == 0
    assert d["step_statuses"]["tiktok_black_liquidity"]["status"] == "failed"
    assert d["step_statuses"]["tiktok_black_liquidity"]["reason"] == "empty_video_list"
    assert any(f["step"] == "tiktok_black_liquidity" and f["reason"] == "empty_video_list" for f in d["failed_steps"])
    assert d["step_statuses"]["tiktok_mypasakon"]["status"] == "ok"


def test_pull_refreshes_intel_store_and_latest_yaml_idempotently(tmp_path: Path, monkeypatch: Any) -> None:
    cfg = _cfg()
    date_str = "2026-12-28"
    now = datetime(2026, 12, 28, 0, 0, tzinfo=timezone.utc)
    _write_json(tmp_path / "state" / "cgo" / "bl" / f"pull-{date_str}.json", {
        "pull_date": date_str,
        "videos": [{
            "video_id": "v_own_1",
            "post_time_utc": "2026-12-25T10:00:00Z",
            "views": 1800,
            "likes": 90,
            "comments": 5,
            "shares": 3,
            "saves": 12,
        }],
    })
    comp_payload = {
        "schema_version": "competitor-fetch.v2.1",
        "snapshot_date_th": date_str,
        "sources": {
            "competitor_youtube": {"status": "ok"},
            "competitor_tiktok": {"status": "awaiting_api_key"},
        },
        "items": [{
            "channel_id": "comp_a",
            "platform": "yt_shorts",
            "content_id": "yt_comp_1",
            "post_time_utc": "2026-12-25T08:00:00Z",
            "views": 2400,
            "likes": 120,
        }],
    }

    def fake_comp_fetch(*, date_th: str | None = None, out_path: Path | None = None, **_: Any) -> dict[str, Any]:
        if out_path is not None:
            _write_json(out_path, comp_payload)
        return comp_payload

    monkeypatch.setattr("tools.competitor_fetch.run_competitor_fetch", fake_comp_fetch)

    def fake_run(cmd: list[str], *, timeout: float) -> Any:
        if "--account" in cmd and "black_liquidity" in cmd:
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        if "--account" in cmd and "mypasakon" in cmd:
            return SimpleNamespace(returncode=1, stdout="", stderr="failed")
        return SimpleNamespace(returncode=2, stdout="", stderr="skip")

    d1 = cgo_daily.run_pull_pipeline(date_str=date_str, cfg=cfg, root=tmp_path, run_cmd=fake_run, now=now)
    latest_path = tmp_path / "state" / "cgo" / "daily-intel" / "latest.yaml"
    assert d1["step_statuses"]["intel_ingest_own_black_liquidity"]["status"] == "ok"
    assert d1["step_statuses"]["intel_ingest_own_mypasakon"]["status"] == "skipped"
    assert d1["step_statuses"]["intel_ingest_competitors"]["status"] == "ok"
    assert d1["step_statuses"]["intel_score"]["status"] == "ok"
    assert d1["step_statuses"]["intel_export_latest"]["status"] == "ok"
    assert latest_path.is_file()
    first_bytes = latest_path.read_bytes()
    assert not latest_path.with_suffix(".yaml.tmp").exists()

    reg_path = tmp_path / "state" / "cgo" / "store" / "content_registry.jsonl"
    snap_path = tmp_path / "state" / "cgo" / "store" / "content_snapshots-2026-12.jsonl"
    reg_count_1 = len([ln for ln in reg_path.read_text(encoding="utf-8").splitlines() if ln.strip()])
    snap_count_1 = len([ln for ln in snap_path.read_text(encoding="utf-8").splitlines() if ln.strip()])
    assert reg_count_1 == 2
    assert snap_count_1 == 2

    # Run a second time on the same day: identical file bytes and zero duplicate rows.
    cgo_daily.run_pull_pipeline(date_str=date_str, cfg=cfg, root=tmp_path, run_cmd=fake_run, now=now)
    assert latest_path.read_bytes() == first_bytes
    assert len([ln for ln in reg_path.read_text(encoding="utf-8").splitlines() if ln.strip()]) == reg_count_1
    assert len([ln for ln in snap_path.read_text(encoding="utf-8").splitlines() if ln.strip()]) == snap_count_1


def test_intel_never_overwrites_good_latest_on_failure_or_older_date_and_wake_reports_reason(tmp_path: Path) -> None:
    cfg = _cfg()
    date_str = "2026-12-28"
    now = datetime(2026, 12, 28, 0, 0, tzinfo=timezone.utc)
    latest_path = tmp_path / "state" / "cgo" / "daily-intel" / "latest.yaml"
    latest_path.parent.mkdir(parents=True, exist_ok=True)
    good_yaml = "schema_version: cgo-daily-intel.v2.1\ndate_th: '2026-12-29'\nregistry_count: 5\nsnapshot_count: 5\n"
    latest_path.write_text(good_yaml, encoding="utf-8")

    # 1. All pulls fail -> existing latest.yaml untouched + failed step recorded.
    def fail_run(cmd: list[str], *, timeout: float) -> Any:
        return SimpleNamespace(returncode=1, stdout="", stderr="err")

    d_fail = cgo_daily.run_pull_pipeline(date_str=date_str, cfg=cfg, root=tmp_path, run_cmd=fail_run, now=now)
    assert latest_path.read_text(encoding="utf-8") == good_yaml
    assert d_fail["step_statuses"]["intel_export_latest"]["status"] == "failed"
    assert d_fail["step_statuses"]["intel_export_latest"]["reason"] == "no_successful_pull_ingested"

    # Existing wake alert letter includes the reason, once a day.
    sent: list[tuple[str, str]] = []
    r1 = cgo_daily.run_wake(date_str=date_str, cfg=cfg, root=tmp_path, sender_fn=lambda s, b: sent.append((s, b)) or True)
    r2 = cgo_daily.run_wake(date_str=date_str, cfg=cfg, root=tmp_path, sender_fn=lambda s, b: sent.append((s, b)) or True)
    assert r1["woken"] is True and r2["action"] == "skipped_already_sent"
    assert len(sent) == 1
    assert "Daily intel (latest.yaml) NOT renewed: no_successful_pull_ingested" in sent[0][1]

    # 2. Successful pull for an older date (2026-12-28) must NOT overwrite newer latest.yaml (2026-12-29).
    _write_json(tmp_path / "state" / "cgo" / "bl" / f"pull-{date_str}.json", {
        "pull_date": date_str,
        "videos": [{"video_id": "v_old_1", "post_time_utc": "2026-12-25T10:00:00Z", "views": 900}],
    })

    def ok_bl(cmd: list[str], *, timeout: float) -> Any:
        return SimpleNamespace(returncode=0 if "black_liquidity" in cmd else 1, stdout="", stderr="")

    d_older = cgo_daily.run_pull_pipeline(date_str=date_str, cfg=cfg, root=tmp_path, run_cmd=ok_bl, now=now)
    assert latest_path.read_text(encoding="utf-8") == good_yaml
    assert d_older["step_statuses"]["intel_export_latest"]["status"] == "failed"
    assert "existing_latest_newer:2026-12-29>2026-12-28" == d_older["step_statuses"]["intel_export_latest"]["reason"]

