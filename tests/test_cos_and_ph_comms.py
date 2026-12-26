"""Unit tests for O-20261226-2230-765f: COS display rename, Support folder, PH cross-CXO comms, and PH/worker report wake."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from lib import mailbox, session_names as sn  # noqa: E402
from tools import paseo_coo, paseo_names, send_to_cxo  # noqa: E402
from tools.agent_transport import Identity  # noqa: E402


def test_cos_display_name_and_back_compat_readers() -> None:
    expected = "\U0001F310 COS (\U0001F468\U0001F3FD\u200d\U0001F4BC: SomPong)"
    assert sn.clevel_name("coo", "SomPong", "contabo") == expected
    assert sn.clevel_name("cos", "SomPong", "contabo") == expected
    assert sn.clevel_identity(expected) == ("coo", "sompong")
    assert sn.clevel_identity("\U0001F310 COO (\U0001F468\U0001F3FD\u200d\U0001F4BC: SomPong)") == ("coo", "sompong")
    assert sn.parse_short("COS SomPong") == ("coo", "")
    assert sn.parse_short("COO SomPong") == ("coo", "")
    assert sn.parse_short(expected) == ("coo", "")
    assert sn.rule_problem(expected, "coo", "", "contabo", persona="SomPong") is None
    assert sn.rule_problem("\U0001F310 COO (\U0001F468\U0001F3FD\u200d\U0001F4BC: SomPong)", "coo", "", "contabo", persona="SomPong") is None
    assert sn.rule_problem("\U0001F310 COS SomPong", "coo", "", "contabo") is None
    assert sn.rule_problem("\U0001F310 COO SomPong", "coo", "", "contabo") is None


def test_resolve_target_role_accepts_cos_and_coo() -> None:
    assert send_to_cxo.resolve_target_role("cos") == "coo"
    assert send_to_cxo.resolve_target_role("COS") == "coo"
    assert send_to_cxo.resolve_target_role("coo") == "coo"
    assert send_to_cxo.resolve_target_role("COS (SomPong)") == "coo"
    assert send_to_cxo.resolve_target_role("COO (SomPong)") == "coo"


def test_ph_authorize_allows_any_cxo_and_blocks_spawn_and_other_ph(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(send_to_cxo, "LOCKS_DIR", tmp_path)
    (tmp_path / "project_head-42d94121.spawned_by").write_text("cxo:cto:c93d9ff5\n", encoding="utf-8")
    (tmp_path / "project_head-99887766.spawned_by").write_text("cxo:cmo:e785343f\n", encoding="utf-8")
    (tmp_path / "cto-active").write_text("c93d9ff5\n", encoding="utf-8")
    (tmp_path / "cmo-active").write_text("e785343f\n", encoding="utf-8")
    (tmp_path / "cfo-active").write_text("11223344\n", encoding="utf-8")
    (tmp_path / "cgo-active").write_text("55667788\n", encoding="utf-8")
    (tmp_path / "coo-active").write_text("aabbccdd\n", encoding="utf-8")

    ph = Identity("cxo", "project_head", "42d94121")
    for role, active in (
        ("cto", "c93d9ff5"),
        ("cmo", "e785343f"),
        ("cfo", "11223344"),
        ("cgo", "55667788"),
        ("coo", "aabbccdd"),
    ):
        send_to_cxo.authorize(ph, role, None, spawning=False)
        send_to_cxo.authorize(ph, role, active, spawning=False)

    # Refused: spawning a C-level, messaging a non-active C-level sid, messaging CEO, messaging another PH
    with pytest.raises(PermissionError, match="cannot start a session"):
        send_to_cxo.authorize(ph, "cfo", None, spawning=True)
    with pytest.raises(PermissionError, match="active"):
        send_to_cxo.authorize(ph, "cfo", "deadbeef", spawning=False)
    with pytest.raises(PermissionError):
        send_to_cxo.authorize(ph, "ceo", None, spawning=False)
    with pytest.raises(PermissionError, match="C-level sessions only"):
        send_to_cxo.authorize(ph, "project_head", "99887766", spawning=False)


def test_ph_and_worker_report_wakes_immediately_while_cxo_report_and_fyi_stay_quiet(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ORG_MAIL_ENVELOPE", "1")
    monkeypatch.setattr(send_to_cxo, "LOCKS_DIR", tmp_path)
    monkeypatch.setattr(mailbox, "INBOX_ROOT", tmp_path / "inbox")
    (tmp_path / "cto-active").write_text("c93d9ff5\n", encoding="utf-8")
    (tmp_path / "project_head-42d94121.spawned_by").write_text("cxo:cto:c93d9ff5\n", encoding="utf-8")

    wakes: list[tuple[str, str, str]] = []
    monkeypatch.setattr(send_to_cxo, "_attempt_wake", lambda r, s, l: wakes.append((r, s, l)) or True)
    monkeypatch.setattr(send_to_cxo, "_ph_owner_session", lambda _r: "c93d9ff5")
    monkeypatch.setattr(send_to_cxo, "_ph_remote_owner", lambda _r: None)
    monkeypatch.setattr(send_to_cxo, "_ph_recorded_owner", lambda _r: "c93d9ff5")

    # 1. PH sending --kind report -> MUST wake immediately and omit quiet note
    monkeypatch.setenv("CXO_ROLE", "project_head")
    monkeypatch.setenv("CXO_SESSION_ID", "42d94121")
    monkeypatch.setattr(send_to_cxo, "current_identity", lambda: Identity("cxo", "project_head", "42d94121"))
    out = send_to_cxo.send("cto", "PR #1183 ready", kind="report", subject="PR 1183")
    assert wakes == [("cto", "c93d9ff5", wakes[0][2])]
    assert "never wakes" not in out

    # 2. PH sending --kind fyi -> stays quiet (0 wake)
    wakes.clear()
    out_fyi = send_to_cxo.send("cto", "minor note", kind="fyi", subject="fyi note")
    assert wakes == []
    assert "never wakes" in out_fyi

    # 3. Worker sending --kind report -> MUST wake immediately (real workers use Identity kind="dev")
    monkeypatch.delenv("CXO_ROLE", raising=False)
    monkeypatch.delenv("CXO_SESSION_ID", raising=False)
    monkeypatch.setenv("WORKER_TASK_ID", "task-12345678")
    monkeypatch.setenv("WORKER_ROLE", "developer")
    monkeypatch.setattr(send_to_cxo, "_ph_owner_session", lambda _r: None)
    monkeypatch.setattr(send_to_cxo, "_ph_recorded_owner", lambda _r: None)
    worker = Identity("dev", "developer", "task-12345678")
    monkeypatch.setattr(send_to_cxo, "current_identity", lambda: worker)
    monkeypatch.setattr(send_to_cxo, "_owner_of", lambda _id: Identity("cxo", "cto", "c93d9ff5"))
    send_to_cxo.send("cto", "worker done", kind="report", subject="done")
    assert len(wakes) == 1

    # 4. Peer C-level sending --kind report -> STILL quiet (preserves test_mail_envelope_letters)
    wakes.clear()
    monkeypatch.delenv("WORKER_TASK_ID", raising=False)
    monkeypatch.delenv("WORKER_ROLE", raising=False)
    monkeypatch.setenv("CXO_ROLE", "cmo")
    monkeypatch.setenv("CXO_SESSION_ID", "e785343f")
    peer = Identity("cxo", "cmo", "e785343f")
    monkeypatch.setattr(send_to_cxo, "current_identity", lambda: peer)
    monkeypatch.setattr(send_to_cxo, "_owner_of", lambda _id: None)
    send_to_cxo.send("cto", "peer fyi report", kind="report", subject="peer report")
    assert wakes == []


def test_paseo_coo_support_link_and_rename_support(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    sompong = tmp_path / "SomPong"
    support = tmp_path / "Support"
    sompong.mkdir()
    monkeypatch.setattr(paseo_coo, "SOMPONG_DIR", sompong)
    monkeypatch.setattr(paseo_coo, "SUPPORT_LINK", support)
    assert paseo_coo.workspace_dir() == sompong

    support.symlink_to(sompong)
    assert paseo_coo.workspace_dir() == support

    monkeypatch.setattr(paseo_coo, "load", lambda: {"agent": "aaaa1111-2222-4000-8000-000000000001"})
    given: list[tuple[str, str]] = []
    monkeypatch.setattr(paseo_names, "give", lambda aid, title: given.append((aid, title)))
    msg = paseo_coo.rename_support()
    assert "COS" in msg
    assert given == [("aaaa1111-2222-4000-8000-000000000001", paseo_names.clevel("coo"))]

    r = subprocess.run(["bash", "-n", str(ROOT / "scripts/paseo/coo.sh")], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr


def test_paseo_clevel_projects_dir_and_home_folders(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace
    from tools import paseo_clevel, paseo_ph

    assert set(paseo_clevel.HOME_FOLDERS) == {"core", "support", "projects"}
    assert paseo_clevel.PROJECTS_DIR == Path("/opt/MoonieXHQ/Agents/Projects")

    missing = tmp_path / "missing-projects"
    monkeypatch.setattr(paseo_clevel, "PROJECTS_DIR", missing)
    assert paseo_clevel.projects_dir() == paseo_clevel.ROOT

    real_proj = tmp_path / "Projects"
    real_proj.mkdir()
    monkeypatch.setattr(paseo_clevel, "PROJECTS_DIR", real_proj)
    assert paseo_clevel.projects_dir() == real_proj

    calls: list[tuple[str, ...]] = []
    monkeypatch.setattr(paseo_names, "_rows", lambda _kind: [])

    def fake_run(*args: str, **_kw: Any) -> Any:
        calls.append(args)
        return SimpleNamespace(returncode=0, stdout='{"workspaceId":"ws-ph-1"}', stderr="")

    monkeypatch.setattr(paseo_ph, "_run", fake_run)
    ws_id = paseo_clevel.own_room("Dev#123 (CTO) - Proj", home_screen_ph=True)
    assert ws_id == "ws-ph-1"
    cmd = calls[0]
    assert cmd[cmd.index("--path") + 1] == str(real_proj)
