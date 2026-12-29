"""Tests for fail-closed role validation in lib.db.create_task (AUDIT-283133-IMPL)."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from lib import db as db_mod  # noqa: E402


@pytest.mark.parametrize("bad_role", ["worker", "reviewer", "dev", "devops", "designer", "Developer", ""])
def test_create_task_refuses_unknown_role_and_lists_valid_roles(monkeypatch, tmp_path: Path, bad_role: str) -> None:
    monkeypatch.setattr(db_mod, "DB_PATH", tmp_path / "tasks.db")
    db_mod.init()
    with pytest.raises(ValueError, match=r"unknown role") as exc_info:
        db_mod.create_task("mooniex-agents", bad_role, "bad role test", "should fail")
    msg = str(exc_info.value)
    assert "developer" in msg
    assert "tester" in msg
    assert "data_analyst" in msg
    assert "browser_operator" in msg


def test_create_task_accepts_registered_role(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr(db_mod, "DB_PATH", tmp_path / "tasks.db")
    db_mod.init()
    tid = db_mod.create_task("mooniex-agents", "developer", "valid role test", "should pass")
    assert tid.startswith("task-")
