"""Tests for CFO broker_revenue, CGO tools, agy_permit hot-reload, roster, and org-pipes polish."""
from __future__ import annotations

import importlib
import importlib.util
import json
import os
import sys
from pathlib import Path

import pytest
import yaml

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


@pytest.mark.parametrize(
    "cmd",
    [
        "bash scripts/hub/org-python.sh tools/cgo_experiments.py list",
        "bash scripts/hub/org-python.sh tools/cgo_experiments.py due --no-persist",
        "bash scripts/hub/org-python.sh tools/cgo_experiments.py export-arms",
        f"bash scripts/hub/org-python.sh tools/cgo_experiments.py upsert --file docs/plans/exp.json --store-dir {ROOT}/worktrees/ph-cgo-cfo-polish",
        f"bash scripts/hub/org-python.sh tools/cgo_experiments.py activate EXP-1 --store-dir {ROOT}/worktrees/ph-cgo-cfo-polish",
        f"bash scripts/hub/org-python.sh tools/cgo_experiments.py status EXP-1 win --store-dir {ROOT}/worktrees/ph-cgo-cfo-polish",
        "bash scripts/hub/org-python.sh tools/take1_prediction.py prior --predictions docs/plans/p.csv --outcomes docs/plans/o.csv --channel bl --format s --template-revision v1 --pipeline-mode test --model-version m1",
    ],
)
def test_cgo_allowed_experiments_and_take1_prior(cmd: str) -> None:
    assert agy_permit.refusal("run_command", {"CommandLine": cmd}, ROOT, role="cgo") is None


@pytest.mark.parametrize(
    "bad_cmd",
    [
        "bash scripts/hub/org-python.sh tools/cgo_experiments.py list --store-dir /etc",
        "bash scripts/hub/org-python.sh tools/cgo_experiments.py upsert --file docs/plans/exp.json --store-dir /etc",
        "bash scripts/hub/org-python.sh tools/cgo_experiments.py upsert --file /opt/MoonieXHQ/Agents/Core/.env",
        "bash scripts/hub/org-python.sh tools/take1_prediction.py prior --predictions /opt/MoonieXHQ/Agents/Core/.env --outcomes o.csv",
        "bash scripts/hub/org-python.sh tools/take1_prediction.py unknown",
    ],
)
def test_cgo_refused_bad_store_dir_and_secrets(bad_cmd: str) -> None:
    assert agy_permit.refusal("run_command", {"CommandLine": bad_cmd}, ROOT, role="cgo") is not None


def _load_wrapper(name: str, rel: str):
    paseo_dir = str(REPO / "scripts" / "paseo")
    if paseo_dir not in sys.path:
        sys.path.insert(0, paseo_dir)
    spec = importlib.util.spec_from_file_location(name, REPO / rel)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.mark.parametrize(
    ("name", "rel"),
    [
        ("acp_hot_reload_test", "scripts/paseo/acp-default-mode.py"),
        ("codex_hot_reload_test", "scripts/paseo/codex-default-mode.py"),
    ],
)
def test_default_mode_wrappers_reload_agy_permit_on_mtime_change(
    tmp_path: Path, monkeypatch, name: str, rel: str
) -> None:
    mod = _load_wrapper(name, rel)
    mod_name = f"{name}_permit"
    fake_file = tmp_path / f"{mod_name}.py"
    fake_file.write_text("VALUE = 1\ndef switched_on(): return False\n", encoding="utf-8")
    monkeypatch.syspath_prepend(str(tmp_path))
    importlib.invalidate_caches()
    spec = importlib.util.spec_from_file_location(mod_name, fake_file)
    assert spec and spec.loader
    fake_mod = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, mod_name, fake_mod)
    spec.loader.exec_module(fake_mod)

    reloads = []
    real_reload = importlib.reload

    def spy_reload(m):
        reloads.append(m)
        return real_reload(m)

    monkeypatch.setattr(mod, "agy_permit", fake_mod)
    monkeypatch.setattr(mod, "_AGY_PERMIT_MTIME_NS", os.stat(fake_file).st_mtime_ns)
    monkeypatch.setattr(mod.importlib, "reload", spy_reload)

    # Same mtime -> no reload
    mod._permit()
    assert reloads == []

    # Bumped mtime -> reloads once, then stabilizes
    fake_file.write_text("VALUE = 2\ndef switched_on(): return False\n", encoding="utf-8")
    cur_ns = os.stat(fake_file).st_mtime_ns
    os.utime(fake_file, ns=(cur_ns + 1_000_000_000, cur_ns + 1_000_000_000))
    got = mod._permit()
    assert len(reloads) == 1
    assert got.VALUE == 2
    mod._permit()
    assert len(reloads) == 1

    # Also verify answered_by_rule invokes _permit()
    called = []
    monkeypatch.setattr(mod, "_permit", lambda: (called.append(1) or fake_mod))
    req = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "session/request_permission", "params": {}}).encode()
    mod.answered_by_rule(req)
    assert called == [1]


def test_roster_dannlongdo_and_advisor_bridge_working() -> None:
    roster = yaml.safe_load((REPO / "config" / "competitors" / "roster.yaml").read_text(encoding="utf-8"))
    mpk = roster["channels"]["mypasakon"]["platforms"]
    yt_handles = [r["handle"] for r in mpk["yt_shorts"] if r["status"] == "ACTIVE"]
    tt_handles = [r["handle"] for r in mpk["tiktok"] if r["status"] == "ACTIVE"]
    assert yt_handles == ["Dann.LongDo"]
    for want in ("dannlongdo", "dannlongdo.creator", "rhea_trader_thailand"):
        assert want in tt_handles
    assert len(tt_handles) == 8
    assert len(tt_handles) <= roster["lifecycle"]["active_cap_per_channel_platform"]

    pipes_raw = yaml.safe_load((REPO / "config" / "org-pipes.yaml").read_text(encoding="utf-8"))
    by_id = {p["id"]: p for p in pipes_raw["pipes"]}
    assert by_id["cto-advisor-bridge"]["status"] == "working"
    assert by_id["cto-advisor-bridge"]["known_faults"] == ""
