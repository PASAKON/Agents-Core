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
    assert r"(?<![A-Za-z0-9])K-\d{8}-\d+(?![A-Za-z0-9])" in cfg["caption_banned_internal_patterns"]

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


def test_bad_line_in_experiments_jsonl_skips_does_not_persist_and_digest_succeeds(tmp_path: Path, monkeypatch: Any):
    cfg = cgo_daily.load_config(ROOT / "config" / "cgo-daily.yaml")
    date_str = "2026-12-29"
    store = tmp_path / "state" / "cgo" / "store"
    store.mkdir(parents=True)
    exp_path = store / "experiments.jsonl"

    good_old_unstarted = json.dumps({
        "exp_id": "K-20261201-001",
        "lane": "cos",
        "channel_or_scope": "line_oa",
        "owner_role": "cos",
        "status": "draft",
    }, ensure_ascii=False)
    bad_json_line = "{not-valid-json"
    good_due_active = json.dumps({
        "exp_id": "K-20261222-050",
        "lane": "cmo",
        "channel_or_scope": "black_liquidity",
        "owner_role": "cgo",
        "pass_bar_expr": "views_d3 >= 1000",
        "start_date_th": "2026-12-22",
        "eval_date_th": "2026-12-29",
        "status": "active",
    }, ensure_ascii=False)
    raw_content = "\n".join([good_old_unstarted, bad_json_line, good_due_active]) + "\n"
    exp_path.write_text(raw_content, encoding="utf-8")
    before_bytes = exp_path.read_bytes()

    # 1. load_experiments skips bad line and returns the 2 valid rows
    rows, bad = ce.load_experiments_with_errors(store)
    assert [r["exp_id"] for r in rows] == ["K-20261201-001", "K-20261222-050"]
    assert len(bad) == 1 and bad[0]["line_no"] == 2
    assert len(ce.load_experiments(store)) == 2

    # 2. reconcile must report bad line and NOT persist (even though K-20261201-001 hits 14d TTL!)
    rec = ce.reconcile_experiments(store, date_th=date_str, persist=True)
    assert rec["bad_line_count"] == 1
    assert rec["persist_skipped"] is True
    assert [x["exp_id"] for x in rec["exp_due"]] == ["K-20261222-050"]
    assert exp_path.read_bytes() == before_bytes

    # 3. upsert refuses to drop malformed lines silently
    with pytest.raises(ValueError, match="malformed line"):
        ce.upsert_experiment(store, {"exp_id": "K-20261229-099", "status": "draft"})
    assert exp_path.read_bytes() == before_bytes

    # 4. build_daily_digest still completes, reports missing_data row, and leaves file bytes unchanged
    digest = cgo_daily.build_daily_digest(date_str=date_str, cfg=cfg, root=tmp_path)
    assert [x["exp_id"] for x in digest["exp_due"]] == ["K-20261222-050"]
    exp_missing = [m for m in digest["missing_data"] if m["source"] == "experiments" and m["field"] == "experiments.jsonl"]
    assert len(exp_missing) == 1
    assert "malformed_lines:1" in exp_missing[0]["reason"]
    assert exp_path.read_bytes() == before_bytes

    # 5. Even if reconcile_experiments raises unexpectedly, both call sites in cgo_daily keep going
    _write_json(tmp_path / "state" / "cgo" / "bl" / f"pull-{date_str}.json", {
        "pull_date": date_str,
        "videos": [{"video_id": "v_ok", "post_time_utc": "2026-12-26T10:00:00Z", "views": 900}],
    })

    def _boom(*_a: Any, **_kw: Any) -> Any:
        raise RuntimeError("boom_corrupt_store")

    monkeypatch.setattr(ce, "reconcile_experiments", _boom)

    def fake_run(cmd: list[str], *, timeout: float) -> Any:
        return SimpleNamespace(returncode=0 if "black_liquidity" in cmd else 1, stdout="", stderr="")

    digest_boom = cgo_daily.run_pull_pipeline(
        date_str=date_str,
        cfg=cfg,
        root=tmp_path,
        run_cmd=fake_run,
        now=datetime(2026, 12, 29, 0, 0, tzinfo=timezone.utc),
    )
    assert digest_boom["step_statuses"]["intel_export_latest"]["status"] == "ok"
    assert digest_boom["step_statuses"]["intel_experiments_inject"]["status"] == "failed"
    assert any(
        m["source"] == "experiments" and m["field"] == "experiments.jsonl" and "boom_corrupt_store" in m["reason"]
        for m in digest_boom["missing_data"]
    )
    assert (tmp_path / "state" / "cgo" / "daily-intel" / "latest.yaml").is_file()


def test_sync_postgres_issues_no_create_and_reports_missing_table():
    executed: list[tuple[str, tuple[Any, ...]]] = []

    class _FakeConn:
        def execute(self, sql: str, params: tuple[Any, ...] = ()) -> None:
            executed.append((sql, params))

    sample = ce.normalize_experiment({
        "exp_id": "K-20261229-001",
        "lane": "cmo",
        "channel_or_scope": "black_liquidity",
        "owner_role": "cgo",
        "pass_bar_expr": "views_d3 >= 1000",
        "status": "active",
    })
    res = ce.sync_postgres([sample], conn=_FakeConn())
    assert res == {"experiments_synced": 1}
    assert len(executed) == 1
    sql_text = executed[0][0]
    assert sql_text.lstrip().upper().startswith("INSERT INTO CGO_EXPERIMENTS")
    assert "CREATE" not in sql_text.upper()
    assert "ALTER" not in sql_text.upper()
    assert "DROP" not in sql_text.upper()

    class UndefinedTable(Exception):
        pass

    class _MissingTableConn:
        def execute(self, sql: str, params: tuple[Any, ...] = ()) -> None:
            raise UndefinedTable('relation "cgo_experiments" does not exist')

    with pytest.raises(RuntimeError, match=r"schemas/cgo_experiments_124\.sql"):
        ce.sync_postgres([sample], conn=_MissingTableConn())


def test_sync_db_without_org_db_url_fails_loudly(tmp_path: Path, monkeypatch: Any, capsys: Any):
    monkeypatch.delenv("ORG_DB_URL", raising=False)
    store = tmp_path / "store"
    exp_json = tmp_path / "exp.json"
    _write_json(exp_json, {"exp_id": "K-20261229-002", "lane": "cmo", "status": "draft"})

    # Direct call fails loudly
    with pytest.raises(RuntimeError, match="ORG_DB_URL"):
        ce.upsert_experiment(store, {"exp_id": "K-20261229-002"}, sync_db=True)

    # CLI upsert --sync-db returns non-zero with ORG_DB_URL error
    rc_upsert = ce.main(["upsert", "--file", str(exp_json), "--store-dir", str(store), "--sync-db"])
    assert rc_upsert != 0
    assert "ORG_DB_URL" in capsys.readouterr().err

    # Seed offline first, then verify activate/status --sync-db also fail loudly without ORG_DB_URL
    assert ce.main(["upsert", "--file", str(exp_json), "--store-dir", str(store)]) == 0
    rc_act = ce.main([
        "activate", "K-20261229-002",
        "--pass-bar", "views >= 100",
        "--store-dir", str(store),
        "--sync-db",
    ])
    assert rc_act != 0
    assert "ORG_DB_URL" in capsys.readouterr().err

    rc_st = ce.main(["status", "K-20261229-002", "archived", "--store-dir", str(store), "--sync-db"])
    assert rc_st != 0
    assert "ORG_DB_URL" in capsys.readouterr().err
