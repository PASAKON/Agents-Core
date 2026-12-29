"""Unit tests for scripts/dev-preflight.sh (AUDIT-283133-IMPL)."""
from __future__ import annotations

import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PREFLIGHT = ROOT / "scripts" / "dev-preflight.sh"


def test_dev_preflight_help_mentions_ci_and_kit_overlap() -> None:
    res = subprocess.run(["bash", str(PREFLIGHT), "--help"], text=True, capture_output=True, check=False)
    assert res.returncode == 0
    assert "8-shard" in res.stdout
    assert "kit_overlap.py" in res.stdout
    assert "skill-lint.py" in res.stdout


def test_dev_preflight_runs_explicit_test_and_skips_overlap(tmp_path: Path) -> None:
    res = subprocess.run(
        [
            "bash",
            str(PREFLIGHT),
            "--repo",
            str(ROOT),
            "--skip-overlap",
            "tests/test_kit_overlap.py",
        ],
        text=True,
        capture_output=True,
        check=False,
    )
    assert res.returncode == 0, res.stdout + res.stderr
    assert "[1/3] skill-lint" in res.stdout
    assert "[2/3] affected pytest" in res.stdout
    assert "tests/test_kit_overlap.py" in res.stdout
    assert "skip: --skip-overlap set" in res.stdout
    assert "preflight PASS" in res.stdout
