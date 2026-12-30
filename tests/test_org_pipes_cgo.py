"""Tests for CGO owner_lane pipes, agy_permit permissions, and YOUTUBE_API_KEY fallback (#159 §3.5)."""
from __future__ import annotations

import sys
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools import agy_permit, competitor_fetch, org_pipes  # noqa: E402


def test_cgo_is_valid_owner_lane_and_pipes_registered() -> None:
    assert "cgo" in org_pipes.VALID_LANES
    pipes = org_pipes.load_registry(ROOT / "config" / "org-pipes.yaml")
    by_id = {p["id"]: p for p in pipes}

    for pid in ("cgo-daily", "cgo-experiments", "cgo-intel-store", "cgo-competitor-fetch"):
        assert pid in by_id
        assert by_id[pid]["owner_lane"] == "cgo"
        assert by_id[pid]["status"] == "working"
        assert (ROOT / by_id[pid]["tool"]).is_file()

    assert by_id["cmo-lead-magnet-bind"]["owner_lane"] == "cmo"
    assert by_id["cmo-lead-magnet-bind"]["status"] == "working"
    assert by_id["cto-friction-audit"]["owner_lane"] == "cto"
    assert by_id["cto-friction-audit"]["status"] == "working"


@pytest.mark.parametrize(
    "cmd",
    [
        "bash scripts/hub/org-python.sh -m tools.org_pipes list --lane cgo",
        "bash scripts/hub/org-python.sh -m tools.org_pipes check --lane cgo --no-probe",
        "bash scripts/hub/org-python.sh tools/cgo_daily.py digest --date 2026-12-30",
        "bash scripts/hub/org-python.sh tools/cgo_daily.py pull --dry-run --json",
        "bash scripts/hub/org-python.sh tools/cgo_daily.py wake --dry-run --json",
        f"bash scripts/hub/org-python.sh tools/cgo_intel_store.py score --store-dir {agy_permit.ROOT}/worktrees/cgo-test",
        f"bash scripts/hub/org-python.sh tools/cgo_intel_store.py export-latest --store-dir {agy_permit.ROOT}/worktrees/cgo-test --out {agy_permit.ROOT}/docs/plans/latest.yaml",
    ],
)
def test_agy_permit_allows_cgo_self_serve_pipes(cmd: str) -> None:
    assert agy_permit.refusal("run_command", {"CommandLine": cmd}, str(agy_permit.ROOT), role="cgo") is None


@pytest.mark.parametrize(
    ("role", "cmd"),
    [
        ("cgo", "bash scripts/hub/org-python.sh tools/cgo_daily.py pull --json"),
        ("cgo", "bash scripts/hub/org-python.sh tools/cgo_daily.py wake --json"),
        ("cmo", "bash scripts/hub/org-python.sh tools/cgo_daily.py digest"),
        ("cgo", "bash scripts/hub/org-python.sh tools/cgo_intel_store.py score --sync-db"),
        ("cgo", "bash scripts/hub/org-python.sh tools/cgo_intel_store.py export-latest --out /etc/passwd"),
    ],
)
def test_agy_permit_refuses_unsafe_cgo_pipe_forms(role: str, cmd: str) -> None:
    assert agy_permit.refusal("run_command", {"CommandLine": cmd}, str(agy_permit.ROOT), role=role) is not None


def test_youtube_api_key_falls_back_to_infisical(monkeypatch) -> None:
    import tools

    monkeypatch.delenv("YOUTUBE_API_KEY", raising=False)
    seen: list[tuple[str, str, str, str]] = []

    fake_inf = types.SimpleNamespace(
        Org=lambda host: {"host": host},
        self_host=lambda: "contabo",
        _project=lambda org, name: {"id": "proj-1", "name": name},
        _get_secret=lambda org, pid, env, name, path="/": (
            seen.append((pid, env, name, path)) or {"secretValue": "yt-fake-key-123"}
        ),
    )
    monkeypatch.setitem(sys.modules, "tools.infisical_setup", fake_inf)
    monkeypatch.setattr(tools, "infisical_setup", fake_inf, raising=False)
    assert competitor_fetch._resolve_youtube_api_key() == "yt-fake-key-123"
    assert seen == [("proj-1", "prod", "YOUTUBE_API_KEY", "/")]


def test_youtube_api_key_fallback_fails_closed_to_empty(monkeypatch) -> None:
    import tools

    monkeypatch.delenv("YOUTUBE_API_KEY", raising=False)

    def _boom():
        raise RuntimeError("no creds")

    fake_inf = types.SimpleNamespace(Org=lambda h: None, self_host=_boom)
    monkeypatch.setitem(sys.modules, "tools.infisical_setup", fake_inf)
    monkeypatch.setattr(tools, "infisical_setup", fake_inf, raising=False)
    assert competitor_fetch._resolve_youtube_api_key() == ""
