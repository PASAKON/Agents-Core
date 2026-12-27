"""Read-only side-by-side host fit report: python -m tools.host_fit --kind code [--json]."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import sys

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from lib import config, router
from tools import host_fill


def compare(
    *,
    kind: str = "code",
    project: str = "mooniex-agents",
    role: str = "developer",
    hosts_rows: list[dict] | None = None,
    now: datetime | None = None,
) -> dict:
    """Compare percent-fit and peak-fit on the same host snapshot (read-only)."""
    now = now or datetime.now(timezone.utc)
    policy = router.settings()
    registry = config.hosts()
    rows = host_fill.collect() if hosts_rows is None else list(hosts_rows)
    shaped = [router._hub_shape(r, registry, now) for r in rows]
    task = {"id": None, "project": project, "role": role, "kind": kind}
    running_jobs_map = router._running_jobs_by_host()

    pick_percent = router.pick_host(task, hosts_rows=shaped, now=now, reserve_exception=False, fit="percent")
    pick_peak = router.pick_host(task, hosts_rows=shaped, now=now, reserve_exception=False, fit="peak")

    host_reports = []
    for row in shaped:
        name = row["host"]
        facts = router._fill_facts(row)
        pct, highest, missing = host_fill.fill(facts, rounded=True)
        rjobs = running_jobs_map.get(name) if running_jobs_map is not None else None
        ev = router.evaluate_peak(name, row, task, policy, pin=None, now=now, running_jobs=rjobs)
        host_reports.append({
            "host": name,
            "percent": {
                "fill_pct": pct,
                "highest": highest,
                "missing": missing,
                "rejected": pick_percent.rejected.get(name),
            },
            "peak": ev,
        })

    return {
        "kind": kind,
        "project": project,
        "role": role,
        "active_mode": router.fit_mode(policy),
        "choice": {
            "percent": pick_percent.host,
            "peak": pick_peak.host,
        },
        "lines": {
            "percent": pick_percent.line,
            "peak": pick_peak.line,
        },
        "hosts": host_reports,
    }


def _fmt(val, fmt: str = ".2f") -> str:
    return "?" if val is None else format(val, fmt)


def render_text(report: dict) -> str:
    lines = [
        f"host_fit kind={report['kind']} project={report['project']} role={report['role']} "
        f"(active={report['active_mode']})",
        f"  percent -> {report['choice']['percent'] or 'NONE'} | {report['lines']['percent']}",
        f"  peak    -> {report['choice']['peak'] or 'NONE'} | {report['lines']['peak']}",
        "",
    ]
    for h in report["hosts"]:
        p = h["percent"]
        pk = h["peak"]
        pct_str = "unknown" if p["fill_pct"] is None else f"{p['fill_pct']:.1f}% ({p['highest']})"
        status = "OK" if pk["fits"] else f"NO ({pk['reason']})"
        if pk["warn"]:
            status += " [WARN]"
        if pk["cpu_exception"]:
            status += " [CPU-EXC]"
        if pk["ph_disk_exception"]:
            status += " [PH-DISK-EXC]"
        lines.append(
            f"{h['host']}: percent={pct_str}"
            f" | peak={status}"
            f" | ram_after={_fmt(pk['ram_after_gb'])}GB (free={_fmt(pk['ram_free_gb'])},"
            f" hdr={_fmt(pk['ram_headroom_gb'])}, new={_fmt(pk['new_peak_ram_gb'])})"
            f" | disk_after={_fmt(pk['disk_after_gb'])}GB (floor={_fmt(pk['disk_floor_gb'])},"
            f" new={_fmt(pk['new_peak_disk_gb'])})"
            f" | lpc={_fmt(pk['load_per_core'])}"
        )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--kind", default="code")
    parser.add_argument("--project", default="mooniex-agents")
    parser.add_argument("--role", default="developer")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    report = compare(kind=args.kind, project=args.project, role=args.role)
    if args.json:
        print(json.dumps(report, allow_nan=False))
    else:
        print(render_text(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
