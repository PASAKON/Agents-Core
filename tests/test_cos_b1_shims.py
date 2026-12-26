"""Compatibility tests for COS rename Set 1 (lib + runners, O-20261227-0235-6bba)."""
from __future__ import annotations

import importlib
import importlib.util
import subprocess
import sys
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]


def test_lib_and_runner_shims_identity_and_aliases():
    import lib.coo_policy as old_pol
    import lib.cos_policy as new_pol
    assert old_pol is new_pol
    assert old_pol.COO_ROLE == new_pol.COS_ROLE == "coo"
    assert old_pol.COO_WORKER_ROLES == new_pol.COS_WORKER_ROLES
    assert old_pol.COO_LETTER_ROLES == new_pol.COS_LETTER_ROLES
    assert old_pol.CooRoleRefused is new_pol.CosRoleRefused
    assert old_pol.CooRespawnRefused is new_pol.CosRespawnRefused
    assert old_pol.CooLetterRefused is new_pol.CosLetterRefused

    for old_name, new_name in (
        ("runners.coo_dispatch", "runners.cos_dispatch"),
        ("runners.coo_gate", "runners.cos_gate"),
        ("runners.coo_mcp_server", "runners.cos_mcp_server"),
        ("runners.coo_worker", "runners.cos_worker"),
    ):
        old_mod = importlib.import_module(old_name)
        new_mod = importlib.import_module(new_name)
        assert old_mod is new_mod

    import runners.cos_dispatch as cos_d
    assert cos_d._as_coo_sender is cos_d._as_cos_sender
    assert cos_d.COO_LETTER_NOTICE == cos_d.COS_LETTER_NOTICE

    import runners.cos_gate as cos_g
    assert cos_g._coo_session is cos_g._cos_session
    assert cos_g._coo_task is cos_g._cos_task
    assert cos_g.COO_SESSION_ID is cos_g.COS_SESSION_ID
    assert cos_g.COO_TAKEN_BY is cos_g.COS_TAKEN_BY


def test_mock_patch_on_old_shim_reaches_new_module():
    import runners.cos_gate as cos_g
    sentinel = object()
    with mock.patch("runners.coo_gate.db.get_conn", sentinel):
        assert cos_g.db.get_conn is sentinel


def test_spec_from_file_location_on_coo_mcp_server_exposes_tool_names():
    path = ROOT / "runners" / "coo_mcp_server.py"
    spec = importlib.util.spec_from_file_location("_coo_mcp_server_names_test", path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert "send_to_clevel" in mod.TOOL_NAMES and "create_task" in mod.TOOL_NAMES


def test_runner_shims_execute_as_main_from_old_paths():
    # systemd units still launch the old runner paths directly as __main__.
    r_gate = subprocess.run(
        [sys.executable, str(ROOT / "runners" / "coo_gate.py")],
        capture_output=True, text=True, env={"PATH": "/usr/bin:/bin"}, timeout=15,
    )
    assert r_gate.returncode != 0
    gate_out = r_gate.stderr + r_gate.stdout
    assert "ORG_DB_URL" in gate_out or "runs as root" in gate_out

    r_disp = subprocess.run(
        [sys.executable, str(ROOT / "runners" / "coo_dispatch.py")],
        capture_output=True, text=True, env={"PATH": "/usr/bin:/bin"}, timeout=15,
    )
    assert r_disp.returncode != 0
    disp_out = r_disp.stderr + r_disp.stdout
    assert "ORG_DB_URL" in disp_out or "runs as root" in disp_out

    r_mcp = subprocess.run(
        [sys.executable, str(ROOT / "runners" / "coo_mcp_server.py"), "--cli", "invalid_op"],
        capture_output=True, text=True, env={"PATH": "/usr/bin:/bin"}, timeout=15,
    )
    assert r_mcp.returncode == 2
    assert "usage: --cli" in r_mcp.stderr


def test_env_vars_read_new_then_old(monkeypatch):
    import runners.cos_dispatch as cos_d
    import runners.cos_gate as cos_g
    import runners.cos_mcp_server as cos_m

    assert cos_g.project({"COS_GATE_PROJECT": "newp", "COO_GATE_PROJECT": "oldp"}) == "newp"
    assert cos_g.project({"COO_GATE_PROJECT": "oldp"}) == "oldp"
    assert cos_g.allowed_uids({"COS_GATE_ALLOWED_UIDS": "10", "COO_GATE_ALLOWED_UIDS": "20"}) == frozenset({0, 10})
    assert cos_g.allowed_uids({"COO_GATE_ALLOWED_UIDS": "20"}) == frozenset({0, 20})

    assert cos_d.root_roles_on({"COS_DISPATCH_ROOT_ROLES": "0", "COO_DISPATCH_ROOT_ROLES": "1"}) is False
    assert cos_d.root_roles_on({"COS_DISPATCH_ROOT_ROLES": "1"}) is True
    assert cos_d.root_roles_on({"COO_DISPATCH_ROOT_ROLES": "1"}) is True

    monkeypatch.delenv("CXO_SESSION_ID", raising=False)
    monkeypatch.setenv("COS_SESSION_ID", "cos12345")
    monkeypatch.setenv("COO_SESSION_ID", "coo99999")
    assert cos_m.session_id() == "cos12345"
    monkeypatch.delenv("COS_SESSION_ID", raising=False)
    assert cos_m.session_id() == "coo99999"


def test_care_lib_aliases_work():
    from lib.care import spend_handoff
    from lib.care.browser_sender import BrowserSender
    from lib.care.sender import CareSender

    assert spend_handoff._default_send_coo_blocker is spend_handoff._default_send_cos_blocker

    got_cos, got_coo = [], []
    s1 = CareSender(None, None, "tok", None, alert_cos=got_cos.append)
    s1.alert_cos("hi")
    assert got_cos == ["hi"]
    s2 = CareSender(None, None, "tok", None, alert_coo=got_coo.append)
    s2.alert_coo("old")
    assert got_coo == ["old"]

    b_cos, b_coo = [], []
    bs1 = BrowserSender(None, None, alert_cos=b_cos.append)
    bs1.alert_cos("hi")
    assert b_cos == ["hi"]
    bs2 = BrowserSender(None, None, alert_coo=b_coo.append)
    bs2.alert_coo("old")
    assert b_coo == ["old"]
