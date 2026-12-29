"""Tests for CFO-only `broker_revenue` allowlist in `tools/agy_permit.py` (Q-20261229-1735-c246)."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from tools import agy_permit  # noqa: E402

ROOT = str(agy_permit.ROOT)


@pytest.mark.parametrize(
    "cmd",
    [
        "bash scripts/hub/org-python.sh tools/broker_revenue.py --month 2026-12",
        "bash scripts/hub/org-python.sh tools/broker_revenue.py --month 2026-12 --api-only",
        "bash scripts/hub/org-python.sh tools/broker_revenue.py --month 2026-12 --broker exness --api-only",
        "bash scripts/hub/org-python.sh tools/broker_revenue.py --month 2026-12 --broker xm",
        "bash scripts/hub/org-python.sh tools/broker_revenue.py --month 2026-12 --broker all --api-only",
        "bash scripts/hub/org-python.sh -m tools.broker_revenue --month 2026-12 --api-only",
        "bash scripts/hub/org-python.sh -m tools.broker_revenue --month 2026-12 --broker xm",
    ],
)
def test_cfo_allowed_broker_revenue_safe_forms(cmd: str) -> None:
    assert agy_permit.refusal("run_command", {"CommandLine": cmd}, ROOT, role="cfo") is None


@pytest.mark.parametrize(
    "role",
    ["cto", "cmo", "cgo", "coo", "project_head", "project_manager", "data_analyst", ""],
)
def test_non_cfo_roles_refused_broker_revenue(role: str) -> None:
    cmd = "bash scripts/hub/org-python.sh tools/broker_revenue.py --month 2026-12 --api-only"
    why = agy_permit.refusal("run_command", {"CommandLine": cmd}, ROOT, role=role)
    assert why is not None and "broker_revenue runs only as cfo" in why


@pytest.mark.parametrize(
    "bad_cmd",
    [
        "bash scripts/hub/org-python.sh tools/broker_revenue.py",
        "bash scripts/hub/org-python.sh tools/broker_revenue.py --month 2026-12 --config /etc/passwd",
        "bash scripts/hub/org-python.sh tools/broker_revenue.py --month 2026-12 --unknown",
        "bash scripts/hub/org-python.sh tools/broker_revenue.py --month 202612",
        "bash scripts/hub/org-python.sh tools/broker_revenue.py --month 2026-12 --broker binance",
        "bash scripts/hub/org-python.sh tools/broker_revenue.py --month 2026-12 --month 2026-11",
        "bash scripts/hub/org-python.sh tools/broker_revenue.py --month 2026-12; id",
        "bash scripts/hub/org-python.sh tools/broker_revenue.py --month $(date +%Y-%m)",
    ],
)
def test_cfo_refused_config_bad_flags_and_injection(bad_cmd: str) -> None:
    why = agy_permit.refusal("run_command", {"CommandLine": bad_cmd}, ROOT, role="cfo")
    assert why is not None
