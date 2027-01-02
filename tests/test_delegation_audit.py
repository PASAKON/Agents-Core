"""Tests for #208 zero-prose delegation and spawn attempt audit log."""
from __future__ import annotations

import json
import stat
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from lib import delegation_audit as da
from tools import send_to_agy, send_to_cxo, spawn_ph
from tools.agent_transport import Identity


def _read_rows(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def test_record_attempt_allowlists_zero_prose_and_symlink_refusal(tmp_path: Path, monkeypatch) -> None:
    log_path = tmp_path / "patrol" / "delegation_attempts.jsonl"
    monkeypatch.setenv("ORG_DELEGATION_AUDIT_PATH", str(log_path))

    # Prose without closed ID returns None; prose containing closed ID extracts ONLY the ID token.
    assert da.extract_safe_task_id(None, "Secret customer details free text") is None
    assert da.extract_safe_task_id(None, "Urgent update for PM-20270102-007 please review") == "PM-20270102-007"
    assert da.extract_safe_task_id(None, "Follow up on #208 metrics") == "#208"
    assert da.extract_safe_task_id("PR#1495", "ignored subject") == "PR#1495"
    assert da.extract_safe_task_id("bad value with spaces", "O-20270102-0101-abcd text") == "O-20270102-0101-abcd"

    with pytest.raises(ValueError):
        da.validate_task_id("invalid space")

    ok = da.record_attempt(
        action="send_to_cxo",
        outcome="ok",
        reason_code="wake_succeeded",
        actor="cto-c93d9ff5",
        target="project_head-19240a71",
        host="contabo",
        task_id=da.extract_safe_task_id(None, "Secret prose about #208 revenue"),
        letter_id="20270102T080000Z-abc",
    )
    assert ok is True
    assert log_path.exists()
    mode = stat.S_IMODE(log_path.stat().st_mode)
    assert mode & 0o400
    rows = _read_rows(log_path)
    assert len(rows) == 1
    row = rows[0]
    assert list(row.keys()) == [
        "action", "actor", "host", "letter_id", "outcome", "reason_code", "target", "task_id", "ts_utc"
    ]
    assert row["task_id"] == "#208"
    assert "Secret" not in json.dumps(row)
    assert "revenue" not in json.dumps(row)

    # Closed allowlists reject unknown values.
    with pytest.raises(ValueError):
        da.record_attempt(action="unknown", outcome="ok", reason_code="none")
    with pytest.raises(ValueError):
        da.record_attempt(action="send_to_cxo", outcome="maybe", reason_code="none")
    with pytest.raises(ValueError):
        da.record_attempt(action="send_to_cxo", outcome="ok", reason_code="free_text")

    # Symlinked target file is refused fail-closed without writing through it.
    real_target = tmp_path / "real.jsonl"
    real_target.write_text("", encoding="utf-8")
    link_file = tmp_path / "link_dir" / "delegation_attempts.jsonl"
    link_file.parent.mkdir()
    link_file.symlink_to(real_target)
    assert da.record_attempt(action="send_to_cxo", outcome="ok", reason_code="none", path=link_file) is False
    assert real_target.read_text(encoding="utf-8") == ""

    # Symlinked parent directory is refused fail-closed via O_DIRECTORY | O_NOFOLLOW.
    real_dir = tmp_path / "real_dir"
    real_dir.mkdir()
    link_dir = tmp_path / "sym_dir"
    link_dir.symlink_to(real_dir)
    assert da.record_attempt(
        action="send_to_cxo", outcome="ok", reason_code="none", path=link_dir / "delegation_attempts.jsonl"
    ) is False
    assert not (real_dir / "delegation_attempts.jsonl").exists()


def test_send_to_cxo_audit_success_timeout_and_refusals(tmp_path: Path, monkeypatch) -> None:
    log_path = tmp_path / "delegation_attempts.jsonl"
    monkeypatch.setenv("ORG_DELEGATION_AUDIT_PATH", str(log_path))
    monkeypatch.setattr(send_to_cxo, "LOCKS_DIR", tmp_path / "locks")
    (tmp_path / "locks").mkdir()

    caller = Identity(kind="cxo", role="cto", session_id="c93d9ff5")
    monkeypatch.setenv("CXO_ROLE", "cto")
    monkeypatch.setenv("CXO_SESSION_ID", "c93d9ff5")
    monkeypatch.setattr(send_to_cxo, "current_identity", lambda: caller)
    monkeypatch.setattr(send_to_cxo, "authorize", lambda *a, **kw: None)
    monkeypatch.setattr(send_to_cxo, "_log_hop", lambda *a, **kw: None)
    monkeypatch.setattr(send_to_cxo, "_active_session_id", lambda role: "4da7cfa6" if role == "coo" else None)
    monkeypatch.setattr(send_to_cxo, "self_host", lambda: "contabo")

    fake_letter = tmp_path / "20270102T081000Z-cto-001.md"
    fake_letter.write_text("hi", encoding="utf-8")
    monkeypatch.setattr(send_to_cxo.mailbox, "send", lambda *a, **kw: fake_letter)

    # 1. Success wake
    monkeypatch.setattr(send_to_cxo, "wake_for_letter", lambda *a, **kw: send_to_cxo._set_last_wake_status("ok", ""))
    send_to_cxo.send("coo", "ping", subject="Check metrics", task_id="PM-20270102-007")

    # 2. Wake timeout -> wake_failed / wake_reload_timeout
    monkeypatch.setattr(
        send_to_cxo,
        "wake_for_letter",
        lambda *a, **kw: send_to_cxo._set_last_wake_status("failed", "paseo reload timeout after 25s"),
    )
    send_to_cxo.send("coo", "ping2", subject="No prose allowed", task_id="PM-20270102-008")

    # 3. Authorization refusal -> refused / unauthorized_hop_or_owner
    monkeypatch.setattr(
        send_to_cxo,
        "authorize",
        lambda *a, **kw: (_ for _ in ()).throw(PermissionError("hop not allowed for caller")),
    )
    with pytest.raises(PermissionError):
        send_to_cxo.send("coo", "blocked", task_id="PM-20270102-009")

    # 4. Shadow Tab refusal -> refused / no_shadow_tab
    monkeypatch.setattr(send_to_cxo, "authorize", lambda *a, **kw: None)
    ph_sid = "12345678"
    remote_rec = tmp_path / "locks" / f"project_head-{ph_sid}.remote"
    remote_rec.write_text("winbox\n", encoding="utf-8")
    monkeypatch.setattr(send_to_cxo, "_trusted_record", lambda _p: True)
    monkeypatch.setattr(send_to_cxo.mesh, "enabled", lambda: True)
    from tools import clevel_gate, paseo_ph
    monkeypatch.setattr(clevel_gate, "live_lock", lambda *a, **kw: None)
    monkeypatch.setattr(paseo_ph, "shadow_tab_send", lambda *a, **kw: None)
    monkeypatch.setattr(paseo_ph, "enabled", lambda: True)
    monkeypatch.setattr(paseo_ph, "_retry_agent_ls", lambda *a, **kw: [])
    with pytest.raises(PermissionError, match="Shadow Tab"):
        send_to_cxo.send(f"project_head-{ph_sid}", "order", task_id="O-20270102-0100-abcd")

    # 5. CLI rejects invalid --task-id with exit 1
    monkeypatch.setattr(sys, "argv", ["send_to_cxo", "--task-id", "bad id!", "coo", "msg"])
    assert send_to_cxo.main() == 1

    rows = _read_rows(log_path)
    assert [(r["action"], r["outcome"], r["reason_code"], r["task_id"]) for r in rows] == [
        ("send_to_cxo", "ok", "wake_succeeded", "PM-20270102-007"),
        ("send_to_cxo", "wake_failed", "wake_reload_timeout", "PM-20270102-008"),
        ("send_to_cxo", "refused", "unauthorized_hop_or_owner", "PM-20270102-009"),
        ("send_to_cxo", "refused", "no_shadow_tab", "O-20270102-0100-abcd"),
    ]
    assert rows[0]["letter_id"] == fake_letter.stem
    assert "No prose allowed" not in json.dumps(rows)


def test_send_to_agy_audit_task_id_and_target_not_found(tmp_path: Path, monkeypatch) -> None:
    log_path = tmp_path / "delegation_attempts.jsonl"
    monkeypatch.setenv("ORG_DELEGATION_AUDIT_PATH", str(log_path))

    # TargetNotFoundError -> refused / target_not_found
    monkeypatch.setattr(send_to_agy, "resolve_sender", lambda *a, **kw: ("cto-c93d9ff5", "cto", "c93d9ff5"))
    monkeypatch.setattr(send_to_agy, "current_host", lambda *a, **kw: "contabo")
    monkeypatch.setattr(
        send_to_agy,
        "resolve_target",
        lambda *a, **kw: (_ for _ in ()).throw(send_to_agy.TargetNotFoundError("not found")),
    )
    with pytest.raises(send_to_agy.TargetNotFoundError):
        send_to_agy.send("missing-box", "hello", task_id="#208")

    # Successful local send records task_id and returns it
    monkeypatch.setattr(
        send_to_agy,
        "resolve_target",
        lambda *a, **kw: {
            "box": "cto-agy-deadbeef",
            "conversation_id": "deadbeef-0000-0000-0000-000000000000",
            "host": "contabo",
            "app_vs_cli": "CLI",
        },
    )
    fake_letter = tmp_path / "20270102T081500Z-agy-001.md"
    fake_letter.write_text("hi", encoding="utf-8")
    monkeypatch.setattr(send_to_agy.mailbox, "send", lambda *a, **kw: fake_letter)
    monkeypatch.setattr(
        send_to_agy.agy_card_run,
        "register_session",
        lambda **kw: {"box": kw["box"], "conversation_id": kw["conversation_id"]},
    )
    monkeypatch.setattr(send_to_agy.agy_card_run, "session_path", lambda box, sessions_dir=None: tmp_path / f"{box}.json")
    monkeypatch.setattr(send_to_agy, "_log_cto_event", lambda *a, **kw: None)
    monkeypatch.setattr(send_to_agy, "_spawn_detached_local_agy", lambda *a, **kw: 4242)

    res = send_to_agy.send("cto-agy-deadbeef", "ping", from_box="cto-c93d9ff5", task_id="#208")
    assert res["ok"] is True and res["task_id"] == "#208"

    # CLI rejects invalid --task-id
    assert send_to_agy.main(["send", "cto-agy-deadbeef", "hi", "--task-id", "bad id"]) == 1

    rows = _read_rows(log_path)
    assert [(r["action"], r["outcome"], r["reason_code"], r["task_id"]) for r in rows] == [
        ("send_to_agy", "refused", "target_not_found", "#208"),
        ("send_to_agy", "ok", "wake_succeeded", "#208"),
    ]
    assert rows[1]["letter_id"] == fake_letter.stem


def test_spawn_ph_audit_refusals_and_dry_run_skips(tmp_path: Path, monkeypatch) -> None:
    log_path = tmp_path / "delegation_attempts.jsonl"
    monkeypatch.setenv("ORG_DELEGATION_AUDIT_PATH", str(log_path))

    # 1. dry_run=True writes 0 rows
    monkeypatch.setattr(spawn_ph, "_plan", lambda p, b, c=None: {"project": p, "session_id": "11112222"})
    monkeypatch.setattr(spawn_ph, "_caller", lambda: ("cto", "c93d9ff5"))
    monkeypatch.setattr(spawn_ph, "pick_ph_host", lambda p, h: SimpleNamespace(host="contabo", line="ok"))
    from lib import config as org_config
    monkeypatch.setattr(org_config, "self_host", lambda: "contabo")
    out = spawn_ph.spawn("DemoProj", dry_run=True, kind="loop", cadence=24, task_id="CO-42")
    assert out["dry_run"] is True
    assert _read_rows(log_path) == []

    # 2. Refused on host fill limit
    monkeypatch.setattr(
        spawn_ph,
        "pick_ph_host",
        lambda p, h: SimpleNamespace(host=None, line="all hosts over 90% fill limit"),
    )
    with pytest.raises(spawn_ph.Refused):
        spawn_ph.spawn("DemoProj", host="contabo", kind="loop", cadence=24, task_id="CO-42")

    # 3. Refused on duplicate project PH
    monkeypatch.setattr(spawn_ph, "pick_ph_host", lambda p, h: SimpleNamespace(host="contabo", line="ok"))
    monkeypatch.setattr(
        spawn_ph,
        "_plan",
        lambda p, b, c=None: (_ for _ in ()).throw(spawn_ph.Refused("project DemoProj already holds live #abcd1234")),
    )
    with pytest.raises(spawn_ph.Refused):
        spawn_ph.spawn("DemoProj", host="contabo", kind="loop", cadence=24, task_id="CO-43")

    # 4. Refused on ORG_PH_ROLES flag off
    monkeypatch.setattr(
        spawn_ph,
        "_plan",
        lambda p, b, c=None: (_ for _ in ()).throw(spawn_ph.Refused("ORG_PH_ROLES is not on")),
    )
    with pytest.raises(spawn_ph.Refused):
        spawn_ph.spawn("DemoProj", host="contabo", kind="loop", cadence=24, task_id="CO-44")

    rows = _read_rows(log_path)
    assert [(r["action"], r["outcome"], r["reason_code"], r["task_id"]) for r in rows] == [
        ("spawn_ph", "refused", "host_fill_limit", "CO-42"),
        ("spawn_ph", "refused", "duplicate_project_ph", "CO-43"),
        ("spawn_ph", "refused", "flag_off", "CO-44"),
    ]
