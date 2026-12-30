"""Tests for #144: cmo-capture-operator pipe, agy_permit capture_operator + paseo_ph/session_status."""
from __future__ import annotations

from pathlib import Path

import pytest

from tools import agy_permit, org_pipes

ROOT = Path(__file__).resolve().parents[1]
CWD = str(agy_permit.ROOT)


def test_org_pipes_registers_cmo_capture_operator() -> None:
    pipes = {p["id"]: p for p in org_pipes.load_registry(ROOT / "config" / "org-pipes.yaml")}
    row = pipes["cmo-capture-operator"]
    assert row["owner_lane"] == "cmo"
    assert row["tool"] == "tools/capture_operator.py"
    assert row["status"] == "working"
    assert (ROOT / row["tool"]).is_file()


@pytest.mark.parametrize("role", ["cmo", "cto", "project_head"])
@pytest.mark.parametrize(
    "cmd",
    [
        f"bash scripts/hub/org-python.sh tools/capture_operator.py pack --plan docs/plans/p.yaml --out {agy_permit.HQ}/Work/cap-pack",
        f"bash scripts/hub/org-python.sh -m tools.capture_operator censor --input {agy_permit.HQ}/Work/raw.mp4 --out {agy_permit.ROOT}/worktrees/wt1/out.mp4 --pack-dir {agy_permit.HQ}/Work/cap-pack",
        f"bash scripts/hub/org-python.sh tools/capture_operator.py pull --manifest {agy_permit.HQ}/Work/m.json --dest {agy_permit.HQ}/Work/cap-dest",
        "bash scripts/hub/org-python.sh tools/capture_operator.py --help",
    ],
)
def test_agy_permit_allows_capture_operator_safe_paths(role: str, cmd: str) -> None:
    assert agy_permit.refusal("run_command", {"CommandLine": cmd}, CWD, role) is None


@pytest.mark.parametrize(
    ("role", "cmd"),
    [
        ("coo", f"bash scripts/hub/org-python.sh tools/capture_operator.py pack --plan docs/plans/p.yaml --out {agy_permit.HQ}/Work/cap"),
        ("cfo", f"bash scripts/hub/org-python.sh tools/capture_operator.py pack --plan docs/plans/p.yaml --out {agy_permit.HQ}/Work/cap"),
        ("developer", f"bash scripts/hub/org-python.sh tools/capture_operator.py pack --plan docs/plans/p.yaml --out {agy_permit.HQ}/Work/cap"),
        ("cmo", "bash scripts/hub/org-python.sh tools/capture_operator.py pack --plan docs/plans/p.yaml --out /etc/cap"),
        ("cmo", f"bash scripts/hub/org-python.sh tools/capture_operator.py pack --plan {agy_permit.ROOT}/.env --out {agy_permit.HQ}/Work/cap"),
        ("cmo", f"bash scripts/hub/org-python.sh tools/capture_operator.py archive --pack-dir /etc/bad --drive-parent abc"),
        ("cmo", "bash scripts/hub/org-python.sh tools/capture_operator.py unknown"),
    ],
)
def test_agy_permit_refuses_capture_operator_bad_role_or_paths(role: str, cmd: str) -> None:
    assert agy_permit.refusal("run_command", {"CommandLine": cmd}, CWD, role) is not None


@pytest.mark.parametrize("role", ["cto", "cmo", "coo", "cfo", "cgo"])
@pytest.mark.parametrize(
    "cmd",
    [
        "bash scripts/hub/org-python.sh -m tools.paseo_ph close-shadow --ph 4beb44a4",
        "bash scripts/hub/org-python.sh -m tools.paseo_ph list",
        "bash scripts/hub/org-python.sh -m tools.session_status close --role project_head --session-id 4beb44a4 --status closed",
        "bash scripts/hub/org-python.sh -m tools.session_status list",
    ],
)
def test_agy_permit_allows_clevel_paseo_ph_and_session_status(role: str, cmd: str) -> None:
    assert agy_permit.refusal("run_command", {"CommandLine": cmd}, CWD, role) is None


@pytest.mark.parametrize("role", ["project_head", "developer", "project_manager", ""])
@pytest.mark.parametrize(
    "cmd",
    [
        "bash scripts/hub/org-python.sh -m tools.paseo_ph close-shadow --ph 4beb44a4",
        "bash scripts/hub/org-python.sh -m tools.session_status close --role project_head --session-id 4beb44a4 --status closed",
    ],
)
def test_agy_permit_refuses_non_clevel_paseo_ph_and_session_status(role: str, cmd: str) -> None:
    assert agy_permit.refusal("run_command", {"CommandLine": cmd}, CWD, role) is not None


def test_agy_permit_refuses_disallowed_paseo_ph_and_session_status_subcommands() -> None:
    assert agy_permit.refusal(
        "run_command",
        {"CommandLine": "bash scripts/hub/org-python.sh -m tools.paseo_ph configure"},
        CWD,
        "cmo",
    ) is not None
    assert agy_permit.refusal(
        "run_command",
        {"CommandLine": "bash scripts/hub/org-python.sh -m tools.session_status resume --role cto --session-id abc"},
        CWD,
        "cmo",
    ) is not None


@pytest.mark.parametrize("role", ["cto", "coo", "cmo", "cfo", "cgo"])
@pytest.mark.parametrize(
    "cmd",
    [
        "bash scripts/hub/org-python.sh tools/g2_queue.py add --by coo --url https://vt.tiktok.com/ZStYvvrq5/ --name clip1",
        f"bash scripts/hub/org-python.sh tools/g2_queue.py add --by cmo --clip {agy_permit.HQ}/Work/x/clip.mp4 --name ep1",
        "bash scripts/hub/org-python.sh tools/g2_queue.py status",
    ],
)
def test_agy_permit_allows_g2_queue_for_allowed_clevels(role: str, cmd: str) -> None:
    assert agy_permit.refusal("run_command", {"CommandLine": cmd}, CWD, role) is None


@pytest.mark.parametrize(
    ("role", "cmd"),
    [
        ("project_head", "bash scripts/hub/org-python.sh tools/g2_queue.py status"),
        ("developer", "bash scripts/hub/org-python.sh tools/g2_queue.py add --by coo --url https://vt.tiktok.com/ZStYvvrq5/"),
        ("coo", "bash scripts/hub/org-python.sh tools/g2_queue.py run --loop"),
        ("cmo", f"bash scripts/hub/org-python.sh tools/g2_queue.py add --by cmo --clip {agy_permit.ROOT}/.env --name bad"),
        ("cmo", "bash scripts/hub/org-python.sh tools/g2_queue.py add --by cmo --clip /etc/passwd --name bad"),
    ],
)
def test_agy_permit_refuses_g2_queue_bad_role_subcommand_or_clip(role: str, cmd: str) -> None:
    assert agy_permit.refusal("run_command", {"CommandLine": cmd}, CWD, role) is not None


def test_agy_permit_allows_coo_g2_queue_from_sompong_cwd() -> None:
    cmd = (
        "bash /opt/MoonieXHQ/Agents/Core/scripts/hub/org-python.sh "
        "tools/g2_queue.py add --url https://vt.tiktok.com/ZSthyQtGS/ --name tiktok-ZSthyQtGS --by coo"
    )
    assert agy_permit.refusal("run_command", {"CommandLine": cmd}, "/opt/MoonieXHQ/Projects/MoonieX/SomPong", "coo") is None
