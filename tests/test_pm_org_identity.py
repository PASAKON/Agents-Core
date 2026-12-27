"""Tests for project_manager org identity, send_to_cxo routing, inbox wake, and denials."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from lib import mailbox
from lib.pm_registry import open_registry
from lib.roles import PM_ROLE
from tools import agent_transport, ask_run, mail_wake, pm_pipe, pm_watch, send_to_cxo
from tools.agent_transport import Identity

PM_SID = "955699f1"
FAKE_AGENT_ID = "11111111-2222-3333-4444-555555555555"


def _write_claim(locks_dir: Path, sid: str = PM_SID, aid: str = FAKE_AGENT_ID) -> Path:
    locks_dir.mkdir(parents=True, exist_ok=True)
    p = locks_dir / f"{PM_ROLE}-{sid}.paseo"
    p.write_text(f"{aid}\n", encoding="utf-8")
    return p


def _clear_identity_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for k in (
        "CXO_ROLE", "CXO_SESSION_ID", "CXO_SESSION",
        "CTO_SESSION_ID", "CTO_SESSION", "ORG_SESSION_ID",
        "ORG_PH_LANE", "ORG_PH_PROJECT", "ORG_PH_OWNER",
        "WORKER_TASK_ID", "WORKER_ROLE", "CLAUDECODE", "ORG_AS_CEO",
    ):
        monkeypatch.delenv(k, raising=False)


def test_pm_identity_valid_claim_is_own_kind_not_cxo_or_ph(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_identity_env(monkeypatch)
    locks = tmp_path / "locks"
    _write_claim(locks, PM_SID)
    monkeypatch.setattr(agent_transport, "LOCKS_DIR", locks)
    monkeypatch.setenv("CXO_ROLE", PM_ROLE)
    monkeypatch.setenv("CXO_SESSION_ID", PM_SID)

    ident = agent_transport.current_identity()
    assert ident == Identity("pm", PM_ROLE, PM_SID)
    assert ident.kind == "pm"
    assert ident.role == PM_ROLE
    assert ident.label() == f"{PM_ROLE}#{PM_SID}"
    assert agent_transport._resolve_sender_role() == f"{PM_ROLE}#{PM_SID}"


@pytest.mark.parametrize(
    "role,sid,setup",
    [
        (PM_ROLE, "", "none"),
        (PM_ROLE, "deadbeef", "none"),          # fake sid, no claim file
        (PM_ROLE, "../12345", "none"),          # path traversal shape
        (PM_ROLE, PM_SID, "empty"),             # empty claim file
        (PM_ROLE, PM_SID, "symlink"),           # symlinked claim refused
        ("project_manager_admin", PM_SID, "valid"),  # fake role
    ],
)
def test_pm_identity_refuses_fake_sid_fake_role_or_bad_claim(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    role: str,
    sid: str,
    setup: str,
) -> None:
    _clear_identity_env(monkeypatch)
    locks = tmp_path / "locks"
    locks.mkdir(parents=True, exist_ok=True)
    if setup == "valid":
        _write_claim(locks, PM_SID)
    elif setup == "empty":
        (locks / f"{PM_ROLE}-{PM_SID}.paseo").write_text("   \n", encoding="utf-8")
    elif setup == "symlink":
        target = tmp_path / "real.paseo"
        target.write_text(f"{FAKE_AGENT_ID}\n", encoding="utf-8")
        (locks / f"{PM_ROLE}-{PM_SID}.paseo").symlink_to(target)

    monkeypatch.setattr(agent_transport, "LOCKS_DIR", locks)
    monkeypatch.setenv("CXO_ROLE", role)
    if sid:
        monkeypatch.setenv("CXO_SESSION_ID", sid)

    with pytest.raises(PermissionError):
        agent_transport.current_identity()
    with pytest.raises(PermissionError):
        agent_transport._resolve_sender_role()


def test_pm_with_cto_session_id_and_no_claim_cannot_escalate_to_cto(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _clear_identity_env(monkeypatch)
    monkeypatch.setattr(agent_transport, "LOCKS_DIR", tmp_path / "locks")
    monkeypatch.setenv("CXO_ROLE", PM_ROLE)
    monkeypatch.setenv("CTO_SESSION_ID", "c93d9ff5")

    with pytest.raises(PermissionError):
        agent_transport.current_identity()


def test_pm_authorize_matrix_clevel_only_no_spawn_no_ceo_no_ph() -> None:
    pm = Identity("pm", PM_ROLE, PM_SID)
    for role in ("cto", "cmo", "coo", "cfo", "cgo"):
        send_to_cxo.authorize(pm, role, "aaaa1111", spawning=False)
        with pytest.raises(PermissionError):
            send_to_cxo.authorize(pm, role, "aaaa1111", spawning=True)

    for forbidden in ("ceo", "project_head", "developer", "project_manager"):
        with pytest.raises(PermissionError):
            send_to_cxo.authorize(pm, forbidden, "aaaa1111", spawning=False)


def test_pm_send_to_clevel_ignores_spoofed_from_and_enforces_pm_pipe_2_nudge_cap(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _clear_identity_env(monkeypatch)
    locks = tmp_path / "locks"
    inbox = tmp_path / "inbox"
    _write_claim(locks, PM_SID)
    (locks / "cto-active").write_text("c93d9ff5\n", encoding="utf-8")
    (locks / "coo-active").write_text("f00dbabe\n", encoding="utf-8")

    monkeypatch.setattr(agent_transport, "LOCKS_DIR", locks)
    monkeypatch.setattr(send_to_cxo, "LOCKS_DIR", locks)
    monkeypatch.setattr(mailbox, "INBOX_ROOT", inbox)
    monkeypatch.setattr(send_to_cxo, "_log_hop", lambda *a, **kw: None)
    monkeypatch.setattr(send_to_cxo, "wake_for_letter", lambda *a, **kw: True)
    monkeypatch.setattr(send_to_cxo, "_share_letter", lambda *a, **kw: None)
    monkeypatch.setenv("CXO_ROLE", PM_ROLE)
    monkeypatch.setenv("CXO_SESSION_ID", PM_SID)

    # Spoofed sender="CEO" must be ignored for PM.
    out = send_to_cxo.send("cto", "status ping", sender="CEO", kind="report", subject="Ping")
    assert f"[{PM_ROLE}#{PM_SID}]" in out
    assert "[CEO]" not in out
    cto_letters = mailbox.peek("cto", "c93d9ff5", root=inbox)
    assert len(cto_letters) == 1
    assert cto_letters[0]["from"] == {"role": PM_ROLE, "session_id": PM_SID}

    # pm_pipe nudge through real send_to_cxo.send: 2 nudges allowed, 3rd escalates to coo.
    db_path = tmp_path / "pm.db"
    reg = open_registry(db_path)
    task = reg.add_task(
        lane="cto",
        owner_session="cto-c93d9ff5",
        title="Check PR",
        order_example="check",
        actor="coo-f00dbabe",
    )
    reg.close()

    assert pm_pipe.main(["--db", str(db_path), "nudge", task["pm_id"], "--message", "nudge 1"]) == 0
    assert pm_pipe.main(["--db", str(db_path), "nudge", task["pm_id"], "--message", "nudge 2"]) == 0
    assert pm_pipe.main(["--db", str(db_path), "nudge", task["pm_id"], "--message", "nudge 3"]) == 0

    assert len(mailbox.peek("cto", "c93d9ff5", root=inbox)) == 3  # 1 ping + 2 nudges (NOT 3!)
    coo_letters = mailbox.peek("coo", "f00dbabe", root=inbox)
    assert len(coo_letters) == 1
    assert "stale_escalated" in coo_letters[0]["body"] or "PM Escalation" in coo_letters[0]["body"]


def test_letters_to_pm_deliver_to_inbox_and_wake(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_identity_env(monkeypatch)
    locks = tmp_path / "locks"
    inbox = tmp_path / "inbox"
    _write_claim(locks, PM_SID)
    (locks / "cto-active").write_text("c93d9ff5\n", encoding="utf-8")
    (locks / "project_head-abcd1234.spawned_by").write_text("cxo:cto:c93d9ff5\n", encoding="utf-8")

    woken: list[tuple[str, str, str]] = []
    monkeypatch.setattr(agent_transport, "LOCKS_DIR", locks)
    monkeypatch.setattr(send_to_cxo, "LOCKS_DIR", locks)
    monkeypatch.setattr(mailbox, "INBOX_ROOT", inbox)
    monkeypatch.setattr(send_to_cxo, "_log_hop", lambda *a, **kw: None)
    monkeypatch.setattr(
        send_to_cxo,
        "attempt_wake",
        lambda role, sid, label: (woken.append((role, sid, label)) or True),
    )
    monkeypatch.setattr(send_to_cxo, "_attempt_wake", send_to_cxo.attempt_wake)

    # 1. CTO sends to bare `project_manager`
    monkeypatch.setenv("CXO_ROLE", "cto")
    monkeypatch.setenv("CXO_SESSION_ID", "c93d9ff5")
    res1 = send_to_cxo.send("project_manager", "update please", kind="message", subject="PM check")
    assert f"queued to {PM_ROLE} #{PM_SID}" in res1

    # 2. Project Head replies to `project_manager-<sid>`
    monkeypatch.setenv("CXO_ROLE", "project_head")
    monkeypatch.setenv("CXO_SESSION_ID", "abcd1234")
    monkeypatch.setenv("ORG_PH_LANE", "cto")
    res2 = send_to_cxo.send(f"{PM_ROLE}-{PM_SID}", "done 50%", kind="report", subject="Progress")
    assert f"queued to {PM_ROLE} #{PM_SID}" in res2

    letters = mailbox.peek(PM_ROLE, PM_SID, root=inbox)
    assert len(letters) == 2
    assert len(woken) == 2
    assert all(w[0] == PM_ROLE and w[1] == PM_SID for w in woken)

    # 3. mail_wake also treats project_manager-<sid> as a valid wakeable session box
    woken.clear()
    mw_res = mail_wake._wake(f"{PM_ROLE}-{PM_SID}", "RUN-INBOX")
    assert mw_res["woke"] is True
    assert mw_res["reason"] == "woke"
    assert woken == [(PM_ROLE, PM_SID, "RUN-INBOX")]


def test_ask_run_refuses_project_manager_for_command_script_and_question() -> None:
    for kind in ("command", "script"):
        with pytest.raises(ask_run.Refused, match="project_manager"):
            ask_run.check_role_gate({"kind": kind, "requester": {"role": PM_ROLE, "session": PM_SID}})

    with pytest.raises(ask_run.Refused, match="question_needs_c_level"):
        ask_run.check_question_role_gate({"requester": {"role": PM_ROLE, "session": PM_SID}})


def test_pm_watch_sets_org_sid_and_session_env_for_pm_room(tmp_path: Path) -> None:
    calls: list[tuple[str, ...]] = []

    def fake_run(*args: str, timeout: float = 30) -> Any:
        calls.append(args)
        if args[:2] == ("agent", "ls"):
            return SimpleNamespace(
                returncode=0,
                stdout='[{"id": "cos-agent-1", "workspaceId": "ws-cos", "labels": {"org.role": "coo"}}]',
                stderr="",
            )
        return SimpleNamespace(
            returncode=0,
            stdout='{"agentId": "pm-agent-99"}',
            stderr="",
        )

    res = pm_watch.ensure_pm_shadow_tab(
        paseo_run=fake_run,
        coo_state_loader=lambda: {"agent": "cos-agent-1"},
        locks_dir=tmp_path / "locks",
        sid=PM_SID,
        dry_run=False,
    )
    assert res["action"] == "respawned"
    run_cmd = next(c for c in calls if c[0] == "run")
    assert f"CXO_ROLE={PM_ROLE}" in run_cmd
    assert f"CXO_SESSION_ID={PM_SID}" in run_cmd
    assert f"org.sid={PM_SID}" in run_cmd
    assert f"org.session_id={PM_SID}" in run_cmd

    claim_file = tmp_path / "locks" / f"{PM_ROLE}-{PM_SID}.paseo"
    meta_file = tmp_path / "locks" / f"{PM_ROLE}-{PM_SID}.meta.json"
    assert (claim_file.stat().st_mode & 0o777) == 0o644
    assert (meta_file.stat().st_mode & 0o777) == 0o600

    # Existing 0600 claim must be corrected to 0644 on next alive pass; meta stays 0600.
    import os
    os.chmod(claim_file, 0o600)
    assert (claim_file.stat().st_mode & 0o777) == 0o600

    def alive_run(*args: str, timeout: float = 30) -> Any:
        return SimpleNamespace(
            returncode=0,
            stdout=(
                '[{"id": "cos-agent-1", "workspaceId": "ws-cos", "labels": {"org.role": "coo"}},'
                ' {"id": "pm-agent-99", "workspaceId": "ws-cos", "labels": {"org.role": "project_manager"}}]'
            ),
            stderr="",
        )

    res2 = pm_watch.ensure_pm_shadow_tab(
        paseo_run=alive_run,
        coo_state_loader=lambda: {"agent": "cos-agent-1"},
        locks_dir=tmp_path / "locks",
        sid=PM_SID,
        dry_run=False,
    )
    assert res2["action"] == "alive"
    assert (claim_file.stat().st_mode & 0o777) == 0o644
    assert (meta_file.stat().st_mode & 0o777) == 0o600


def test_send_to_pm_reports_unreadable_claim_honestly(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_identity_env(monkeypatch)
    locks = tmp_path / "locks"
    claim = _write_claim(locks, PM_SID)
    monkeypatch.setattr(agent_transport, "LOCKS_DIR", locks)
    monkeypatch.setattr(send_to_cxo, "LOCKS_DIR", locks)
    monkeypatch.setenv("CXO_ROLE", "coo")
    monkeypatch.setenv("CXO_SESSION_ID", "f00dbabe")

    orig_read_text = Path.read_text

    def deny_read(self: Path, *a: Any, **kw: Any) -> str:
        if self == claim:
            raise PermissionError("Permission denied")
        return orig_read_text(self, *a, **kw)

    monkeypatch.setattr(Path, "read_text", deny_read)
    with pytest.raises(ValueError, match="unreadable"):
        send_to_cxo.send(PM_ROLE, "ping from cos")
