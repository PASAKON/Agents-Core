"""Loader for config/job-footprints.yaml (peak RAM, CPU cores, disk per job kind and host)."""
from __future__ import annotations

import math
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parent.parent
FOOTPRINTS_CONFIG = ROOT / "config" / "job-footprints.yaml"

_FIELDS = ("peak_ram_gb", "peak_cpu_cores", "peak_disk_gb")
_VALID_BASIS = ("measured", "estimated")

DEFAULT_PEAK: dict[str, Any] = {
    "peak_ram_gb": 1.5,
    "peak_cpu_cores": 1.0,
    "peak_disk_gb": 1.0,
    "basis": "estimated",
}


def _clean_row(raw: Any, fallback: dict[str, Any] | None = None) -> dict[str, Any]:
    base = fallback if fallback is not None else DEFAULT_PEAK
    if not isinstance(raw, dict):
        return dict(base)
    out: dict[str, Any] = {}
    for key in _FIELDS:
        val = raw.get(key)
        if isinstance(val, bool):
            out[key] = float(base[key])
            continue
        try:
            num = float(val)
        except (TypeError, ValueError):
            out[key] = float(base[key])
            continue
        if not math.isfinite(num) or num < 0:
            out[key] = float(base[key])
        else:
            out[key] = num
    basis = str(raw.get("basis") or "").strip().lower()
    out["basis"] = basis if basis in _VALID_BASIS else str(base.get("basis", "estimated"))
    return out


def load(path: Path | None = None) -> dict[str, Any]:
    """Load the footprints YAML; return an empty dict on any read/parse error."""
    target = FOOTPRINTS_CONFIG if path is None else Path(path)
    try:
        data = yaml.safe_load(target.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 -- missing or malformed file falls back to default
        return {}
    return data if isinstance(data, dict) else {}


def _norm(value: Any) -> str:
    return str(value or "").strip().lower()


def peak(kind: str | None, host: str | None, *, path: Path | None = None) -> dict[str, Any]:
    """Return the footprint row for (kind, host); never raises.

    Lookup order:
      1. jobs.<kind>.<host>
      2. jobs.<kind>.default
      3. top-level default (or jobs.default.<host> / jobs.default.default)
      4. DEFAULT_PEAK constant
    """
    try:
        data = load(path)
        top_default = _clean_row(data.get("default"), DEFAULT_PEAK)
        jobs = data.get("jobs")
        if not isinstance(jobs, dict):
            return top_default

        # Lowercase key views without crashing on non-string keys.
        norm_jobs = {_norm(k): v for k, v in jobs.items() if isinstance(v, dict)}
        k = _norm(kind)
        h = _norm(host)

        if k and k in norm_jobs:
            by_host = {_norm(hk): hv for hk, hv in norm_jobs[k].items() if isinstance(hv, dict)}
            if h and h in by_host:
                return _clean_row(by_host[h], top_default)
            if "default" in by_host:
                return _clean_row(by_host["default"], top_default)

        if "default" in norm_jobs:
            by_host = {_norm(hk): hv for hk, hv in norm_jobs["default"].items() if isinstance(hv, dict)}
            if h and h in by_host:
                return _clean_row(by_host[h], top_default)
            if "default" in by_host:
                return _clean_row(by_host["default"], top_default)

        return top_default
    except Exception:  # noqa: BLE001 -- contract: never raise
        return dict(DEFAULT_PEAK)
