"""Compatibility tests for COS rename Set 3A (plain scripts, O-20261227-0235-6bba)."""
from __future__ import annotations

import importlib.util
import stat
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _load(name: str, rel: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / rel)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_python_script_shims_identity_and_main():
    old_h = _load("_coo_host_test", "scripts/lib/coo_host.py")
    new_h = sys.modules["scripts.lib.cos_host"]
    assert old_h.main is new_h.main
    assert old_h.ROUTE_FROM == new_h.ROUTE_FROM

    r_h = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "lib" / "coo_host.py")],
        capture_output=True, text=True, timeout=15,
    )
    assert r_h.returncode == 2
    assert "cos_host.py" in r_h.stderr

    old_g = _load("_coo_gate_check_test", "scripts/paseo/coo-gate-check.py")
    new_g = sys.modules["cos_gate_check"]
    assert old_g.problem is new_g.problem

    old_a = _load("_coo_agy_test", "scripts/paseo/coo-agy.py")
    new_a = sys.modules["cos_agy"]
    assert old_a.Filter is new_a.Filter
    assert old_a.Inbox is new_a.Inbox
    assert old_a.HISTORY == new_a.HISTORY


def test_cos_org_db_cred_prefers_cos_env_over_coo_env(tmp_path):
    cos_dir = tmp_path / "cos"
    coo_dir = tmp_path / "coo"
    cos_dir.mkdir()
    coo_dir.mkdir()
    dsn = "postgresql://org_coo:pw@127.0.0.1:5432/org"
    r = subprocess.run(
        ["bash", str(ROOT / "scripts" / "cos-org-db-cred.sh")],
        env={
            "PATH": "/usr/bin:/bin",
            "ORG_DB_URL": dsn,
            "COS_CRED_DIR": str(cos_dir),
            "COO_CRED_DIR": str(coo_dir),
            "COS_CRED_CHOWN": "0",
            "COO_CRED_CHOWN": "1",
        },
        capture_output=True, text=True, timeout=15,
    )
    assert r.returncode == 0, r.stderr
    assert (cos_dir / "org-db.url").read_text() == dsn
    assert stat.S_IMODE((cos_dir / "org-db.url").stat().st_mode) == 0o440
    assert not (coo_dir / "org-db.url").exists()


def test_cxo_mcp_config_accepts_cos_role_alias():
    cfg = _load("_cxo_mcp_config_b3_test", "scripts/lib/cxo_mcp_config.py")
    assert cfg.COS_ROLE == "cos"
    assert cfg.COO_ROLE == "coo"
    assert cfg.ROLE_SERVERS["cos"] == cfg.ROLE_SERVERS["coo"]
    assert cfg._cos_tool_names is cfg._coo_tool_names
    assert cfg._build("org", str(ROOT), "cos") == cfg._build("org", str(ROOT), "coo")
    assert cfg._allowed_for(["org"], str(ROOT), False, "cos") == cfg._allowed_for(["org"], str(ROOT), False, "coo")


def test_shell_wrappers_syntax_and_org_other_cos_refusal(tmp_path):
    for rel in (
        "scripts/cos-org-db-cred.sh",
        "scripts/coo-org-db-cred.sh",
        "scripts/spawn-cos.sh",
        "scripts/spawn-coo.sh",
        "scripts/paseo/cos.sh",
        "scripts/paseo/coo.sh",
        "scripts/paseo/org-claude.sh",
        "scripts/paseo/org-other.sh",
        "scripts/terminal-open.sh",
        "scripts/spawn-cxo.sh",
        "scripts/cxo-claude.sh",
        "scripts/cto-claude.sh",
        "scripts/spawn-cto.sh",
        "scripts/tab-title.sh",
    ):
        r = subprocess.run(["bash", "-n", str(ROOT / rel)], capture_output=True, text=True, timeout=15)
        assert r.returncode == 0, f"{rel}: {r.stderr}"

    r_cos = subprocess.run(
        ["bash", str(ROOT / "scripts" / "paseo" / "org-other.sh"), "codex"],
        env={"PATH": "/usr/bin:/bin", "HOME": str(tmp_path), "ORG_PASEO_COS": "1"},
        capture_output=True, text=True, timeout=15,
    )
    assert r_cos.returncode == 2
    assert "switched off for the COS" in r_cos.stderr
