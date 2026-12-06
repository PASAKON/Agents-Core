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
