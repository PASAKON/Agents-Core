"""Loader and read-only daily check runner for config/org-pipes.yaml."""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_REGISTRY = ROOT / "config" / "org-pipes.yaml"
VALID_LANES = frozenset({"coo", "cmo", "cto", "cfo"})
VALID_STATUSES = frozenset({"working", "in_repair", "missing"})


class RegistryError(ValueError):
    """Invalid org-pipes registry."""


def load_registry(path: Path = DEFAULT_REGISTRY) -> list[dict[str, Any]]:
    """Load and validate config/org-pipes.yaml."""
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict) or not isinstance(raw.get("pipes"), list):
        raise RegistryError(f"{path}: top-level 'pipes' list required")
    pipes: list[dict[str, Any]] = []
    seen: set[str] = set()
    for idx, row in enumerate(raw["pipes"]):
        if not isinstance(row, dict):
            raise RegistryError(f"pipes[{idx}] must be a mapping")
        pid = str(row.get("id") or "").strip()
        if not pid or pid in seen:
            raise RegistryError(f"pipes[{idx}].id missing or duplicate: {pid!r}")
        seen.add(pid)
        lane = str(row.get("owner_lane") or "").strip().lower()
        if lane not in VALID_LANES:
            raise RegistryError(f"{pid}: invalid owner_lane {lane!r} (expected {sorted(VALID_LANES)})")
        status = str(row.get("status") or "").strip().lower()
        if status not in VALID_STATUSES:
            raise RegistryError(f"{pid}: invalid status {status!r} (expected {sorted(VALID_STATUSES)})")
        name = str(row.get("name") or "").strip()
        if not name:
            raise RegistryError(f"{pid}: name is required")
        tool = str(row.get("tool") or "").strip()
        pipes.append({
            "id": pid,
            "name": name,
            "owner_lane": lane,
            "tool": tool,
            "status": status,
            "known_faults": str(row.get("known_faults") or "").strip(),
        })
    return pipes


def check_pipes(
    pipes: list[dict[str, Any]],
    *,
    root: Path = ROOT,
    lane: str | None = None,
) -> dict[str, Any]:
    """Read-only check of each pipe row (never executes paid/write commands)."""
    results: list[dict[str, Any]] = []
    for row in pipes:
        if lane and row["owner_lane"] != lane:
            continue
        tool = row["tool"]
        if row["status"] == "missing":
            ok = False
            detail = "missing"
        elif not tool:
            ok = False
            detail = "no tool path declared"
        else:
            tool_path = root / tool
            if tool_path.is_file():
                ok = True
                detail = "present"
            else:
                ok = False
                detail = f"tool file not found: {tool}"
        results.append({
            "id": row["id"],
            "name": row["name"],
            "owner_lane": row["owner_lane"],
            "status": row["status"],
            "ok": ok,
            "detail": detail,
            "known_faults": row["known_faults"],
        })
    return {
        "checked_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "lane": lane or "all",
        "total": len(results),
        "ok_count": sum(1 for r in results if r["ok"]),
        "pipes": results,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m tools.org_pipes")
    ap.add_argument("verb", choices=("check", "list"))
    ap.add_argument("--registry", type=Path, default=DEFAULT_REGISTRY)
    ap.add_argument("--lane", choices=sorted(VALID_LANES))
    ap.add_argument("--out", type=Path, help="Write JSON report to this path")
    args = ap.parse_args(argv)
    pipes = load_registry(args.registry)
    if args.verb == "list":
        rows = [p for p in pipes if not args.lane or p["owner_lane"] == args.lane]
        print(json.dumps(rows, ensure_ascii=False, indent=2))
        return 0
    report = check_pipes(pipes, lane=args.lane)
    encoded = json.dumps(report, ensure_ascii=False, indent=2)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(encoded + "\n", encoding="utf-8")
    else:
        print(encoded)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
