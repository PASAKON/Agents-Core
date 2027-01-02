"""Loader and read-only daily check runner for config/org-pipes.yaml."""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from unittest.mock import patch

import yaml

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from lib.roles import c_level_roles  # noqa: E402

DEFAULT_REGISTRY = ROOT / "config" / "org-pipes.yaml"
VALID_LANES = frozenset(c_level_roles())
VALID_STATUSES = frozenset({"working", "building", "in_repair", "missing"})
VALID_STATES = frozenset({
    "probe_ok",
    "probe_failed",
    "present_not_probed",
    "not_checked",
    "missing",
    "blocked_for_owner",
})
VALID_EXECUTION_SURFACES = frozenset({"room", "runcard", "timer", "external"})
RUNCARD_OWNER_PROBE = "bash scripts/hub/org-python.sh tools/ask_run.py list"
PROBE_TIMEOUT_S = 30
_REDACT_RE = re.compile(r"(?:sk-|ghp_|gho_|xox[baprs]-|AKIA|Bearer\s+)[A-Za-z0-9._-]+", re.IGNORECASE)
_FAULT_PR_RE = re.compile(r"\b(fix|bug|bugfix|fault|repair|hotfix|broken)\b", re.IGNORECASE)

PermitChecker = Callable[[str, str, str], str | None]


class RegistryError(ValueError):
    """Invalid org-pipes registry."""


def _one_short_line(text: str, limit: int = 120) -> str:
    cleaned = _REDACT_RE.sub("[REDACTED]", text or "")
    line = " ".join(cleaned.splitlines()).strip()
    return line if len(line) <= limit else line[: limit - 3] + "..."


def _default_permit_checker(cmd: str, cwd: str, role: str) -> str | None:
    """Evaluate owner-lane room permission via tools.agy_permit.refusal without live inbox state."""
    from tools import agy_permit  # noqa: PLC0415

    # Always resolve relative org-python.sh against agy_permit.ROOT (live checkout),
    # even when check_pipes() runs from inside a worktree.
    eff_cwd = str(agy_permit.ROOT) if "/worktrees/" in cwd.replace("\\", "/") else cwd
    if role == "coo":
        with patch.object(agy_permit, "_cos_unified_on", lambda *a, **k: False):
            return agy_permit.refusal("run_command", {"CommandLine": cmd}, eff_cwd, role=role)
    return agy_permit.refusal("run_command", {"CommandLine": cmd}, eff_cwd, role=role)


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
        is_external = bool(row.get("external", False))
        raw_surface = row.get("execution_surface")
        if raw_surface is None:
            exec_surface = "external" if is_external else "room"
        else:
            exec_surface = str(raw_surface).strip().lower()
            if exec_surface not in VALID_EXECUTION_SURFACES:
                raise RegistryError(
                    f"{pid}: invalid execution_surface {exec_surface!r} "
                    f"(expected {sorted(VALID_EXECUTION_SURFACES)})"
                )
        raw_owner_probe = row.get("owner_probe")
        if raw_owner_probe is not None and not isinstance(raw_owner_probe, str):
            raise RegistryError(f"{pid}: owner_probe must be a string")
        owner_probe = raw_owner_probe.strip() if isinstance(raw_owner_probe, str) and raw_owner_probe.strip() else None
        pipes.append({
            "id": pid,
            "name": name,
            "owner_lane": lane,
            "tool": str(row.get("tool") or "").strip(),
            "external": is_external,
            "execution_surface": exec_surface,
            "owner_probe": owner_probe,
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


def _normalize_repo_path(path_str: str) -> str:
    return Path(path_str.strip()).as_posix().lstrip("./")


def _match_open_fault_prs(tool: str, open_prs: list[dict[str, Any]] | None) -> list[Any]:
    """Return PR numbers for open bug/fix PRs touching ``tool`` or its non-root package dir."""
    if not tool or not open_prs:
        return []
    norm_tool = _normalize_repo_path(tool)
    tool_parent = Path(norm_tool).parent
    check_sibling = str(tool_parent) not in (".", "tools", "scripts")
    matched: list[Any] = []
    seen: set[str] = set()
    for pr in open_prs:
        if not isinstance(pr, dict):
            continue
        title = str(pr.get("title") or "")
        branch = str(pr.get("headRefName") or pr.get("branch") or "")
        labels_raw = pr.get("labels") or []
        label_text = " ".join(
            str(item.get("name") if isinstance(item, dict) else item)
            for item in labels_raw
            if item
        )
        is_fault = bool(pr.get("is_fault")) or bool(_FAULT_PR_RE.search(f"{title} {branch} {label_text}"))
        if not is_fault:
            continue
        files_raw = pr.get("files") or []
        hit = False
        for entry in files_raw:
            raw_p = entry.get("path") if isinstance(entry, dict) else entry
            if not isinstance(raw_p, str) or not raw_p.strip():
                continue
            norm_p = _normalize_repo_path(raw_p)
            if norm_p == norm_tool or (check_sibling and Path(norm_p).parent == tool_parent):
                hit = True
                break
        if hit and "number" in pr:
            pr_num = pr["number"]
            key = str(pr_num)
            if key not in seen:
                seen.add(key)
                matched.append(pr_num)
    return matched


def _owner_probe_cmd(row: dict[str, Any], exec_surface: str) -> str:
    explicit = row.get("owner_probe")
    if isinstance(explicit, str) and explicit.strip():
        return explicit.strip()
    if exec_surface == "runcard":
        return RUNCARD_OWNER_PROBE
    return f"bash scripts/hub/org-python.sh {row['tool']} --help"


def _load_open_prs_json(path: Path) -> list[dict[str, Any]]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise RegistryError(f"invalid --open-prs-json {path}: {exc}") from exc
    if not isinstance(raw, list):
        raise RegistryError(f"{path}: expected a JSON list of open PR dicts")
    return raw


def check_pipes(
    pipes: list[dict[str, Any]],
    *,
    root: Path = ROOT,
    lane: str | None = None,
    run_probes: bool = True,
    permit_checker: PermitChecker | None = None,
    open_prs: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Read-only check of each pipe row (never uses shell, never sends/spends/takes winbox)."""
    checker = permit_checker or _default_permit_checker
    results: list[dict[str, Any]] = []
    counts: dict[str, int] = {s: 0 for s in sorted(VALID_STATES)}
    fault_declared_missing_count = 0
    for row in pipes:
        if lane and row["owner_lane"] != lane:
            continue
        tool = row["tool"]
        probe = row.get("probe")
        is_external = bool(row.get("external"))
        exec_surface = str(row.get("execution_surface") or ("external" if is_external else "room")).strip().lower()
        rc: int | None = None
        detail = ""
        owner_permitted: bool | None = None

        if row["status"] == "missing":
            state = "missing"
            detail = "missing"
        elif is_external or exec_surface == "external":
            state = "not_checked"
            detail = "external tool"
        elif not tool or not (root / tool).is_file():
            state = "probe_failed"
            detail = f"tool file not found: {tool or '(empty)'}"
        else:
            if probe and run_probes:
                passed, rc, detail = _run_probe(probe, root)
                state = "probe_ok" if passed else "probe_failed"
            else:
                state = "present_not_probed"
                detail = "file present"

            if exec_surface in ("room", "runcard"):
                eff_cmd = _owner_probe_cmd(row, exec_surface)
                refusal_msg = checker(eff_cmd, str(root), row["owner_lane"])
                if refusal_msg:
                    owner_permitted = False
                    if state in ("probe_ok", "present_not_probed"):
                        state = "blocked_for_owner"
                        detail = _one_short_line(refusal_msg)
                else:
                    owner_permitted = True

        matching_prs = _match_open_fault_prs(tool, open_prs)
        known_faults = str(row.get("known_faults") or "").strip()
        fault_declared_missing = bool(row["status"] == "working" and matching_prs and not known_faults)
        if fault_declared_missing:
            fault_declared_missing_count += 1

        counts[state] += 1
        results.append({
            "id": row["id"],
            "name": row["name"],
            "owner_lane": row["owner_lane"],
            "execution_surface": exec_surface,
            "owner_permitted": owner_permitted,
            "status": row["status"],
            "state": state,
            "probe_exit": rc,
            "detail": detail,
            "known_faults": known_faults,
            "fault_declared_missing": fault_declared_missing,
            "fault_status": "fault declared missing" if fault_declared_missing else "",
            "matching_open_fault_prs": matching_prs,
        })
    return {
        "checked_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "lane": lane or "all",
        "total": len(results),
        "probe_ok": counts["probe_ok"],
        "fault_declared_missing_count": fault_declared_missing_count,
        "counts": counts,
        "pipes": results,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m tools.org_pipes")
    ap.add_argument("verb", choices=("check", "list"))
    ap.add_argument("--registry", type=Path, default=DEFAULT_REGISTRY)
    ap.add_argument("--lane", choices=sorted(VALID_LANES))
    ap.add_argument("--no-probe", action="store_true", help="skip running read-only probes")
    ap.add_argument("--open-prs-json", type=Path, default=None, help="JSON list of open PR dicts for fault honesty check")
    ap.add_argument("--out", type=Path, help="Write JSON report to this path")
    args = ap.parse_args(argv)
    try:
        pipes = load_registry(args.registry)
        open_prs = _load_open_prs_json(args.open_prs_json) if args.open_prs_json is not None else None
    except RegistryError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    if args.verb == "list":
        rows = [p for p in pipes if not args.lane or p["owner_lane"] == args.lane]
        print(json.dumps(rows, ensure_ascii=False, indent=2))
        return 0
    report = check_pipes(pipes, lane=args.lane, run_probes=not args.no_probe, open_prs=open_prs)
    encoded = json.dumps(report, ensure_ascii=False, indent=2)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(encoded + "\n", encoding="utf-8")
    else:
        print(encoded)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
