"""Read-only, model-free resource summary: python -m tools.host_fill [--json]."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import math
from pathlib import Path
import sys

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from lib import capacity, config, mesh
from tools import node_dispatch

HOSTS = ("contabo", "winbox", "mac")


def sensors(facts: dict) -> dict[str, float]:
    """Used % per known sensor (ram, cpu, disk); a missing or bad reading is left out."""
    values = {}
    for name, free_key, total_key in (
        ("ram", "ram_free_gb", "ram_total_gb"),
        ("disk", "free_gb", "disk_total_gb"),
    ):
        try:
            free, total = float(facts[free_key]), float(facts[total_key])
            if math.isfinite(total) and math.isfinite(free) and total > 0 and 0 <= free <= total:
                values[name] = 100 * (1 - free / total)
        except (KeyError, TypeError, ValueError):
            pass
    try:
        cpu = facts.get("cpu_pct")
        if cpu is None:
            cpu = float(facts["load_per_core"]) * 100
        cpu = float(cpu)
        if math.isfinite(cpu) and cpu >= 0:
            values["cpu"] = cpu
    except (KeyError, TypeError, ValueError):
        pass
    return values


def fill(facts: dict, *, rounded: bool = True) -> tuple[float | None, str | None, list[str]]:
    """Return the maximum known sensor, explicitly naming missing readings."""
    values = sensors(facts)
    missing = [key for key in ("ram", "cpu", "disk") if key not in values]
    if not values:
        return None, None, missing
    highest = max(values, key=values.get)
    return (round(values[highest], 1) if rounded else values[highest]), highest, missing


def _is_timeout(exc: BaseException) -> bool:
    """lib.mesh words an ssh timeout as "no reply in <n>s", never as "timeout"."""
    msg = str(exc).lower()
    return isinstance(exc, TimeoutError) or any(w in msg for w in ("no reply in", "timed out", "timeout"))


def probe(host: str, timeout: int = 10, retry_timeout: int = 30) -> dict:
    row = {"name": host, "online": False, "fill_pct": None, "highest": None,
           "running": None, "max_workers": config.host(host)["max_workers"],
           "ram_free_gb": None, "ram_total_gb": None,
           "disk_free_gb": None, "disk_total_gb": None,
           "cores": None, "load_per_core": None,
           "probe_status": "no answer", "reason": "no answer",
           "missing": ["ram", "cpu", "disk"]}
    try:
        if host == config.self_host():
            facts = dict(node_dispatch._fill_facts())
            if facts.get("cpus") is None or facts.get("load_per_core") is None:
                try:
                    cpus, load_per_core = node_dispatch._cpu_facts()
                    if facts.get("cpus") is None:
                        facts["cpus"] = cpus
                    if facts.get("load_per_core") is None:
                        facts["load_per_core"] = load_per_core
                except Exception:
                    pass
            facts["runners"] = node_dispatch._installed_runners()
            if config.host(host).get("os") == "windows":
                from tools.spawn_ph import ceo_hold_refusal
                facts["ceo_hold"] = bool(ceo_hold_refusal())
            try:
                facts["running"] = node_dispatch._running_workers(host)
            except Exception:
                facts["running"] = None
            row["probe_status"] = "ok"
            row["reason"] = "ok"
        else:
            # First attempt at `timeout` (10s); one retry at `retry_timeout` (30s:
            # winbox answers in 11-14s, longer when two callers probe it together).
            reply = None
            was_slow = False
            last_exc: Exception | None = None
            for attempt, t_limit in enumerate((timeout, retry_timeout)):
                try:
                    reply = mesh.dispatch(host, "probe", timeout=t_limit)
                    if attempt == 1:
                        was_slow = True
                    break
                except (mesh.MeshUnreachable, OSError, TimeoutError) as exc:
                    last_exc = exc
                    if _is_timeout(exc):
                        was_slow = True
                        if attempt == 0:
                            continue
                    break
            if reply is None:
                status_label = "slow" if was_slow else "no answer"
                row["probe_status"] = status_label
                row["reason"] = status_label if last_exc is None else f"{status_label}: {str(last_exc)[:80]}"
                return row
            if not reply.get("ok") or not isinstance(reply.get("result"), dict):
                row["probe_status"] = "no answer"
                row["reason"] = "no answer"
                return row
            facts = reply["result"]
            row["probe_status"] = "slow" if was_slow else "ok"
            row["reason"] = "slow (answered on retry)" if was_slow else "ok"
        pct, highest, missing = fill(facts)
        cores = facts.get("cores") if facts.get("cores") is not None else facts.get("cpus")
        disk_free_gb = (facts.get("disk_free_gb") if facts.get("disk_free_gb") is not None
                        else facts.get("free_gb"))
        row.update(facts=facts, online=True, fill_pct=pct, highest=highest, missing=missing,
                   running=facts.get("running"), ram_free_gb=facts.get("ram_free_gb"),
                   ram_total_gb=facts.get("ram_total_gb"),
                   disk_free_gb=disk_free_gb, disk_total_gb=facts.get("disk_total_gb"),
                   cores=cores, load_per_core=facts.get("load_per_core"))
    except (mesh.MeshUnreachable, OSError, ValueError) as exc:
        status_label = "slow" if _is_timeout(exc) else "no answer"
        row["probe_status"] = status_label
        row["reason"] = status_label
    return row


def collect() -> list[dict]:
    with ThreadPoolExecutor(max_workers=3) as pool:
        rows = list(pool.map(probe, HOSTS))
    remote_counts: dict[str, dict] = {}
    for row in rows:
        facts = row.get("facts") if isinstance(row.get("facts"), dict) else {}
        if isinstance(facts.get("local_capacity"), dict):
            remote_counts[row["name"]] = facts["local_capacity"]
    try:
        caps = capacity.count_running(HOSTS, remote_counts=remote_counts or None)
    except Exception as exc:  # noqa: BLE001 -- keep probe output working with explicit unknown
        caps = {
            h: {
                "host": h, "task_workers": None, "ph_rooms": None, "ph_idle": None,
                "shadow_tabs": None, "shadow_idle": None, "clevel_rooms": None, "pm_rooms": None,
                "asleep_rooms": 0, "unknown_rooms": 0, "timer_jobs": None, "timer_other": None,
                "slots_min": 0, "slots_used": None, "complete": False, "unknown": True,
                "errors": [f"capacity_error:{type(exc).__name__}"],
            }
            for h in HOSTS
        }
    for row in rows:
        row["capacity"] = caps.get(row["name"])
    return rows


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    rows = collect()
    if args.json:
        print(json.dumps(rows, allow_nan=False))
    else:
        for row in rows:
            pct = row["fill_pct"]
            usage = "unknown" if pct is None else f'{pct:.1f}% ({row["highest"]})'
            missing = f' · missing: {", ".join(row["missing"])}' if row["missing"] else ""
            ram = row["ram_free_gb"]
            ram = "unknown" if ram is None else f"{ram:.2f}"
            cap_txt = f' · {capacity.format_compact(row.get("capacity"))}' if "capacity" in row else ""
            print(f'{row["name"]} · {"online" if row["online"] else "offline"} · '
                  f'{usage} · {row["running"] if row["running"] is not None else "?"}/'
                  f'{row["max_workers"]} · ram_free_gb={ram}{cap_txt}{missing}')
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
