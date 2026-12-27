"""Tests that real worker completion callers invoke job_samples recording."""
from __future__ import annotations

from contextlib import contextmanager
import os
from pathlib import Path
import subprocess
from types import SimpleNamespace

from lib import job_samples
from runners import agy_local, branch_poller, cos_worker, worker_mcp_server
from tools import footprints_learn as fl


def _init_git_repo(path: Path) -> None:
    subprocess.run(["git", "init", str(path)], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(path), "config", "user.name", "t"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(path), "config", "user.email", "t@localhost"], check=True, capture_output=True)
    (path / ".gitkeep").touch()
    subprocess.run(["git", "-C", str(path), "add", ".gitkeep"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(path), "commit", "-m", "init"], check=True, capture_output=True)


def test_record_sample_skips_local_probe_for_remote_host(monkeypatch):
    probed = []
    monkeypatch.setattr(job_samples.config, "self_host", lambda: "contabo")
    monkeypatch.setattr(job_samples, "measure_peak_ram_gb", lambda pid: probed.append(pid) or 1.25)

    # Remote winbox task evaluated on Contabo must NOT read a local Contabo PID.
    remote_task = {"id": "task-rem1", "host": "winbox", "pid": 1234, "project": "demo", "status": "review"}
    assert job_samples.record_sample(remote_task) is False
    assert probed == []

    # Local task on Contabo DOES probe and write.
    written = []

    @contextmanager
    def fake_conn():
        yield SimpleNamespace(execute=lambda sql, params: written.append(params))

    local_task = {"id": "task-loc1", "host": "contabo", "pid": 1234, "project": "demo", "status": "review"}
    assert job_samples.record_sample(local_task, conn_fn=fake_conn) is True
    assert probed == [1234]
    assert len(written) == 1
    assert written[0][2] == "contabo"
    assert written[0][4] == 1.25


def test_record_for_task_id_uses_fallback_pid_only_when_missing(monkeypatch):
    seen = []
    monkeypatch.setattr(job_samples, "record_sample", lambda task, **kw: seen.append((task, kw)) or True)

    monkeypatch.setattr(job_samples.db, "get_task", lambda tid: {"id": tid, "pid": None, "status": "in_progress"})
    assert job_samples.record_for_task_id("task-a", status="review", fallback_pid=999) is True
    assert seen[-1][0]["pid"] == 999
    assert seen[-1][1]["status"] == "review"

    monkeypatch.setattr(job_samples.db, "get_task", lambda tid: {"id": tid, "pid": 555, "status": "in_progress"})
    assert job_samples.record_for_task_id("task-b", status="review", fallback_pid=999) is True
    assert seen[-1][0]["pid"] == 555


def test_worker_mcp_submit_report_records_sample_and_never_breaks(monkeypatch):
    calls = []
    monkeypatch.setattr(worker_mcp_server, "TASK_ID", "task-mcp1")
    monkeypatch.setattr(worker_mcp_server, "ROLE", "developer")
    monkeypatch.setattr(worker_mcp_server.db, "update_status", lambda *a, **kw: True)
    monkeypatch.setattr(
        job_samples,
        "record_for_task_id",
        lambda tid, **kw: calls.append((tid, kw)) or True,
    )

    out = worker_mcp_server.submit_report("done work")
    assert out.startswith("OK")
    assert calls == [("task-mcp1", {"status": "review", "fallback_pid": os.getppid()})]

    def boom(*a, **kw):
        raise RuntimeError("db down")

    monkeypatch.setattr(job_samples, "record_for_task_id", boom)
    assert worker_mcp_server.submit_report("done again").startswith("OK")


def test_agy_local_records_sample_on_review_and_failed(tmp_path, monkeypatch):
    wt = tmp_path / "wt"
    wt.mkdir()
    _init_git_repo(wt)

    samples = []
    monkeypatch.setattr(job_samples, "record_sample", lambda task, **kw: samples.append((task, kw)) or True)
    monkeypatch.setattr(agy_local.db, "update_status", lambda *a, **kw: True)
    monkeypatch.setattr(agy_local, "update_status", lambda *a, **kw: True)

    # Case 1: no changes -> failed
    noop = tmp_path / "noop.sh"
    noop.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    noop.chmod(0o755)
    monkeypatch.setenv("AGY_BIN", str(noop))
    assert agy_local.run_agy_task({"id": "task-agy1", "title": "noop"}, str(wt), "do", "developer") == 6
    assert samples[-1][1]["status"] == "failed"
    assert samples[-1][0]["pid"] == os.getpid()

    # Case 2: creates file + REPORT.md -> review
    ok = tmp_path / "ok.sh"
    ok.write_text(
        "#!/bin/sh\necho hi > f.py\necho '# REPORT' > REPORT.md\nexit 0\n",
        encoding="utf-8",
    )
    ok.chmod(0o755)
    monkeypatch.setenv("AGY_BIN", str(ok))
    assert agy_local.run_agy_task({"id": "task-agy2", "title": "ok"}, str(wt), "do", "developer") == 0
    assert samples[-1][1]["status"] == "review"
    assert samples[-1][0]["pid"] == os.getpid()


def test_cos_worker_records_sample_on_review_and_failed(tmp_path, monkeypatch):
    task = {
        "id": "task-cos1",
        "owner_role": cos_worker.cos_policy.COS_ROLE,
        "role": cos_worker.ROLE,
        "status": "in_progress",
        "title": "Research X",
        "description": "Find facts",
    }
    samples = []

    @contextmanager
    def fake_conn():
        yield SimpleNamespace()

    monkeypatch.setattr(cos_worker, "WORK_BASE", tmp_path / "work")
    monkeypatch.setattr(cos_worker.db, "get_task", lambda tid: task)
    monkeypatch.setattr(cos_worker.db, "update_status", lambda *a, **kw: True)
    monkeypatch.setattr(cos_worker.db, "get_conn", fake_conn)
    monkeypatch.setattr(cos_worker.db, "log_event", lambda *a, **kw: None)
    monkeypatch.setattr(cos_worker.cos_policy, "check_role", lambda *a, **kw: None)
    monkeypatch.setattr(cos_worker, "candidates", lambda desc, host: [SimpleNamespace(runner="agy", model="m")])
    monkeypatch.setattr(cos_worker, "secret_hits", lambda text: [])
    monkeypatch.setattr(job_samples, "record_sample", lambda t, **kw: samples.append((t, kw)) or True)

    # Success -> review
    monkeypatch.setattr(cos_worker, "run_once", lambda c, work: (0, "ok", ""))
    monkeypatch.setattr(cos_worker, "read_report", lambda work, out: "detailed report")
    monkeypatch.setattr(cos_worker, "is_report", lambda report: True)
    assert cos_worker.main(["task-cos1"]) == 0
    assert samples[-1][1]["status"] == "review"

    # Failure -> failed
    monkeypatch.setattr(cos_worker, "run_once", lambda c, work: (1, "", "err"))
    monkeypatch.setattr(cos_worker, "is_report", lambda report: False)
    assert cos_worker.main(["task-cos1"]) == 1
    assert samples[-1][1]["status"] == "failed"


def test_branch_poller_records_sample_for_local_review_only(monkeypatch):
    calls = []
    monkeypatch.setattr(branch_poller, "in_poller_set", lambda task: True)
    monkeypatch.setattr(branch_poller, "get_project", lambda key: {"key": key})
    monkeypatch.setattr(branch_poller, "_repo_path_here", lambda proj: "/fake")
    monkeypatch.setattr(branch_poller, "_publish_via_mesh", lambda task: False)
    monkeypatch.setattr(branch_poller, "remote_branch_exists", lambda repo, br: True)
    monkeypatch.setattr(branch_poller, "fetch_branch", lambda repo, br: None)
    monkeypatch.setattr(
        branch_poller,
        "read_task_file",
        lambda repo, br, tid, name, **kw: f"# REPORT - task {tid}\nok" if name == "REPORT.md" else None,
    )
    monkeypatch.setattr(branch_poller, "_header_task_id", lambda text, kind: "task-bp1")
    monkeypatch.setattr(branch_poller.db, "update_status", lambda *a, **kw: True)
    monkeypatch.setattr(branch_poller, "_maybe_close_finished_local_launcher", lambda *a, **kw: None)
    monkeypatch.setattr(branch_poller, "_maybe_close_finished_remote_worker", lambda *a, **kw: None)
    monkeypatch.setattr(job_samples, "record_for_task_id", lambda tid, **kw: calls.append((tid, kw)) or True)

    task = {"id": "task-bp1", "project": "demo", "branch": "agent/dev-task-bp1", "runner": "claude"}

    monkeypatch.setattr(branch_poller, "is_local_row", lambda t: True)
    branch_poller.check_task(task)
    assert calls == [("task-bp1", {"status": "review"})]

    calls.clear()
    monkeypatch.setattr(branch_poller, "is_local_row", lambda t: False)
    branch_poller.check_task(task)
    assert calls == []


def test_footprints_learn_counts_review_status(tmp_path):
    cfg = tmp_path / "job-footprints.yaml"
    cfg.write_text(
        "default:\n  peak_ram_gb: 1.5\n  peak_cpu_cores: 1.0\n  peak_disk_gb: 1.0\n  basis: estimated\n",
        encoding="utf-8",
    )
    samples = [
        {"job_kind": "code", "host": "contabo", "status": "review",
         "peak_ram_gb": 1.1, "sampled_at": f"2026-12-27T00:0{i}:00Z"}
        for i in range(5)
    ]
    updates = fl.compute_updates(samples, table_path=cfg)
    assert len(updates) == 1
    assert updates[0]["after"]["peak_ram_gb"] == 1.1
    assert updates[0]["learned"] == ["peak_ram_gb"]
