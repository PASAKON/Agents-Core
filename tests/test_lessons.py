"""Tests for per-role lessons files and spawn-path injection (#186 Part C)."""
from __future__ import annotations

import os
from pathlib import Path
import runpy
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from lib import lessons  # noqa: E402
from tools import paseo_clevel, spawn_ph  # noqa: E402


def test_repo_lessons_valid_and_contain_cto_2027_entry():
    counts = lessons.validate_all_lessons(ROOT / "lessons")
    assert counts["cto"] >= 1
    assert all(cnt <= lessons.MAX_LESSONS_PER_ROLE for cnt in counts.values())

    cto_entries = lessons.load_lessons("cto", ROOT / "lessons")
    assert any(
        e["date"] == "2027-01-01"
        and e["miss"] == "voice samples for a persona used the wrong age"
        and e["rule"] == "read the persona's own record before making its voice or picture"
        and e["evidence"] == "Q-20261231-2044-2cf0"
        for e in cto_entries
    )


def test_load_lessons_enforces_cap_required_fields_date_and_symlinks(tmp_path: Path):
    # Missing file -> empty list (no crash).
    assert lessons.load_lessons("cfo", tmp_path) == []
    assert lessons.format_lessons_prompt("cfo", tmp_path) == ""

    # > 20 entries refused.
    too_many = ["role: cto", "entries:"]
    for i in range(21):
        too_many.extend([
            '  - date: "2027-01-01"',
            f'    miss: "miss {i}"',
            f'    rule: "rule {i}"',
            f'    evidence: "EV-{i}"',
        ])
    (tmp_path / "cto.yaml").write_text("\n".join(too_many) + "\n", encoding="utf-8")
    with pytest.raises(ValueError, match="too_many_lessons"):
        lessons.load_lessons("cto", tmp_path)

    # Missing evidence refused.
    (tmp_path / "cmo.yaml").write_text(
        'role: cmo\nentries:\n  - date: "2027-01-01"\n    miss: "x"\n    rule: "y"\n    evidence: ""\n',
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="missing_lesson_field"):
        lessons.load_lessons("cmo", tmp_path)

    # Invalid date refused.
    (tmp_path / "cgo.yaml").write_text(
        'role: cgo\nentries:\n  - date: "Jan 1"\n    miss: "x"\n    rule: "y"\n    evidence: "EV-1"\n',
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="invalid_lesson_date"):
        lessons.load_lessons("cgo", tmp_path)

    # Symlink refused.
    target = tmp_path / "real.yaml"
    target.write_text("role: coo\nentries: []\n", encoding="utf-8")
    os.symlink(target, tmp_path / "coo.yaml")
    with pytest.raises(ValueError, match="symlink_refused"):
        lessons.load_lessons("coo", tmp_path)


def test_spawn_paths_read_role_lessons():
    ptr = runpy.run_path(str(ROOT / "scripts" / "paseo" / "ph_pointer.py"))
    cto_env = {"ORG_PASEO_CLEVEL": "12345678", "CXO_ROLE": "cto", "CXO_SESSION_ID": "12345678"}
    assert "Q-20261231-2044-2cf0" in ptr["text"](cto_env)
    assert "Q-20261231-2044-2cf0" in ptr["text"](cto_env, agy=True)

    cgo_env = {"ORG_PASEO_CLEVEL": "12345678", "CXO_ROLE": "cgo", "CXO_SESSION_ID": "12345678"}
    assert "Role lessons" not in ptr["text"](cgo_env)

    ph_env = {"ORG_PASEO_PH": "12345678", "ORG_PH_LANE": "cto", "ORG_PH_PROJECT": "Demo", "CXO_SESSION_ID": "12345678"}
    assert "PR-1441" in ptr["text"](ph_env)
    assert "PR-1441" in ptr["text"](ph_env, agy=True)

    assert "Q-20261231-2044-2cf0" in paseo_clevel.first_prompt("cto", "12345678")
    assert "Role lessons" not in paseo_clevel.first_prompt("cgo", "12345678")

    ph_prompt = spawn_ph.first_prompt("12345678", "cto", "Demo", "abcdef01")
    assert "PR-1441" in ph_prompt
    assert '"' not in ph_prompt

    cxo_sh = (ROOT / "scripts" / "cxo-claude.sh").read_text(encoding="utf-8")
    assert "-m lib.lessons" in cxo_sh
    cos_sh = (ROOT / "scripts" / "paseo" / "cos.sh").read_text(encoding="utf-8")
    assert "safe_lessons_prompt" in cos_sh
