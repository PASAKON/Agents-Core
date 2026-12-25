"""Offline tests for Mac Editor PH setup (BlackLiquidity & MyPasakon)."""
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

from tools import paseo_ph, ph_brain

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "mac-paseo-ph-setup.sh"


def test_editor_phs_resolve_to_gemini_helium_medium():
    for project in ("BlackLiquidity", "MyPasakon"):
        assert ph_brain.project_model(project) == "gemini-helium-medium"
        assert paseo_ph.agy_engine(project) == ("gemini-helium", "medium")


def test_setup_script_syntax_valid_and_no_gnu_timeout():
    r = subprocess.run(["bash", "-n", str(SCRIPT)], capture_output=True, text=True, timeout=10)
    assert r.returncode == 0, r.stderr
    src = SCRIPT.read_text(encoding="utf-8")
    assert "daemon restart" not in src
    assert "claude-home/settings.json" not in src or "never" in src


def test_setup_script_check_mode_with_fake_cli(tmp_path: Path):
    paseo_home = tmp_path / "paseo-home"
    paseo_home.mkdir()
    (paseo_home / "org-on").write_text("")
    (paseo_home / "org-agy-ph-on").write_text("")
    (paseo_home / "config.json").write_text(
        json.dumps({"agents": {"providers": paseo_ph.providers()}}),
        encoding="utf-8",
    )
    fake_paseo = tmp_path / "paseo"
    fake_paseo.write_text('#!/bin/sh\necho \'[{"id":"a1"},{"id":"a2"}]\'\n')
    fake_paseo.chmod(0o755)
    fake_agy = tmp_path / "agy"
    fake_agy.write_text('#!/bin/sh\necho "gemini-helium"\n')
    fake_agy.chmod(0o755)

    env = {
        **os.environ,
        "ORG_PASEO_HOME": str(paseo_home),
        "ORG_PASEO_CLI": str(fake_paseo),
        "ORG_AGY_BIN": str(fake_agy),
    }
    r = subprocess.run(["bash", str(SCRIPT), "check"], capture_output=True, text=True, env=env, timeout=15)
    assert r.returncode == 0, r.stderr
    out = r.stdout
    assert "daemon=answering" in out
    assert "running_agents=2" in out
    assert "org_on=present" in out
    assert "org_agy_ph_on=present" in out
    assert "config_problem=ok" in out
    assert "agy_model_gemini-helium=listed" in out
