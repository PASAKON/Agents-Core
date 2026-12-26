"""Regression tests for instant Mac Desktop App `agentapi` wake + live `hub_*.json` auto-discovery."""
from __future__ import annotations

import json
import os
from pathlib import Path
import socket
from unittest.mock import Mock

import pytest

from lib import mailbox
from tools import agy_card_run, mail_wake, node_dispatch as nd, send_to_agy


UUID_BL = "1ec08f78-528c-484f-be60-038384d3be35"


def test_discover_live_app_hub_skips_dead_pids_and_finds_listening_hub(tmp_path: Path):
    ddir = tmp_path / "daemon"
    ddir.mkdir(parents=True)

    # Dead PID hub file
    (ddir / "hub_49749.json").write_text(
        json.dumps({"pid": 99999999, "httpPort": 49749, "csrfToken": "dead-token", "lsVersion": "2.35.2"}),
        encoding="utf-8",
    )

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as srv:
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        live_port = srv.getsockname()[1]

        (ddir / f"hub_{live_port}.json").write_text(
            json.dumps({"pid": os.getpid(), "httpPort": live_port, "csrfToken": "live-csrf-123", "lsVersion": "2.38.0"}),
            encoding="utf-8",
        )

        hub = agy_card_run.discover_live_app_hub(daemon_dir=ddir)
        assert hub is not None
        assert hub["ls_address"] == f"localhost:{live_port}"
        assert hub["csrf_token"] == "live-csrf-123"
        assert hub["ls_version"] == "2.38.0"


def test_resume_registered_agy_uses_instant_agentapi_over_ssh_without_spawning_cli(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    inbox_root = tmp_path / "inbox"
    sessions_dir = tmp_path / "agy-sessions"
    sessions_dir.mkdir(parents=True)
    monkeypatch.setattr(mailbox, "INBOX_ROOT", inbox_root)
    monkeypatch.setattr(agy_card_run, "AGY_SESSIONS_DIR", sessions_dir)
    monkeypatch.setenv("SSH_CONNECTION", "100.118.171.23 54321 100.64.2.37 22")

    box = "project_head-bl-autoqueue"
    rec = {
        "box": box,
        "role": "project_head",
        "session_id": "bl-autoqueue",
        "conversation_id": UUID_BL,
        "surface": "App",
        "ls_address": "localhost:57226",  # stale old port!
        "csrf_token": "old-csrf",
    }
    (sessions_dir / f"{box}.json").write_text(json.dumps(rec), encoding="utf-8")

    # Simulate _write_agy_letter having written the incoming letter into state/inbox/<box>/
    mailbox.send("project_head", "bl-autoqueue", "CMO urgent check", "cmo", "e785343f", root=inbox_root)

    monkeypatch.setattr(agy_card_run, "_is_ls_address_listening", lambda addr, **kw: False)
    monkeypatch.setattr(
        agy_card_run,
        "discover_live_app_hub",
        lambda **kw: {"ls_address": "localhost:57904", "csrf_token": "fresh-csrf-7019"},
    )
    api_mock = Mock(return_value={"ok": True, "returncode": 0, "response": "delivered"})
    monkeypatch.setattr(agy_card_run, "_call_agentapi_send_message", api_mock)
    cli_spawn_mock = Mock(side_effect=AssertionError("must NOT spawn headless agy CLI when App Hub is live"))
    monkeypatch.setattr(send_to_agy, "_spawn_detached_local_agy", cli_spawn_mock)

    out = send_to_agy._resume_registered_agy(
        {
            "to_role": "project_head",
            "to_session": "bl-autoqueue",
            "from_role": "cmo",
            "from_session": "e785343f",
            "from_host": "contabo",
            "body": "CMO urgent check",
        },
        rec,
    )

    assert out["woke"] is True
    assert out["method"] == "agentapi"
    assert out["ls_address"] == "localhost:57904"
    api_mock.assert_called_once()
    assert api_mock.call_args.kwargs["ls_address"] == "localhost:57904"
    assert api_mock.call_args.kwargs["csrf_token"] == "fresh-csrf-7019"

    # Unread letter in inbox was cleanly drained to read/
    unread = [p for p in (inbox_root / box).glob("*.json") if p.is_file()]
    assert unread == []

    # Session file on disk was self-healed with fresh ls_address + csrf_token
    saved = json.loads((sessions_dir / f"{box}.json").read_text(encoding="utf-8"))
    assert saved["ls_address"] == "localhost:57904"
    assert saved["csrf_token"] == "fresh-csrf-7019"


def test_node_dispatch_agy_record_matches_opted_in_conversation_across_box_aliases(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    sessions_dir = tmp_path / "agy-sessions"
    sessions_dir.mkdir(parents=True)
    monkeypatch.setattr(mail_wake, "AGY_SESSIONS_DIR", sessions_dir)
    monkeypatch.setattr(agy_card_run, "AGY_SESSIONS_DIR", sessions_dir)

    # Room registered under named PH box `project_head-bl-autoqueue.json`
    (sessions_dir / "project_head-bl-autoqueue.json").write_text(
        json.dumps({"box": "project_head-bl-autoqueue", "conversation_id": UUID_BL, "parked": False}),
        encoding="utf-8",
    )

    # Sender addresses it by `project_head-agy-1ec08f78` or `cto-agy-1ec08f78` -> resolves cleanly!
    rec = nd._agy_record("project_head-agy-1ec08f78", "agy-1ec08f78")
    assert rec["conversation_id"] == UUID_BL


def test_send_and_reply_stdout_include_explicit_wake_confirmation(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
):
    """Gap B: `send_to_agy.py send` and `reply` print `[woke=True · agentapi]` / `[woke=True]`."""
    monkeypatch.setattr(
        send_to_agy,
        "send",
        lambda *a, **k: {
            "ok": True,
            "woke": True,
            "method": "agentapi",
            "status": "woke",
            "box": "cto-agy-f22cf62a",
            "conversation_id": "f22cf62a-91b2-4e77-8a11-001122334455",
            "host": "mac",
            "app_vs_cli": "App",
            "from_box": "cto-af348bcd",
        },
    )
    assert send_to_agy.main(["send", "f22cf62a", "ping"]) == 0
    out_send = capsys.readouterr().out
    assert "[woke=True · agentapi]" in out_send

    monkeypatch.setattr(
        send_to_agy,
        "reply_to_claude",
        lambda *a, **k: {
            "ok": True,
            "from_box": "cto-agy-0ac2294e",
            "to_box": "cto-af348bcd",
            "host": "contabo",
            "wake": {"woke": True, "reason": "woke"},
        },
    )
    assert send_to_agy.main(["reply", "cto-fresh", "pong"]) == 0
    out_reply = capsys.readouterr().out
    assert "replied to cto-af348bcd on contabo [woke=True]" in out_reply


def test_clevel_fresh_reroutes_to_hub_active_sid_and_aligns_with_escalation_watch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    """Gap C + Contabo #2: `cto-fresh` resolves to live hub `af348bcd`, and escalation_watch matches replies."""
    from tools import escalation_watch as ew, send_to_cxo

    inbox = tmp_path / "inbox"
    locks = tmp_path / "locks"
    locks.mkdir(parents=True)
    (locks / "cto-active").write_text("af348bcd", encoding="utf-8")
    (locks / "cto-af348bcd.lock").write_text(str(os.getpid()), encoding="utf-8")

    monkeypatch.setattr(mailbox, "INBOX_ROOT", inbox)
    monkeypatch.delenv("ORG_MAIL_ENVELOPE", raising=False)
    monkeypatch.setattr(nd, "_is_windows", lambda: False)
    monkeypatch.setattr(send_to_cxo, "_active_session_id", lambda role: "af348bcd" if role == "cto" else None)
    monkeypatch.setattr(nd, "_clevel_session_live", lambda role, sid: (role, sid) == ("cto", "af348bcd"))
    monkeypatch.setattr(send_to_cxo, "attempt_wake", lambda role, sid, label: (role, sid) == ("cto", "af348bcd"))

    res = nd._write_clevel_letter(
        {"to_session": "fresh", "from_role": "project_head", "from_session": "b2ff34d1", "body": "blocker · help"},
        "cto",
    )
    assert res == {"to": "cto-af348bcd", "woke": True}
    assert len(mailbox.peek("cto", "af348bcd", root=inbox)) == 1

    monkeypatch.setattr(ew, "LOCKS_DIR", locks)
    monkeypatch.setattr(ew, "_has_lock", lambda box: box == "cto-af348bcd")
    meta = [
        {"from": "project_head-b2ff34d1", "to": "cto-fresh", "kind": "blocker", "t": 100.0},
        {"from": "cto-af348bcd", "to": "project_head-b2ff34d1", "kind": "answer", "t": 150.0},
    ]
    findings = ew.find([], meta, {}, {}, now=2000.0, live={"project_head-b2ff34d1"})
    assert findings == []


def test_send_to_cto_keyword_only_and_mailbox_role_swap_guard(tmp_path: Path):
    """Contabo #3: swapped `(to_role, to_sid)` or positional `send_to_cto.send` fails fast."""
    from tools import send_to_cto

    with pytest.raises(TypeError):
        send_to_cto.send("task-12345678", "done", "developer", "project_head", "b2ff34d1")  # type: ignore[misc]

    with pytest.raises(ValueError, match="not a role name"):
        send_to_cto.send("task-12345678", "done", role="developer", cto_id="project_head", owner_role="b2ff34d1")

    with pytest.raises(ValueError, match="invalid to_role"):
        mailbox.send("b2ff34d1", "project_head", "hello", "dev", "task-12345678", root=tmp_path)

    with pytest.raises(ValueError, match="invalid to_role"):
        mailbox.send("project_head-b2ff34d1", "fresh", "hello", "dev", "task-12345678", root=tmp_path)
