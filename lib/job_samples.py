"""Best-effort recording of finished worker peak usage into job_resource_samples.

Reads cgroup v2 `memory.peak` on Linux (Contabo) and `PeakWorkingSet64` on Windows
(winbox). A missing reading skips the write; a failed write never affects the job.
"""
from __future__ import annotations

from datetime import datetime, timezone
import math
import os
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


def _read_ppid(pid: int, proc_root: Path) -> int | None:
    """Parse parent PID from Linux /proc/<pid>/stat (safe for spaces/parens in comm)."""
    try:
        text = (proc_root / str(pid) / "stat").read_text(encoding="utf-8")
        end = text.rfind(")")
        if end < 0:
            return None
        rest = text[end + 1:].split()
        # rest[0] is state, rest[1] is ppid
        if len(rest) < 2:
            return None
        ppid = int(rest[1])
        return ppid if ppid >= 0 else None
    except (OSError, ValueError):
        return None


def _is_same_or_descendant(candidate: int, root_pid: int, proc_root: Path,
                           ppid_cache: dict[int, int | None]) -> bool:
    cur = candidate
    seen: set[int] = set()
    while cur > 0 and cur not in seen:
        if cur == root_pid:
            return True
        seen.add(cur)
        if cur not in ppid_cache:
            ppid_cache[cur] = _read_ppid(cur, proc_root)
        nxt = ppid_cache[cur]
        if nxt is None or nxt <= 0:
            return False
        cur = nxt
    return False


def _cgroup_belongs_solely_to_pid(target: Path, pid: int, proc_root: Path) -> bool:
    """True only when every PID in target's cgroup.procs (subtree included) is pid or a descendant."""
    pids: set[int] = set()
    found_procs_file = False
    try:
        for dirpath, _dirnames, filenames in os.walk(target):
            if "cgroup.procs" not in filenames:
                continue
            found_procs_file = True
            raw = (Path(dirpath) / "cgroup.procs").read_text(encoding="utf-8")
            for line in raw.splitlines():
                token = line.strip()
                if not token:
                    continue
                pids.add(int(token))
    except (OSError, ValueError):
        return False
    if not found_procs_file or not pids:
        return False
    ppid_cache: dict[int, int | None] = {}
    return all(_is_same_or_descendant(p, pid, proc_root, ppid_cache) for p in pids)


def read_cgroup_memory_peak_gb(
    pid: int | None = None,
    *,
    proc_root: Path = PROC_ROOT,
    cgroup_root: Path = CGROUP_ROOT,
    cgroup_path: Path | None = None,
) -> float | None:
    """Read cgroup v2 memory.peak in GB only if the cgroup belongs solely to `pid`."""
    try:
        if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
            return None
        proc_dir = Path(proc_root)
        target = Path(cgroup_path) if cgroup_path is not None else None
        if target is None:
            raw_cg = (proc_dir / str(pid) / "cgroup").read_text(encoding="utf-8")
            lines = [ln.strip() for ln in raw_cg.splitlines() if ln.strip()]
            if not lines:
                return None
            rel = lines[-1].split(":", 2)[-1].lstrip("/")
            if not rel:
                return None
            target = Path(cgroup_root) / rel
        if not _cgroup_belongs_solely_to_pid(target, pid, proc_dir):
            return None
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

        job_kind = router.task_kind(task) or "default"
        self_name = str(config.self_host() or "").strip().lower()
        sample_host = str(host or task.get("host") or self_name).strip().lower()
        if not sample_host:
            return False

        ram = _finite_nonneg(peak_ram_gb)
        if ram is None and sample_host == self_name:
            ram = measure_peak_ram_gb(pid_int)
        cpu = _finite_nonneg(peak_cpu_cores)
        disk = _finite_nonneg(peak_disk_gb)
        if ram is None and cpu is None and disk is None:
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


def record_for_task_id(
    task_id: str,
    *,
    status: str | None = None,
    fallback_pid: int | None = None,
    **kwargs,
) -> bool:
    """Fetch a task row by id and call record_sample(); never raises."""
    try:
        if not task_id:
            return False
        task = db.get_task(task_id)
        if not isinstance(task, dict):
            return False
        row = dict(task)
        if not row.get("pid") and fallback_pid is not None:
            row["pid"] = fallback_pid
        return record_sample(row, status=status, **kwargs)
    except Exception:  # noqa: BLE001 -- contract: never affect the job
        return False
