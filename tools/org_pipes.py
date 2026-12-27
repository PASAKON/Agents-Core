"""Loader and read-only daily check runner for config/org-pipes.yaml."""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from lib.roles import c_level_roles  # noqa: E402

DEFAULT_REGISTRY = ROOT / "config" / "org-pipes.yaml"
VALID_LANES = frozenset(c_level_roles())
VALID_STATUSES = frozenset({"working", "building", "in_repair", "missing"})
VALID_STATES = frozenset({"probe_ok", "probe_failed", "present_not_probed", "not_checked", "missing"})
PROBE_TIMEOUT_S = 30
_REDACT_RE = re.compile(r"(?:sk-|ghp_|gho_|xox[baprs]-|AKIA|Bearer\s+)[A-Za-z0-9._-]+", re.IGNORECASE)


class RegistryError(ValueError):
    """Invalid org-pipes registry."""


def _one_short_line(text: str, limit: int = 120) -> str:
    cleaned = _REDACT_RE.sub("[REDACTED]", text or "")
    line = " ".join(cleaned.splitlines()).strip()
    return line if len(line) <= limit else line[: limit - 3] + "..."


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
        probe = row.get("probe")
        if probe is not None:
            if not isinstance(probe, list) or not probe or not all(isinstance(x, str) and x for x in probe):
                raise RegistryError(f"{pid}: probe must be a non-empty list of strings (no shell string)")
        pipes.append({
            "id": pid,
            "name": name,
            "owner_lane": lane,
            "tool": str(row.get("tool") or "").strip(),
            "external": bool(row.get("external", False)),
            "status": status,
            "probe": list(probe) if probe is not None else None,
            "known_faults": str(row.get("known_faults") or "").strip(),
        })
    return pipes


def _run_probe(probe: list[str], root: Path) -> tuple[bool, int | None, str]:
    try:
        cp = subprocess.run(
            probe,
            shell=False,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=PROBE_TIMEOUT_S,
            cwd=str(root),
            check=False,
        )
    except subprocess.TimeoutExpired:
        return False, None, f"timeout after {PROBE_TIMEOUT_S}s"
    except OSError as exc:
        return False, None, _one_short_line(f"os error: {exc}")
    sample = _one_short_line(cp.stdout if cp.returncode == 0 else (cp.stderr or cp.stdout))
    return cp.returncode == 0, cp.returncode, sample


def check_pipes(
    pipes: list[dict[str, Any]],
    *,
    root: Path = ROOT,
    lane: str | None = None,
    run_probes: bool = True,
) -> dict[str, Any]:
    """Read-only check of each pipe row (never uses shell, never sends/spends/takes winbox)."""
    results: list[dict[str, Any]] = []
    counts: dict[str, int] = {s: 0 for s in sorted(VALID_STATES)}
    for row in pipes:
        if lane and row["owner_lane"] != lane:
            continue
        tool = row["tool"]
        probe = row.get("probe")
        rc: int | None = None
        detail = ""
        if row["status"] == "missing":
            state = "missing"
            detail = "missing"
        elif row.get("external"):
            state = "not_checked"
            detail = "external tool"
        elif not tool or not (root / tool).is_file():
            state = "probe_failed"
            detail = f"tool file not found: {tool or '(empty)'}"
        elif probe and run_probes:
            passed, rc, detail = _run_probe(probe, root)
            state = "probe_ok" if passed else "probe_failed"
        else:
            state = "present_not_probed"
            detail = "file present"
        counts[state] += 1
        results.append({
            "id": row["id"],
            "name": row["name"],
            "owner_lane": row["owner_lane"],
            "status": row["status"],
            "state": state,
            "probe_exit": rc,
            "detail": detail,
            "known_faults": row["known_faults"],
        })
    return {
        "checked_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "lane": lane or "all",
        "total": len(results),
        "probe_ok": counts["probe_ok"],
        "counts": counts,
        "pipes": results,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m tools.org_pipes")
    ap.add_argument("verb", choices=("check", "list"))
    ap.add_argument("--registry", type=Path, default=DEFAULT_REGISTRY)
    ap.add_argument("--lane", choices=sorted(VALID_LANES))
    ap.add_argument("--no-probe", action="store_true", help="skip running read-only probes")
    ap.add_argument("--out", type=Path, help="Write JSON report to this path")
    args = ap.parse_args(argv)
    pipes = load_registry(args.registry)
    if args.verb == "list":
        rows = [p for p in pipes if not args.lane or p["owner_lane"] == args.lane]
        print(json.dumps(rows, ensure_ascii=False, indent=2))
        return 0
    report = check_pipes(pipes, lane=args.lane, run_probes=not args.no_probe)
    encoded = json.dumps(report, ensure_ascii=False, indent=2)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(encoded + "\n", encoding="utf-8")
    else:
        print(encoded)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
