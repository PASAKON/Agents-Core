"""Best-effort recording of finished worker peak usage into job_resource_samples.

Reads cgroup v2 `memory.peak` on Linux (Contabo) and `PeakWorkingSet64` on Windows
(winbox). A missing reading skips the write; a failed write never affects the job.
"""
from __future__ import annotations

from datetime import datetime, timezone
import math
from pathlib import Path
import subprocess
import sys
from typing import Callable

from lib import config, db, router

PROC_ROOT = Path("/proc")
CGROUP_ROOT = Path("/sys/fs/cgroup")


def _finite_nonneg(value) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    return num if (math.isfinite(num) and num >= 0.0) else None


def read_cgroup_memory_peak_gb(
    pid: int | None = None,
    *,
    proc_root: Path = PROC_ROOT,
    cgroup_root: Path = CGROUP_ROOT,
    cgroup_path: Path | None = None,
) -> float | None:
    """Read cgroup v2 memory.peak in GB; return None on any error."""
    try:
        target = Path(cgroup_path) if cgroup_path is not None else None
        if target is None:
            if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
                return None
            raw_cg = (Path(proc_root) / str(pid) / "cgroup").read_text(encoding="utf-8")
            lines = [ln.strip() for ln in raw_cg.splitlines() if ln.strip()]
            if not lines:
                return None
            rel = lines[-1].split(":", 2)[-1].lstrip("/")
            if not rel:
                return None
            target = Path(cgroup_root) / rel
        peak_bytes = int((target / "memory.peak").read_text(encoding="utf-8").strip())
        if peak_bytes < 0:
            return None
        return round(peak_bytes / (1024 ** 3), 4)
    except Exception:  # noqa: BLE001 -- best-effort probe
        return None


def read_windows_peak_ws_gb(
    pid: int | None,
    *,
    run_fn: Callable = subprocess.run,
    is_windows: bool | None = None,
) -> float | None:
    """Read Windows process PeakWorkingSet64 in GB via PowerShell; return None on any error."""
    win = sys.platform.startswith("win") if is_windows is None else bool(is_windows)
    if not win or not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return None
    try:
        cmd = [
            "powershell.exe",
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            f"(Get-Process -Id {pid} -ErrorAction Stop).PeakWorkingSet64",
        ]
        res = run_fn(cmd, capture_output=True, text=True, timeout=5, check=True)
        peak_bytes = int(str(res.stdout).strip())
        if peak_bytes < 0:
            return None
        return round(peak_bytes / (1024 ** 3), 4)
    except Exception:  # noqa: BLE001 -- best-effort probe
        return None


def _duration_seconds(task: dict, now: datetime) -> float | None:
    for key in ("spawned_at", "started_at", "created_at"):
        raw = task.get(key)
        if not raw:
            continue
        try:
            start = datetime.fromisoformat(str(raw).strip())
        except ValueError:
            continue
        if start.tzinfo is None:
            start = start.replace(tzinfo=timezone.utc)
        dt = (now - start).total_seconds()
        if math.isfinite(dt) and dt >= 0:
            return round(dt, 2)
    return None


def measure_peak_ram_gb(pid: int | None) -> float | None:
    if sys.platform.startswith("win"):
        return read_windows_peak_ws_gb(pid)
    if sys.platform.startswith("linux"):
        return read_cgroup_memory_peak_gb(pid)
    return None


def record_sample(
    task: dict,
    *,
    host: str | None = None,
    status: str | None = None,
    peak_ram_gb: float | None = None,
    peak_cpu_cores: float | None = None,
    peak_disk_gb: float | None = None,
    duration_s: float | None = None,
    now: datetime | None = None,
    conn_fn=None,
) -> bool:
    """Write one row to job_resource_samples when at least one peak is known.

    Never raises: a missing reading or failed DB write must never affect the job.
    """
    try:
        if not isinstance(task, dict):
            return False
        now = now or datetime.now(timezone.utc)
        pid = task.get("pid")
        pid_int = int(pid) if isinstance(pid, int) and not isinstance(pid, bool) and pid > 0 else None

        ram = _finite_nonneg(peak_ram_gb)
        if ram is None:
            ram = measure_peak_ram_gb(pid_int)
        cpu = _finite_nonneg(peak_cpu_cores)
        disk = _finite_nonneg(peak_disk_gb)
        if ram is None and cpu is None and disk is None:
            return False

        job_kind = router.task_kind(task) or "default"
        sample_host = str(host or task.get("host") or config.self_host() or "").strip().lower()
        if not sample_host:
            return False
        project = str(task.get("project") or "")
        sample_status = str(status or task.get("status") or "unknown").strip().lower() or "unknown"
        dur = _finite_nonneg(duration_s)
        if dur is None:
            dur = _duration_seconds(task, now)
        task_id = str(task.get("id") or "") or None
        sampled_at = now.isoformat(timespec="seconds")

        getter = conn_fn or db.get_conn
        with getter() as conn:
            conn.execute(
                "INSERT INTO job_resource_samples "
                "(task_id, job_kind, host, project, peak_ram_gb, peak_cpu_cores, "
                "peak_disk_gb, duration_s, status, sampled_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (task_id, job_kind, sample_host, project, ram, cpu, disk, dur, sample_status, sampled_at),
            )
        return True
    except Exception:  # noqa: BLE001 -- contract: never affect the job
        return False
