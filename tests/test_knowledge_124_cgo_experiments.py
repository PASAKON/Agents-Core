"""Offline unit tests for #124 PR 3: cgo_experiments schema/CLI + cgo_daily exp_due integration."""
from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent

from tools import cgo_daily  # noqa: E402
from tools import cgo_experiments as ce  # noqa: E402
from tools import script_preflight as sp  # noqa: E402


def _write_json(path: Path, obj: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")


def _write_jsonl(path: Path, rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8")


def test_sql_schema_offline_contract():
    sql = (ROOT / "schemas" / "cgo_experiments_124.sql").read_text(encoding="utf-8")
    assert "CREATE TABLE IF NOT EXISTS cgo_experiments" in sql
    assert "DO NOT APPLY LIVE" in sql
    for col in ce.COLUMNS:
        assert col in sql, f"missing column {col} in schemas/cgo_experiments_124.sql"
    assert "^K-[0-9]{8}-[0-9]{3}$" in sql
    assert "pass_bar_expr IS NOT NULL" in sql
    assert "CREATE INDEX IF NOT EXISTS" in sql


def test_exp_id_validation_and_pass_bar_required_before_active(tmp_path: Path):
    store = tmp_path / "store"
    for bad_id in ("EXP-1", "K-2026122-001", "K-20261229-01", "k-20261229-001", ""):
        with pytest.raises(ValueError, match="invalid exp_id"):
            ce.upsert_experiment(store, {"exp_id": bad_id})

    # Draft without pass_bar_expr is allowed
    draft = ce.upsert_experiment(store, {
        "exp_id": "K-20261229-001",
        "source_ref": "KB#124",
        "lane": "cmo",
        "channel_or_scope": "black_liquidity",
        "owner_role": "cgo",
        "axis": "hook",
        "hypothesis": "Shorter opener improves 3s hold",
        "baseline_arm": "standard_hook",
        "candidate_arm": "cold_open_hook",
        "metric_primary": "hold_3s_pct",
        "pass_bar_expr": None,
        "status": "draft",
    })
    assert draft["status"] == "draft"
    exp_file = store / "experiments.jsonl"
    assert exp_file.is_file()
    assert not exp_file.with_suffix(".jsonl.tmp").exists()

    # Transition to active without pass_bar_expr MUST be refused
    with pytest.raises(ValueError, match="pass_bar_expr is required"):
        ce.set_experiment_status(store, "K-20261229-001", "active", date_th="2026-12-29")

    with pytest.raises(ValueError, match="pass_bar_expr is required"):
        ce.upsert_experiment(store, {"exp_id": "K-20261229-001", "status": "active", "pass_bar_expr": "   "})

    # Activating with non-null pass_bar_expr succeeds via CLI
    assert ce.main([
        "activate", "K-20261229-001",
        "--pass-bar", "hold_3s_pct >= baseline + 5",
        "--start-date", "2026-12-29",
        "--eval-date", "2027-01-05",
        "--store-dir", str(store),
    ]) == 0
    loaded = ce.load_experiments(store)
    assert len(loaded) == 1
    assert loaded[0]["status"] == "active"
    assert loaded[0]["pass_bar_expr"] == "hold_3s_pct >= baseline + 5"


def test_unstarted_14d_ttl_auto_archive_and_non_video_overdue_flag(tmp_path: Path):
    store = tmp_path / "store"
    # Unstarted draft aged 14d -> auto-archived
    ce.upsert_experiment(store, {
        "exp_id": "K-20261215-001",
        "lane": "cos",
        "channel_or_scope": "line_oa",
        "owner_role": "cos",
        "status": "draft",
    })
    # Unstarted pending aged 13d -> kept
    ce.upsert_experiment(store, {
        "exp_id": "K-20261216-001",
        "lane": "cos",
        "channel_or_scope": "line_oa",
        "owner_role": "cos",
        "status": "pending",
    })
    # Started draft aged 20d -> NOT auto-archived
    ce.upsert_experiment(store, {
        "exp_id": "K-20261209-001",
        "lane": "cos",
        "channel_or_scope": "line_oa",
        "owner_role": "cos",
        "start_date_th": "2026-12-10",
        "status": "draft",
    })
    # Non-video active 4d overdue -> flagged (>3d)
    ce.upsert_experiment(store, {
        "exp_id": "K-20261220-001",
        "lane": "cos",
        "channel_or_scope": "closing_script",
        "owner_role": "cos",
        "pass_bar_expr": "reply_rate >= 0.25",
        "start_date_th": "2026-12-20",
        "eval_date_th": "2026-12-25",
        "status": "active",
    })
    # Non-video active exactly 3d overdue -> NOT flagged (must be >3d)
    ce.upsert_experiment(store, {
        "exp_id": "K-20261221-001",
        "lane": "cfo",
        "channel_or_scope": "pricing_tier",
        "owner_role": "cfo",
        "pass_bar_expr": "margin >= 0.40",
        "start_date_th": "2026-12-21",
        "eval_date_th": "2026-12-26",
        "status": "active",
    })
    # Video active 5d overdue -> in exp_due, NOT flagged as non-video overdue
    ce.upsert_experiment(store, {
        "exp_id": "K-20261219-001",
        "lane": "cmo",
        "channel_or_scope": "mypasakon",
        "owner_role": "cmo",
        "pass_bar_expr": "views_d3 >= 1500",
        "start_date_th": "2026-12-19",
        "eval_date_th": "2026-12-24",
        "status": "active",
    })

    res = ce.reconcile_experiments(store, date_th="2026-12-29", persist=True)
    assert [x["exp_id"] for x in res["auto_archived"]] == ["K-20261215-001"]
    assert res["auto_archived"][0]["reason"] == "unstarted_ttl_14d"

    by_id = {r["exp_id"]: r for r in ce.load_experiments(store)}
    assert by_id["K-20261215-001"]["status"] == "archived"
    assert by_id["K-20261216-001"]["status"] == "pending"
    assert by_id["K-20261209-001"]["status"] == "draft"

    assert [x["exp_id"] for x in res["overdue_non_video"]] == ["K-20261220-001"]
    assert res["overdue_non_video"][0]["overdue_days"] == 4
    assert res["overdue_non_video"][0]["owner_overdue_flag"] is True
    assert {x["exp_id"] for x in res["exp_due"]} == {"K-20261219-001", "K-20261220-001", "K-20261221-001"}


def test_evergreen_watch_shield_defers_kill_check_to_d30(tmp_path: Path):
    store = tmp_path / "store"
    # Three video experiments due on 2026-12-29, each triggering one shield condition, plus one unshielded control.
    for idx, eid in enumerate(("K-20261222-001", "K-20261222-002", "K-20261222-003", "K-20261222-004"), start=1):
        ce.upsert_experiment(store, {
            "exp_id": eid,
            "lane": "cmo",
            "channel_or_scope": "black_liquidity",
            "owner_role": "cgo",
            "pass_bar_expr": "views_d3 >= 1000",
            "start_date_th": "2026-12-22",
            "eval_date_th": "2026-12-29",
            "status": "active",
        })

    _write_jsonl(store / "content_registry.jsonl", [
        {"platform": "tiktok", "content_id": "v1", "exp_id": "K-20261222-001", "arm": "B"},
        {"platform": "tiktok", "content_id": "v2", "exp_id": "K-20261222-002", "arm": "B"},
        {"platform": "tiktok", "content_id": "v3", "exp_id": "K-20261222-003", "arm": "B"},
        {"platform": "tiktok", "content_id": "v4", "exp_id": "K-20261222-004", "arm": "B"},
    ])
    _write_jsonl(store / "content_snapshots-2026-12.jsonl", [
        # v1: D+7/D+3 = 1400/1000 = 1.4x -> SHIELDED
        {"platform": "tiktok", "content_id": "v1", "snapshot_date_th": "2026-12-25", "age_days": 3, "views_or_impressions": 1000, "saves": 5, "metrics_ext": {"search_pct": 5.0}},
        {"platform": "tiktok", "content_id": "v1", "snapshot_date_th": "2026-12-29", "age_days": 7, "views_or_impressions": 1400, "saves": 7, "metrics_ext": {"search_pct": 5.0}},
        # v2: search_pct = 20.0% -> SHIELDED
        {"platform": "tiktok", "content_id": "v2", "snapshot_date_th": "2026-12-29", "age_days": 7, "views_or_impressions": 1000, "saves": 2, "metrics_ext": {"search_pct": 20.0}},
        # v3: saves/1k = 15/1000 -> SHIELDED
        {"platform": "tiktok", "content_id": "v3", "snapshot_date_th": "2026-12-29", "age_days": 7, "views_or_impressions": 1000, "saves": 15, "metrics_ext": {"search_pct": 1.0}},
        # v4: D+7/D+3 = 1.1x, search 5%, saves/1k = 5 -> NOT shielded
        {"platform": "tiktok", "content_id": "v4", "snapshot_date_th": "2026-12-25", "age_days": 3, "views_or_impressions": 1000, "saves": 2, "metrics_ext": {"search_pct": 5.0}},
        {"platform": "tiktok", "content_id": "v4", "snapshot_date_th": "2026-12-29", "age_days": 7, "views_or_impressions": 1100, "saves": 5, "metrics_ext": {"search_pct": 5.0}},
    ])

    res = ce.reconcile_experiments(store, date_th="2026-12-29", persist=True)
    shielded_ids = {x["exp_id"] for x in res["evergreen_shielded"]}
    assert shielded_ids == {"K-20261222-001", "K-20261222-002", "K-20261222-003"}
    assert all(x["deferred_to"] == "2027-01-21" for x in res["evergreen_shielded"])
    # Unshielded control stays in exp_due immediately
    assert [x["exp_id"] for x in res["exp_due"]] == ["K-20261222-004"]

    # On D+30 (2027-01-21), the shielded experiments become due again
    res_d30 = ce.reconcile_experiments(store, date_th="2027-01-21", persist=False)
    assert {x["exp_id"] for x in res_d30["exp_due"]} == {
        "K-20261222-001", "K-20261222-002", "K-20261222-003", "K-20261222-004",
    }


def test_cgo_daily_digest_exp_due_and_latest_yaml_video_arms(tmp_path: Path):
    cfg = cgo_daily.load_config(ROOT / "config" / "cgo-daily.yaml")
    date_str = "2026-12-29"
    now = datetime(2026, 12, 29, 0, 0, tzinfo=timezone.utc)
    store = tmp_path / "state" / "cgo" / "store"

    # Active video experiment due today
    ce.upsert_experiment(store, {
        "exp_id": "K-20261222-010",
        "lane": "cmo",
        "channel_or_scope": "black_liquidity",
        "owner_role": "cgo",
        "axis": "hook",
        "baseline_arm": "A",
        "candidate_arm": "B",
        "metric_primary": "hold_3s_pct",
        "pass_bar_expr": "hold_3s_pct >= 55",
        "start_date_th": "2026-12-22",
        "eval_date_th": "2026-12-29",
        "status": "active",
    })
    # Active non-video experiment -> must NOT be injected into latest.yaml active_experiments
    ce.upsert_experiment(store, {
        "exp_id": "K-20261222-011",
        "lane": "cos",
        "channel_or_scope": "line_dm",
        "owner_role": "cos",
        "axis": "cta",
        "baseline_arm": "old_dm",
        "candidate_arm": "new_dm",
        "metric_primary": "reply_rate",
        "pass_bar_expr": "reply_rate >= 0.3",
        "start_date_th": "2026-12-22",
        "eval_date_th": "2026-12-24",
        "status": "active",
    })
    _write_json(tmp_path / "state" / "cgo" / "bl" / f"pull-{date_str}.json", {
        "pull_date": date_str,
        "videos": [{
            "video_id": "v_1",
            "post_time_utc": "2026-12-26T10:00:00Z",
            "views": 1200,
        }],
    })

    def fake_run(cmd: list[str], *, timeout: float) -> Any:
        return SimpleNamespace(returncode=0 if "black_liquidity" in cmd else 1, stdout="", stderr="")

    digest = cgo_daily.run_pull_pipeline(date_str=date_str, cfg=cfg, root=tmp_path, run_cmd=fake_run, now=now)
    assert {x["exp_id"] for x in digest["exp_due"]} == {"K-20261222-010", "K-20261222-011"}
    assert [x["exp_id"] for x in digest["exp_overdue_non_video"]] == ["K-20261222-011"]

    should_wake, reasons = cgo_daily.evaluate_wake_decision({"exp_due": digest["exp_due"]})
    assert should_wake is True and any(r.startswith("exp_due=") for r in reasons)

    latest_path = tmp_path / "state" / "cgo" / "daily-intel" / "latest.yaml"
    doc = yaml.safe_load(latest_path.read_text(encoding="utf-8"))
    active_exps = doc.get("active_experiments") or []
    assert [x["exp_id"] for x in active_exps] == ["K-20261222-010"]


def test_script_preflight_blocks_k_exp_id_in_caption(tmp_path: Path):
    cfg = yaml.safe_load((ROOT / "config" / "creative" / "script-preflight.yaml").read_text(encoding="utf-8"))
    assert r"\bK-\d{8}-\d+\b" in cfg["caption_banned_internal_patterns"]

    script = tmp_path / "s.txt"
    script.write_text("เปิดโปงโบรกสายมืดครับ อย่าให้ใครกินเงียบ", encoding="utf-8")
    meta = tmp_path / "meta.json"
    _write_json(meta, {
        "intel_date": "2026-12-29",
        "edit_template_id": "T2",
        "script_pattern_id": "S1",
        "slot_type": "organic",
        "dba_anchors": {
            "sighting_0_3s": "bl_dupe_face",
            "mid_ownership": "bl_badge_dossier",
            "end_memory_beat": "bl_sonic_id",
        },
    })
    intel = tmp_path / "latest.yaml"
    intel.write_text('generated_at: "2026-12-29T08:00:00Z"\n', encoding="utf-8")

    res = sp.check_preflight(
        channel="black_liquidity",
        script_path=script,
        meta_path=meta,
        latest_intel_path=intel,
        caption="ดูคลิปนี้เลย K-20261229-001",
        now=datetime(2026, 12, 29, 9, 0, tzinfo=timezone.utc),
    )
    assert not res.ok
    assert sp.E_CAPTION_INTERNAL_LEAK in {v.code for v in res.violations}
