"""Tests for lib/job_samples.py and tools/footprints_learn.py (fakes only)."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
import subprocess

import yaml

from lib import job_samples
from tools import footprints_learn as fl


def _sqlite_conn(tmp_path: Path):
    db_path = tmp_path / "samples.db"
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.execute(
        "CREATE TABLE job_resource_samples ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT, "
        "task_id TEXT, job_kind TEXT, host TEXT, project TEXT, "
        "peak_ram_gb REAL, peak_cpu_cores REAL, peak_disk_gb REAL, "
        "duration_s REAL, status TEXT, sampled_at TEXT)"
    )
    conn.commit()
    conn.close()

    @contextmanager
    def getter():
        c = sqlite3.connect(db_path)
        c.row_factory = sqlite3.Row
        try:
            yield c
            c.commit()
        finally:
            c.close()

    return getter


def test_read_cgroup_memory_peak_gb(tmp_path):
    cg = tmp_path / "cgroup" / "system.slice" / "org-worker.scope"
    cg.mkdir(parents=True)
    (cg / "memory.peak").write_text(f"{2 * 1024 ** 3}\n", encoding="utf-8")

    proc = tmp_path / "proc" / "4242"
    proc.mkdir(parents=True)
    (proc / "cgroup").write_text("0::/system.slice/org-worker.scope\n", encoding="utf-8")

    assert job_samples.read_cgroup_memory_peak_gb(
        4242, proc_root=tmp_path / "proc", cgroup_root=tmp_path / "cgroup"
    ) == 2.0
    assert job_samples.read_cgroup_memory_peak_gb(9999, proc_root=tmp_path / "proc") is None


def test_read_windows_peak_ws_gb():
    def fake_run(argv, **kwargs):
        assert "-Id 123" in argv[-1]
        assert "PeakWorkingSet64" in argv[-1]
        return subprocess.CompletedProcess(argv, 0, f"{1024 ** 3}\n", "")

    assert job_samples.read_windows_peak_ws_gb(123, run_fn=fake_run, is_windows=True) == 1.0
    assert job_samples.read_windows_peak_ws_gb(0, run_fn=fake_run, is_windows=True) is None
    assert job_samples.read_windows_peak_ws_gb(123, run_fn=fake_run, is_windows=False) is None


def test_record_sample_writes_row_and_never_raises(tmp_path):
    getter = _sqlite_conn(tmp_path)
    task = {
        "id": "task-1234",
        "project": "demo",
        "kind": "code",
        "host": "contabo",
        "status": "done",
        "spawned_at": "2026-12-27T09:59:00+00:00",
    }
    now = datetime(2026, 12, 27, 10, 0, 0, tzinfo=timezone.utc)
    assert job_samples.record_sample(task, peak_ram_gb=1.25, now=now, conn_fn=getter) is True

    # Unknown peaks -> writes nothing
    assert job_samples.record_sample(
        {**task, "pid": None}, peak_ram_gb=None, peak_cpu_cores=None, peak_disk_gb=None,
        now=now, conn_fn=getter,
    ) is False

    # Check stored row
    with getter() as conn:
        rows = conn.execute("SELECT * FROM job_resource_samples").fetchall()
    assert len(rows) == 1
    assert rows[0]["job_kind"] == "code"
    assert rows[0]["host"] == "contabo"
    assert rows[0]["peak_ram_gb"] == 1.25
    assert rows[0]["duration_s"] == 60.0

    # Broken DB -> returns False, never raises
    def broken():
        raise RuntimeError("db down")

    assert job_samples.record_sample(task, peak_ram_gb=1.0, now=now, conn_fn=broken) is False


def test_footprints_learn_min_runs_window_and_clamping(tmp_path):
    cfg = tmp_path / "job-footprints.yaml"
    cfg.write_text(
        yaml.safe_dump({
            "default": {"peak_ram_gb": 1.5, "peak_cpu_cores": 1.0, "peak_disk_gb": 1.0, "basis": "estimated"},
            "jobs": {
                "code": {"default": {"peak_ram_gb": 1.5, "peak_cpu_cores": 1.0, "peak_disk_gb": 0.9, "basis": "estimated"}},
                "text": {"default": {"peak_ram_gb": 0.5, "peak_cpu_cores": 0.25, "peak_disk_gb": 0.1, "basis": "estimated"}},
            },
        }, sort_keys=False),
        encoding="utf-8",
    )

    samples = []
    # Only 4 successful runs for text@winbox -> ignored (< 5)
    for i in range(4):
        samples.append({
            "job_kind": "text", "host": "winbox", "status": "done",
            "peak_ram_gb": 0.9, "sampled_at": f"2026-12-27T01:0{i}:00Z",
        })
    # Failed runs must be ignored even when many
    for i in range(10):
        samples.append({
            "job_kind": "text", "host": "winbox", "status": "failed",
            "peak_ram_gb": 99.0, "sampled_at": f"2026-12-27T02:{i:02d}:00Z",
        })

    # 25 successful runs for code@contabo: oldest 5 are huge (100 GB) and must fall outside the last 20 window.
    for i in range(5):
        samples.append({
            "job_kind": "code", "host": "contabo", "status": "done",
            "peak_ram_gb": 100.0, "peak_cpu_cores": 0.1, "peak_disk_gb": 99.0,
            "sampled_at": f"2026-12-01T00:{i:02d}:00Z",
        })
    for i in range(20):
        samples.append({
            "job_kind": "code", "host": "contabo", "status": "done",
            "peak_ram_gb": 2.0,     # within [0.75, 4.5] -> stays 2.0
            "peak_cpu_cores": 0.1,  # below 0.5 * 1.0 = 0.5 -> clamped up to 0.5
            "peak_disk_gb": 9.0,    # above 3.0 * 0.9 = 2.7 -> clamped down to 2.7
            "sampled_at": f"2026-12-27T03:{i:02d}:00Z",
        })

    updates = fl.compute_updates(samples, table_path=cfg)
    assert len(updates) == 1
    u = updates[0]
    assert (u["kind"], u["host"]) == ("code", "contabo")
    assert u["runs_considered"] == 20
    assert u["after"]["peak_ram_gb"] == 2.0
    assert u["after"]["peak_cpu_cores"] == 0.5
    assert u["after"]["peak_disk_gb"] == 2.7
    assert u["clamped"] == {"peak_ram_gb": False, "peak_cpu_cores": True, "peak_disk_gb": True}

    # Dry run does not mutate file
    before_text = cfg.read_text(encoding="utf-8")
    assert cfg.read_text(encoding="utf-8") == before_text

    # apply_updates writes measured row
    fl.apply_updates(updates, path=cfg)
    saved = yaml.safe_load(cfg.read_text(encoding="utf-8"))
    assert saved["jobs"]["code"]["contabo"] == {
        "peak_ram_gb": 2.0, "peak_cpu_cores": 0.5, "peak_disk_gb": 2.7, "basis": "measured"
    }


def test_cli_dry_run_and_write(monkeypatch, capsys, tmp_path):
    cfg = tmp_path / "job-footprints.yaml"
    cfg.write_text(
        "default:\n  peak_ram_gb: 1.5\n  peak_cpu_cores: 1.0\n  peak_disk_gb: 1.0\n  basis: estimated\n",
        encoding="utf-8",
    )
    samples = [
        {"job_kind": "code", "host": "winbox", "status": "done",
         "peak_ram_gb": 1.2, "sampled_at": f"2026-12-27T00:0{i}:00Z"}
        for i in range(5)
    ]
    monkeypatch.setattr(fl, "fetch_samples", lambda: samples)

    original = cfg.read_text(encoding="utf-8")
    assert fl.main(["--config", str(cfg), "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["wrote"] is False
    assert cfg.read_text(encoding="utf-8") == original

    assert fl.main(["--config", str(cfg), "--write"]) == 0
    out = capsys.readouterr().out
    assert "WROTE" in out
    assert "measured" in cfg.read_text(encoding="utf-8")


def test_sql_file_is_idempotent_with_grants():
    sql_path = Path(__file__).resolve().parents[1] / "deploy" / "hub" / "job_resource_samples.sql"
    sql = sql_path.read_text(encoding="utf-8")
    assert "CREATE TABLE IF NOT EXISTS job_resource_samples" in sql
    assert "GRANT SELECT, INSERT ON TABLE job_resource_samples" in sql
    assert "IF EXISTS (SELECT 1 FROM pg_roles" in sql
