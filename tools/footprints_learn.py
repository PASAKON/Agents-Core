"""Learn job resource footprints from job_resource_samples: python -m tools.footprints_learn [--write].

Computes the 95th percentile of the last 20 successful runs per (job_kind, host),
requiring at least 5 runs, clamped between 0.5x and 3.0x of the current table value.
Without --write it only prints recommendations. No timer is installed here.
"""
from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
import sys
from typing import Any

import yaml

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from lib import db, footprints

WINDOW = 20
MIN_RUNS = 5
PERCENTILE = 95.0
MIN_MULT = 0.5
MAX_MULT = 3.0
METRICS = ("peak_ram_gb", "peak_cpu_cores", "peak_disk_gb")
# Workers flip to 'review' right when they finish (while peak RAM is readable),
# before merge_task/close_dev runs on a possibly exited process.
SUCCESS_STATUSES = ("review", "done", "merged", "success", "completed")


def percentile(values: list[float], p: float = PERCENTILE) -> float:
    """Linear-interpolation percentile for a non-empty list of finite numbers."""
    ordered = sorted(float(v) for v in values)
    if not ordered:
        raise ValueError("percentile requires at least one value")
    if len(ordered) == 1:
        return ordered[0]
    rank = (max(0.0, min(100.0, float(p))) / 100.0) * (len(ordered) - 1)
    lo = int(math.floor(rank))
    hi = int(math.ceil(rank))
    if lo == hi:
        return ordered[lo]
    frac = rank - lo
    return ordered[lo] + (ordered[hi] - ordered[lo]) * frac


def clamp(value: float, table_value: float, min_mult: float = MIN_MULT, max_mult: float = MAX_MULT) -> float:
    """Clamp `value` between min_mult*table_value and max_mult*table_value."""
    if table_value <= 0:
        return max(0.0, float(value))
    return min(table_value * max_mult, max(table_value * min_mult, float(value)))


def _finite_nonneg(val: Any) -> float | None:
    if isinstance(val, bool) or val is None:
        return None
    try:
        num = float(val)
    except (TypeError, ValueError):
        return None
    return num if (math.isfinite(num) and num >= 0.0) else None


def _existing_row(data: dict[str, Any], kind: str, host: str) -> dict[str, Any] | None:
    jobs = data.get("jobs")
    if not isinstance(jobs, dict):
        return None
    by_host = jobs.get(kind)
    if not isinstance(by_host, dict):
        return None
    row = by_host.get(host)
    return row if isinstance(row, dict) else None


def _row_seed(raw_row: dict[str, Any] | None, current: dict[str, Any]) -> dict[str, float]:
    """Return the fixed seed for clamping; falls back to current table values on first learn."""
    seed_block = raw_row.get("seed") if isinstance(raw_row, dict) else None
    out: dict[str, float] = {}
    for m in METRICS:
        val = _finite_nonneg(seed_block.get(m)) if isinstance(seed_block, dict) else None
        out[m] = val if val is not None else float(current[m])
    return out


def _dedupe_by_task(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Keep one row per non-empty task_id using the highest peak per metric.

    Rows without a task_id stay unchanged as separate entries.
    """
    by_task: dict[str, dict[str, Any]] = {}
    anonymous: list[dict[str, Any]] = []
    for row in rows:
        raw_tid = row.get("task_id")
        tid = str(raw_tid).strip() if raw_tid is not None else ""
        if not tid:
            anonymous.append(row)
            continue
        ts = str(row.get("sampled_at") or "")
        existing = by_task.get(tid)
        if existing is None:
            merged = dict(row)
            merged["task_id"] = tid
            by_task[tid] = merged
            continue
        if ts > str(existing.get("sampled_at") or ""):
            existing["sampled_at"] = row.get("sampled_at")
        for m in METRICS:
            cur_v = _finite_nonneg(existing.get(m))
            new_v = _finite_nonneg(row.get(m))
            if new_v is not None and (cur_v is None or new_v > cur_v):
                existing[m] = new_v
    return list(by_task.values()) + anonymous


def compute_updates(
    samples: list[dict[str, Any]],
    *,
    table_path: Path | None = None,
    window: int = WINDOW,
    min_runs: int = MIN_RUNS,
    pct: float = PERCENTILE,
) -> list[dict[str, Any]]:
    """Compute bounded p95 updates per (job_kind, host) from sample rows.

    Deduplicates rows by non-empty `task_id` (highest peak per metric) before
    taking the last `window` runs so double-sampled tasks do not halve the
    window; rows without `task_id` remain unchanged. Values are clamped against
    each row's fixed `seed` (written on first learn), never against the drifting
    current value. `learned` lists only metrics that met `min_runs`; the row's
    `basis` becomes 'measured' only when all metrics have been learned.
    """
    data = footprints.load(table_path)
    groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for row in samples:
        status = str(row.get("status") or "").strip().lower()
        if status not in SUCCESS_STATUSES:
            continue
        kind = str(row.get("job_kind") or "").strip().lower()
        host = str(row.get("host") or "").strip().lower()
        if not kind or not host:
            continue
        groups.setdefault((kind, host), []).append(row)

    updates: list[dict[str, Any]] = []
    for (kind, host) in sorted(groups):
        rows = sorted(
            _dedupe_by_task(groups[(kind, host)]),
            key=lambda r: str(r.get("sampled_at") or ""),
            reverse=True,
        )[: max(1, int(window))]

        current = footprints.peak(kind, host, path=table_path)
        raw_row = _existing_row(data, kind, host)
        seed = _row_seed(raw_row, current)
        prev_learned = raw_row.get("learned") if isinstance(raw_row, dict) and isinstance(raw_row.get("learned"), list) else []
        new_row = {m: float(current[m]) for m in METRICS}
        raw_p95: dict[str, float | None] = {}
        clamped_flags: dict[str, bool] = {}
        counts: dict[str, int] = {}
        learned_now: list[str] = []

        for metric in METRICS:
            vals = [v for r in rows if (v := _finite_nonneg(r.get(metric))) is not None]
            counts[metric] = len(vals)
            if len(vals) < min_runs:
                raw_p95[metric] = None
                clamped_flags[metric] = False
                continue
            learned_now.append(metric)
            p_val = percentile(vals, pct)
            c_val = clamp(p_val, seed[metric])
            raw_p95[metric] = round(p_val, 3)
            clamped_flags[metric] = abs(c_val - p_val) > 1e-9
            new_row[metric] = round(c_val, 3)

        if not learned_now:
            continue

        learned = [m for m in METRICS if m in set(prev_learned) | set(learned_now)]
        after_basis = "measured" if len(learned) == len(METRICS) else str(current.get("basis", "estimated"))
        before = {m: float(current[m]) for m in METRICS}
        changed = (
            any(abs(new_row[m] - before[m]) > 1e-6 for m in METRICS)
            or after_basis != current.get("basis")
            or raw_row is None
            or not isinstance(raw_row.get("seed"), dict)
            or raw_row.get("learned") != learned
        )
        updates.append({
            "kind": kind,
            "host": host,
            "runs_considered": len(rows),
            "counts": counts,
            "seed": seed,
            "before": before,
            "before_basis": current.get("basis", "estimated"),
            "after": new_row,
            "after_basis": after_basis,
            "learned": learned,
            "raw_p95": raw_p95,
            "clamped": clamped_flags,
            "changed": changed,
        })
    return updates


def apply_updates(updates: list[dict[str, Any]], *, path: Path | None = None) -> Path:
    """Write learned footprint updates into config/job-footprints.yaml."""
    target = footprints.FOOTPRINTS_CONFIG if path is None else Path(path)
    data = footprints.load(target)
    if "default" not in data or not isinstance(data.get("default"), dict):
        data["default"] = dict(footprints.DEFAULT_PEAK)
    jobs = data.setdefault("jobs", {})
    if not isinstance(jobs, dict):
        jobs = {}
        data["jobs"] = jobs

    for upd in updates:
        kind = upd["kind"]
        host = upd["host"]
        by_host = jobs.setdefault(kind, {})
        if not isinstance(by_host, dict):
            by_host = {}
            jobs[kind] = by_host
        existing = by_host.get(host)
        seed = upd["seed"]
        if isinstance(existing, dict) and isinstance(existing.get("seed"), dict):
            seed = _row_seed(existing, upd["before"])
        by_host[host] = {
            "peak_ram_gb": upd["after"]["peak_ram_gb"],
            "peak_cpu_cores": upd["after"]["peak_cpu_cores"],
            "peak_disk_gb": upd["after"]["peak_disk_gb"],
            "basis": upd["after_basis"],
            "learned": list(upd["learned"]),
            "seed": {m: round(float(seed[m]), 3) for m in METRICS},
        }

    target.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    return target


def fetch_samples(*, conn_fn=None) -> list[dict[str, Any]]:
    getter = conn_fn or db.get_conn
    placeholders = ", ".join("?" for _ in SUCCESS_STATUSES)
    sql = (
        "SELECT task_id, job_kind, host, peak_ram_gb, peak_cpu_cores, peak_disk_gb, status, sampled_at "
        f"FROM job_resource_samples WHERE LOWER(status) IN ({placeholders}) "
        "ORDER BY sampled_at DESC"
    )
    with getter() as conn:
        rows = conn.execute(sql, SUCCESS_STATUSES).fetchall()
    out: list[dict[str, Any]] = []
    for r in rows:
        if isinstance(r, dict):
            out.append(r)
        else:
            out.append({k: r[k] for k in r.keys()})
    return out


def render_text(updates: list[dict[str, Any]], *, wrote: bool, path: Path) -> str:
    if not updates:
        return "footprints_learn: no (kind, host) has >= 5 successful samples yet."
    lines = [f"footprints_learn ({'WROTE ' + str(path) if wrote else 'dry-run, pass --write to save'}):"]
    for u in updates:
        parts = []
        for m in METRICS:
            flag = " [clamped]" if u["clamped"][m] else ""
            raw = u["raw_p95"][m]
            raw_s = "-" if raw is None else f"{raw:.3f}"
            parts.append(f"{m}: {u['before'][m]:.3f} -> {u['after'][m]:.3f} (p95={raw_s}, n={u['counts'][m]}){flag}")
        lines.append(f"  {u['kind']}@{u['host']} (runs={u['runs_considered']}): " + " | ".join(parts))
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write", action="store_true", help="Write updates back to job-footprints.yaml")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--config", type=Path, default=None)
    args = parser.parse_args(argv)

    target = args.config or footprints.FOOTPRINTS_CONFIG
    samples = fetch_samples()
    updates = compute_updates(samples, table_path=target)
    wrote = False
    if args.write and updates:
        apply_updates(updates, path=target)
        wrote = True
    if args.json:
        print(json.dumps({"wrote": wrote, "path": str(target), "updates": updates}, allow_nan=False))
    else:
        print(render_text(updates, wrote=wrote, path=target))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
