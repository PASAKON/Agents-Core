"""Mac AGY resume handed from the ssh forced command to the GUI LaunchAgent."""
from __future__ import annotations

import json

import pytest

from tools import agy_resume_queue as q
from tools import send_to_agy

CONV = "1ec08f78-528c-484f-be60-038384d3be35"


def _job(**over):
    job = {"prompt": "hello", "box": "project_head-bl-autoqueue", "to_role": "project_head",
           "to_sid": "bl-autoqueue", "conversation_id": CONV, "model": "m", "mode": "x",
           "cwd": "/tmp", "add_dirs": None, "surface": "App", "app_data_dir": None}
    job.update(over)
    return job


def test_enqueue_then_drain_spawns_once(tmp_path):
    q.enqueue(_job(), queue_dir=tmp_path)
    calls = []
    res = q.drain(queue_dir=tmp_path, spawn=lambda prompt, **kw: calls.append((prompt, kw)) or 4242)
    assert res[0]["pid"] == 4242 and len(calls) == 1
    assert calls[0][0] == "hello" and calls[0][1]["conversation_id"] == CONV
    assert calls[0][1]["skip_permissions"] is True
    assert list(tmp_path.iterdir()) == []
    assert q.drain(queue_dir=tmp_path, spawn=lambda *a, **k: 1) == []


@pytest.mark.parametrize("bad", [
    {"conversation_id": "not-a-uuid"},
    {"box": "project_head-other"},
    {"surface": "Shell"},
])
def test_enqueue_refuses_bad_jobs(tmp_path, bad):
    with pytest.raises(ValueError):
        q.enqueue(_job(**bad), queue_dir=tmp_path)


def test_drain_moves_tampered_job_aside(tmp_path):
    (tmp_path / "1-x.json").write_text(json.dumps({**_job(), "agy_bin": "/bin/sh"}))
    res = q.drain(queue_dir=tmp_path, spawn=lambda *a, **k: pytest.fail("must not spawn"))
    assert "error" in res[0]
    assert (tmp_path / "1-x.bad").exists()


def test_agent_installed_only_on_darwin(tmp_path, monkeypatch):
    plist = tmp_path / "Library" / "LaunchAgents" / f"{q.LABEL}.plist"
    plist.parent.mkdir(parents=True)
    plist.write_text("x")
    monkeypatch.setattr(q.sys, "platform", "linux")
    assert q.agent_installed(tmp_path) is False
    monkeypatch.setattr(q.sys, "platform", "darwin")
    assert q.agent_installed(tmp_path) is True


def _letter():
    return {"to_role": "project_head", "to_session": "bl-autoqueue", "from_role": "cto",
            "from_session": "af348bcd", "from_host": "contabo", "body": "hi"}


def _rec():
    return {"conversation_id": CONV, "app_vs_cli": "App", "model": "m", "mode": "x", "cwd": "/tmp"}


def test_resume_under_ssh_queues_instead_of_spawning(tmp_path, monkeypatch):
    monkeypatch.setenv("SSH_CONNECTION", "1.2.3.4 1 5.6.7.8 22")
    monkeypatch.setattr(q, "agent_installed", lambda home=None: True)
    monkeypatch.setattr(q, "QUEUE_DIR", tmp_path)
    monkeypatch.setattr(send_to_agy.ph_brain, "select_model_chain", lambda m: [m])
    monkeypatch.setattr(send_to_agy, "_agy_turn_marker", lambda c, s: ())
    monkeypatch.setattr(send_to_agy, "_spawn_detached_local_agy",
                        lambda *a, **k: pytest.fail("must not spawn under sshd"))
    monkeypatch.setattr("time.sleep", lambda s: None)
    res = send_to_agy._resume_registered_agy(_letter(), _rec())
    assert res["queued"] is True and res["why"] == "queued_gui" and res["woke"] is False
    jobs = list(tmp_path.glob("*.json"))
    assert len(jobs) == 1 and json.loads(jobs[0].read_text())["box"] == "project_head-bl-autoqueue"


def test_resume_without_agent_spawns_directly(monkeypatch):
    monkeypatch.delenv("SSH_CONNECTION", raising=False)
    monkeypatch.setattr(send_to_agy.ph_brain, "select_model_chain", lambda m: [m])
    monkeypatch.setattr(send_to_agy, "_agy_turn_marker", lambda c, s: ())
    monkeypatch.setattr(send_to_agy, "_spawn_detached_local_agy", lambda *a, **k: 77)
    monkeypatch.setattr("time.sleep", lambda s: None)
    res = send_to_agy._resume_registered_agy(_letter(), _rec())
    assert res["pid"] == 77 and res["why"] == "room_idle"


def test_skip_permissions_flag_reaches_agy_argv(tmp_path, monkeypatch):
    seen = {}

    class P:
        pid = 9

    def fake_popen(cmd, **kw):
        seen["cmd"] = cmd
        return P()

    monkeypatch.setattr(send_to_agy.subprocess, "Popen", fake_popen)
    for flag in (False, True):
        send_to_agy._spawn_detached_local_agy(
            "p", box="project_head-x", to_role="project_head", to_sid="x",
            conversation_id=CONV, model="m", mode="accept-edits", cwd=str(tmp_path),
            sessions_dir=tmp_path, agy_bin="/bin/true", skip_permissions=flag)
        assert ("--dangerously-skip-permissions" in seen["cmd"]) is flag
