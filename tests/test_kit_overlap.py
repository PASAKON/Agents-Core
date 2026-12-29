"""Standalone unit tests for tools/kit_overlap.py (salvaged from PR #672)."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools import kit_overlap  # noqa: E402


def test_overlap_detects_shared_pr_and_contabo_local_files(monkeypatch, tmp_path: Path) -> None:
    skill = ".claude/skills/demo/SKILL.md"
    prs = [
        {"number": 1, "headRefName": "one", "files": [{"path": skill}, {"path": "a.py"}]},
        {"number": 2, "headRefName": "two", "files": [{"path": "a.py"}, {"path": "unique.py"}]},
    ]

    def fake_run(cmd, cwd=None, check=False, capture_output=False, text=False):
        if cmd[:3] == ["gh", "pr", "list"]:
            return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(prs), stderr="")
        if cmd[:2] == ["git", "log"]:
            return subprocess.CompletedProcess(cmd, 0, stdout=f"{skill}\0", stderr="")
        raise AssertionError(f"unexpected command: {cmd}")

    monkeypatch.setattr(kit_overlap.subprocess, "run", fake_run)

    output: list[str] = []
    assert kit_overlap.run(tmp_path, contabo=True, out=output.append) == 0
    assert output == [f"{skill} | #1, contabo-local", "a.py | #1, #2"]

    output.clear()
    assert kit_overlap.run(tmp_path, contabo=False, out=output.append) == 0
    assert output == ["a.py | #1, #2"]


def test_overlap_errors_still_return_zero(monkeypatch, tmp_path: Path) -> None:
    def fake_run(cmd, cwd=None, check=False, capture_output=False, text=False):
        return subprocess.CompletedProcess(cmd, 0, stdout="bad json", stderr="")

    monkeypatch.setattr(kit_overlap.subprocess, "run", fake_run)

    output: list[str] = []
    assert kit_overlap.run(tmp_path, contabo=False, out=output.append) == 0
    assert output == ["kit_overlap: could not read open PRs"]
