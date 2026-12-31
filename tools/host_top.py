"""Read-only cgroup v2 top org scopes/projects by RAM and CPU: python -m tools.host_top [--json].

Reads memory.current and cpu.stat only (two samples 2 seconds apart by default).
Never reads any process environment.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import sys
import time
from typing import Callable

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

CGROUP_ROOT = Path("/sys/fs/cgroup")
DEFAULT_INTERVAL_S = 2.0
DEFAULT_TOP = 3

_UNIT_PREFIXES = ("org-", "mooniex-", "sompong")
_UNIT_SUFFIXES = (".scope", ".service")

_TMUX_SCOPE_RE = re.compile(r"^org-tmux(?:-\d+)?\.scope$")

SCOPE_PROJECTS: dict[str, str] = {
    "org-tmux.scope": "sessions",
    "org-lunar-gateway.service": "mooniex-lunar",
    "org-coo-dispatch.service": "org-coo",
    "org-join.service": "org-join",
    "mooniex-paseo.service": "paseo",
}

# One scope per C-level room: org-cmo-….scope, org-paseo-coo-….scope ("coo" is the old id of the COS).
_ROOM_RE = re.compile(r"^org-(?:paseo-)?(cto|cmo|cos|coo|cfo|cgo|cawo)-.+\.scope$")

_PREFIX_PROJECTS: tuple[tuple[str, str], ...] = (
    ("org-console", "mooniex-console"),
    ("mooniex-console", "mooniex-console"),
    ("org-sompong", "sompong"),
    ("sompong", "sompong"),
    ("org-secretary", "org-secretary"),
    ("org-driveup", "org-media"),
    ("org-photoup", "org-media"),
)


def is_org_unit(name: str) -> bool:
    return name.startswith(_UNIT_PREFIXES) and name.endswith(_UNIT_SUFFIXES)


def scope_to_project(scope: str, project_map: dict[str, str] | None = None) -> str:
    """Map a systemd scope/service name to a project name; unknown ones stay as their scope name."""
    if project_map and scope in project_map:
        return project_map[scope]
    if scope in SCOPE_PROJECTS:
        return SCOPE_PROJECTS[scope]
    if _TMUX_SCOPE_RE.match(scope):
        return "sessions"
    room = _ROOM_RE.match(scope)
    if room:
        return "room-" + {"coo": "cos"}.get(room.group(1), room.group(1))
    for prefix, project in _PREFIX_PROJECTS:
        if scope.startswith(prefix):
            return project
    return scope


def is_cgroup_v2(root: Path) -> bool:
    """True when `root` looks like a cgroup v2 hierarchy."""
    if not root.is_dir():
        return False
    return (root / "cgroup.controllers").is_file()


def discover_units(root: Path) -> list[Path]:
    """Find org scopes and services under `root`, without descending into matched units."""
    units: list[Path] = []
    if not root.is_dir():
        return units
    for dirpath, dirnames, _ in os.walk(root):
        dirnames.sort()
        matched: list[str] = []
        keep: list[str] = []
        for d in dirnames:
            if is_org_unit(d):
                matched.append(d)
            else:
                keep.append(d)
        for d in matched:
            units.append(Path(dirpath) / d)
        dirnames[:] = keep
    return sorted(units, key=lambda p: (p.name, str(p)))


def read_memory_current(unit_dir: Path) -> int | None:
    try:
        raw = (unit_dir / "memory.current").read_text(encoding="utf-8").strip()
        val = int(raw)
        return val if val >= 0 else None
    except (OSError, ValueError):
        return None


def read_cpu_usage_usec(unit_dir: Path) -> int | None:
    try:
        for line in (unit_dir / "cpu.stat").read_text(encoding="utf-8").splitlines():
            parts = line.split()
            if len(parts) == 2 and parts[0] == "usage_usec":
                val = int(parts[1])
                return val if val >= 0 else None
    except (OSError, ValueError):
        return None
    return None


def _sample(units: list[Path]) -> dict[Path, tuple[int | None, int | None]]:
    return {u: (read_memory_current(u), read_cpu_usage_usec(u)) for u in units}


def collect(
    *,
    cgroup_root: Path = CGROUP_ROOT,
    interval_s: float = DEFAULT_INTERVAL_S,
    top: int = DEFAULT_TOP,
    project_map: dict[str, str] | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
    clock_fn: Callable[[], float] = time.monotonic,
) -> dict:
    """Sample org cgroup v2 scopes/services twice and rank top projects by RAM and CPU."""
    root = Path(cgroup_root)
    if not is_cgroup_v2(root):
        return {
            "available": False,
            "reason": "cgroup v2 not available",
            "sample_interval_s": interval_s,
            "top_ram": [],
            "top_cpu": [],
            "projects": [],
        }

    units = discover_units(root)
    t0 = clock_fn()
    s1 = _sample(units)
    if units and interval_s > 0:
        sleep_fn(interval_s)
    t1 = clock_fn()
    s2 = _sample(units)
    dt = t1 - t0
    if dt <= 0:
        dt = interval_s if interval_s > 0 else 0.0

    by_project: dict[str, dict] = {}
    for unit in units:
        mem1, cpu1 = s1.get(unit, (None, None))
        mem2, cpu2 = s2.get(unit, (None, None))
        mem_bytes = mem2 if mem2 is not None else mem1
        if mem_bytes is None and cpu1 is None and cpu2 is None:
            continue
        cpu_cores: float | None = None
        if cpu1 is not None and cpu2 is not None and dt > 0:
            cpu_cores = max(0.0, (cpu2 - cpu1) / (dt * 1_000_000.0))

        project = scope_to_project(unit.name, project_map)
        bucket = by_project.setdefault(project, {
            "project": project,
            "ram_bytes": 0,
            "ram_gb": 0.0,
            "cpu_cores": 0.0,
            "cpu_measured": False,
            "scopes": [],
        })
        if mem_bytes is not None:
            bucket["ram_bytes"] += mem_bytes
        if cpu_cores is not None:
            bucket["cpu_cores"] += cpu_cores
            bucket["cpu_measured"] = True
        bucket["scopes"].append(unit.name)

    projects = []
    for bucket in by_project.values():
        projects.append({
            "project": bucket["project"],
            "ram_bytes": bucket["ram_bytes"],
            "ram_gb": round(bucket["ram_bytes"] / (1024 ** 3), 3),
            "cpu_cores": round(bucket["cpu_cores"], 3) if bucket["cpu_measured"] else None,
            "scopes": sorted(bucket["scopes"]),
        })

    n = max(0, int(top))
    top_ram = sorted(projects, key=lambda r: (-r["ram_bytes"], r["project"]))[:n]
    top_cpu = sorted(
        projects,
        key=lambda r: (-(r["cpu_cores"] if r["cpu_cores"] is not None else -1.0), r["project"]),
    )[:n]

    return {
        "available": True,
        "sample_interval_s": round(dt, 3),
        "top_ram": top_ram,
        "top_cpu": top_cpu,
        "projects": sorted(projects, key=lambda r: (-r["ram_bytes"], r["project"])),
    }


def _fmt_cpu(val: float | None) -> str:
    return "unknown" if val is None else f"{val:.3f} cores"


def render_text(report: dict) -> str:
    if not report.get("available"):
        return f"host_top: unavailable ({report.get('reason') or 'unknown'})"
    lines = [f"Top RAM (interval {report['sample_interval_s']:.2f}s):"]
    if report["top_ram"]:
        for i, row in enumerate(report["top_ram"], 1):
            lines.append(f"  {i}. {row['project']} · {row['ram_gb']:.3f} GB · {_fmt_cpu(row['cpu_cores'])}")
    else:
        lines.append("  (none)")
    lines.append("Top CPU:")
    if report["top_cpu"]:
        for i, row in enumerate(report["top_cpu"], 1):
            lines.append(f"  {i}. {row['project']} · {_fmt_cpu(row['cpu_cores'])} · {row['ram_gb']:.3f} GB")
    else:
        lines.append("  (none)")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--top", type=int, default=DEFAULT_TOP)
    parser.add_argument("--interval", type=float, default=DEFAULT_INTERVAL_S)
    args = parser.parse_args(argv)
    report = collect(cgroup_root=CGROUP_ROOT, interval_s=args.interval, top=args.top)
    if args.json:
        print(json.dumps(report, allow_nan=False))
    else:
        print(render_text(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
