"""Offline tests: scripts/paseo/org-other.sh calls tools.register_cxo on allowed starts only."""
from __future__ import annotations

import os
import shutil
import subprocess
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _copy_repo(tmp_path: Path) -> tuple[Path, Path, Path]:
    repo = tmp_path / "repo"
    shutil.copytree(
        ROOT / "scripts" / "paseo",
        repo / "scripts" / "paseo",
        ignore=shutil.ignore_patterns("app", "agy-hooks"),
    )
    (repo / "scripts" / "paseo" / "agy-hooks" / ".agents").mkdir(parents=True)
    (repo / "scripts" / "paseo" / "agy-hooks" / ".agents" / "hooks.json").write_text("{}", encoding="utf-8")
    (repo / "tools").mkdir()
    shutil.copy2(ROOT / "tools" / "agy_permit.py", repo / "tools")   # acp-default-mode.py reads it
    (repo / "scripts" / "lib").mkdir(parents=True)
    (repo / "scripts" / "lib" / "cos_host.py").write_text('print("contabo")\n', encoding="utf-8")
    (repo / "scripts" / "lib" / "coo_host.py").write_text('print("contabo")\n', encoding="utf-8")
    (repo / "scripts" / "lib" / "ph-prepare.sh").write_text("org_flag() { false; }\n", encoding="utf-8")
    shutil.copy2(ROOT / "scripts" / "lib" / "job-scope.sh", repo / "scripts" / "lib")
    log = tmp_path / "reg.log"
    (repo / "scripts" / "hub").mkdir(parents=True)
    org_py = repo / "scripts" / "hub" / "org-python.sh"
    org_py.write_text(f'#!/bin/sh\necho "$*" >> "{log}"\n', encoding="utf-8")
    org_py.chmod(0o755)
    db_env = repo / "scripts" / "hub" / "with-org-db-env.sh"
    db_env.write_text('#!/bin/sh\nexec "$@"\n', encoding="utf-8")
    db_env.chmod(0o755)
    cli = tmp_path / "agy"
    cli.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    cli.chmod(0o755)
    return repo, cli, log


def test_allowed_start_calls_register_cxo_once(tmp_path: Path):
    repo, cli, log = _copy_repo(tmp_path)
    paseo_home = tmp_path / "paseo"
    paseo_home.mkdir()
    (paseo_home / "org-on").write_text("")
    (paseo_home / "org-agy-ph-on").write_text("")
    env = {
        "PATH": os.environ["PATH"],
        "HOME": str(tmp_path),
        "ORG_PASEO_HOME": str(paseo_home),
        "ORG_PASEO_PH": "abcd1234",
        "CXO_ROLE": "project_head",
        "CXO_SESSION_ID": "abcd1234",
    }
    r = subprocess.run(
        ["bash", str(repo / "scripts" / "paseo" / "org-other.sh"), str(cli), "acp"],
        input="",
        capture_output=True,
        text=True,
        env=env,
        timeout=15,
    )
    assert r.returncode == 0, r.stderr
    for _ in range(30):
        if log.exists() and log.read_text(encoding="utf-8").strip():
            break
        time.sleep(0.05)
    lines = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
    assert len(lines) == 1
    assert lines[0] == "-m tools.register_cxo --role project_head --session abcd1234 --host contabo --keep-spawned"


def test_refused_start_does_not_call_register_cxo(tmp_path: Path):
    repo, cli, log = _copy_repo(tmp_path)
    paseo_home = tmp_path / "paseo"
    paseo_home.mkdir()
    (paseo_home / "org-on").write_text("")
    # org-agy-ph-on missing -> refused
    env = {
        "PATH": os.environ["PATH"],
        "HOME": str(tmp_path),
        "ORG_PASEO_HOME": str(paseo_home),
        "ORG_PASEO_PH": "abcd1234",
        "CXO_ROLE": "project_head",
        "CXO_SESSION_ID": "abcd1234",
    }
    r = subprocess.run(
        ["bash", str(repo / "scripts" / "paseo" / "org-other.sh"), str(cli), "acp"],
        input="",
        capture_output=True,
        text=True,
        env=env,
        timeout=15,
    )
    assert r.returncode == 2
    assert not log.exists()
