"""Tests for tools/ph_fresh.py. Paseo is faked."""
from __future__ import annotations

import json
import os
import subprocess
from datetime import datetime, timezone
from pathlib import Path

import pytest

from tools import paseo_ph, ph_fresh

PH = "project_head"
SID = "42d94121"
OLD = "11111111-2222-3333-4444-555555555555"
NEW = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
WS = "ws-cto-room"


class Fake:
    def __init__(self):
        self.calls: list[tuple[str, ...]] = []
        self.answers: dict[str, tuple[int, str, str] | None] = {}

    def __call__(self, *args, timeout=20):
        self.calls.append(args)
        key = args[0] if args[0] == "run" else f"{args[0]} {args[1]}"
        got = self.answers.get(key)
        if got is None and key in self.answers:
            return None
        if got is None:
            got = (0, "[]", "")
        return subprocess.CompletedProcess(args, *got)


@pytest.fixture
def env(tmp_path, monkeypatch):
    fake = Fake()
    monkeypatch.setattr(paseo_ph, "_run", fake)

    locks = tmp_path / "locks"
    locks.mkdir()
    (locks / f"{PH}-{SID}.paseo").write_text(OLD)
    (locks / f"{PH}-{SID}.project").write_text("CtoTools")
    (locks / f"{PH}-{SID}.spawned_by").write_text("clevel:cto:c93d9ff5")

    monkeypatch.setattr(paseo_ph, "LOCKS_DIR", locks)

    status = tmp_path / "docs" / "plans" / "ctotools-STATUS.md"
    status.parent.mkdir(parents=True)
    status.write_text("# status\n")
    now = datetime.now(timezone.utc).timestamp()
    os.utime(status, (now, now))

    prompt = tmp_path / "prompt.md"
    prompt.write_text("Continue job 2.")

    active_iso = datetime.fromtimestamp(now - 60, tz=timezone.utc).isoformat()
    fake.answers["agent inspect"] = (
        0,
        json.dumps({
            "Status": "idle",
            "Archived": False,
            "Provider": "antigravity",
            "Model": "gemini-helium",
            "Thinking": "medium",
            "Mode": "default",
            "workspaceId": WS,
            "UpdatedAt": active_iso,
        }),
        "",
    )
    fake.answers["agent ls"] = (
        0,
        json.dumps([
            {"id": OLD, "workspaceId": WS, "updatedAt": active_iso},
            {"id": "99999999-9999-9999-9999-999999999999", "workspaceId": WS},
        ]),
        "",
    )
    fake.answers["permit ls"] = (0, "[]", "")
    fake.answers["agent stop"] = (0, "", "")
    fake.answers["run"] = (0, json.dumps({"agentId": NEW}), "")
    fake.answers["agent update"] = (0, "", "")
    fake.answers["agent archive"] = (0, "", "")

    return fake, locks, tmp_path, status, prompt, now


def test_fresh_replaces_chat_in_same_workspace_and_attaches_rules(env):
    fake, locks, root, status, prompt, _ = env
    out = ph_fresh.fresh(SID, prompt, locks_dir=locks, root=root)

    assert out["old_agent"] == OLD
    assert out["new_agent"] == NEW
    assert out["workspace"] == WS
    assert (locks / f"{PH}-{SID}.paseo").read_text() == NEW

    run = next(c for c in fake.calls if c[0] == "run")
    assert run[run.index("--workspace") + 1] == WS
    assert run[run.index("--provider") + 1] == "antigravity"
    assert run[run.index("--model") + 1] == "gemini-helium"
    assert run[run.index("--thinking") + 1] == "medium"
    assert f"org.sid={SID}" in run
    assert "config/agy-settings-contabo.json" in run[-1]
    assert "Continue job 2." in run[-1]

    archive_calls = [c for c in fake.calls if c[:2] == ("agent", "archive")]
    assert len(archive_calls) == 1 and archive_calls[0][2] == OLD
    # Workspace is shared with another chat, so it must NOT be archived or renamed.
    assert not any(c[:2] == ("workspace", "archive") for c in fake.calls)
    assert not any(c[:2] == ("workspace", "rename") for c in fake.calls)


def test_refuses_when_running(env):
    fake, locks, root, _, prompt, _ = env
    info = json.loads(fake.answers["agent inspect"][1])
    info["Status"] = "running"
    fake.answers["agent inspect"] = (0, json.dumps(info), "")

    with pytest.raises(ph_fresh.Refused, match="not idle"):
        ph_fresh.fresh(SID, prompt, locks_dir=locks, root=root)
    assert not any(c[0] == "run" for c in fake.calls)
    assert (locks / f"{PH}-{SID}.paseo").read_text() == OLD


def test_refuses_when_pending_permission_on_agent(env):
    fake, locks, root, _, prompt, _ = env
    info = json.loads(fake.answers["agent inspect"][1])
    info["pendingPermissions"] = [{"id": "perm-1"}]
    fake.answers["agent inspect"] = (0, json.dumps(info), "")

    with pytest.raises(ph_fresh.Refused, match="pending permission"):
        ph_fresh.fresh(SID, prompt, locks_dir=locks, root=root)
    assert not any(c[0] == "run" for c in fake.calls)


def test_refuses_when_pending_permission_in_permit_ls(env):
    fake, locks, root, _, prompt, _ = env
    fake.answers["permit ls"] = (0, json.dumps([{"id": "req-1", "agentId": OLD}]), "")

    with pytest.raises(ph_fresh.Refused, match="pending permission"):
        ph_fresh.fresh(SID, prompt, locks_dir=locks, root=root)
    assert not any(c[0] == "run" for c in fake.calls)


def test_refuses_when_status_missing(env):
    fake, locks, root, status, prompt, _ = env
    status.unlink()

    with pytest.raises(ph_fresh.Refused, match="no STATUS file"):
        ph_fresh.fresh(SID, prompt, locks_dir=locks, root=root)
    assert not any(c[0] == "run" for c in fake.calls)


def test_status_age_tolerance_both_sides(env):
    fake, locks, root, status, prompt, now = env
    # 14 minutes older than last_active (last_active is now - 60) -> allowed
    last_active = now - 60
    os.utime(status, (last_active - 14 * 60, last_active - 14 * 60))
    out = ph_fresh.fresh(SID, prompt, locks_dir=locks, root=root)
    assert out["new_agent"] == NEW

    # Reset claim for second check: 16 minutes older -> refused
    (locks / f"{PH}-{SID}.paseo").write_text(OLD)
    fake.calls.clear()
    os.utime(status, (last_active - 16 * 60, last_active - 16 * 60))
    with pytest.raises(ph_fresh.Refused, match="older than 15m"):
        ph_fresh.fresh(SID, prompt, locks_dir=locks, root=root)
    assert not any(c[0] == "run" for c in fake.calls)


def test_refuses_when_permit_ls_fails(env):
    fake, locks, root, _, prompt, _ = env
    fake.answers["permit ls"] = None

    with pytest.raises(ph_fresh.Refused, match="permit ls failed"):
        ph_fresh.fresh(SID, prompt, locks_dir=locks, root=root)
    assert not any(c[0] == "run" for c in fake.calls)
    assert (locks / f"{PH}-{SID}.paseo").read_text() == OLD


def test_launch_failure_with_single_new_agent_adopts_it(env):
    fake, locks, root, _, prompt, _ = env
    fake.answers["run"] = (1, "", "boom")
    fake.answers["agent ls"] = (
        0,
        json.dumps([
            {"id": OLD, "workspaceId": WS},
            {"id": NEW, "workspaceId": WS},
        ]),
        "",
    )

    out = ph_fresh.fresh(SID, prompt, locks_dir=locks, root=root)
    assert out["new_agent"] == NEW
    assert (locks / f"{PH}-{SID}.paseo").read_text() == NEW
    archive_calls = [c for c in fake.calls if c[:2] == ("agent", "archive")]
    assert len(archive_calls) == 1 and archive_calls[0][2] == OLD


def test_launch_failure_with_multiple_new_agents_refuses_and_names_ids(env):
    fake, locks, root, _, prompt, _ = env
    extra = "bbbbbbbb-cccc-dddd-eeee-ffffffffffff"
    fake.answers["run"] = (1, "", "boom")
    fake.answers["agent ls"] = (
        0,
        json.dumps([
            {"id": OLD, "workspaceId": WS},
            {"id": NEW, "workspaceId": WS},
            {"id": extra, "workspaceId": WS},
        ]),
        "",
    )

    with pytest.raises(ph_fresh.Refused) as exc_info:
        ph_fresh.fresh(SID, prompt, locks_dir=locks, root=root)
    assert NEW in str(exc_info.value) and extra in str(exc_info.value)
    assert (locks / f"{PH}-{SID}.paseo").read_text() == OLD
    assert not any(c[:2] == ("agent", "archive") for c in fake.calls)


def test_launch_failure_when_agent_ls_fails_refuses_and_archives_nothing(env):
    fake, locks, root, _, prompt, _ = env
    # First agent ls (for workspace lookup) succeeds via inspect; use monkeypatch for _find_by_label failing
    fake.answers["run"] = None
    orig_call = fake.__call__

    def call_with_label_fail(*args, timeout=20):
        if "--label" in args:
            return None
        return orig_call(*args, timeout=timeout)

    fake.answers["agent ls"] = (0, json.dumps([{"id": OLD, "workspaceId": WS}]), "")
    import tools.paseo_ph as p
    orig_run = p._run
    p._run = call_with_label_fail
    try:
        with pytest.raises(ph_fresh.Refused, match="cannot list agents|claim restored"):
            ph_fresh.fresh(SID, prompt, locks_dir=locks, root=root)
    finally:
        p._run = orig_run
    assert (locks / f"{PH}-{SID}.paseo").read_text() == OLD
    assert not any(c[:2] == ("agent", "archive") for c in fake.calls)


def test_refuses_when_workspace_unknown(env):
    fake, locks, root, _, prompt, _ = env
    info = json.loads(fake.answers["agent inspect"][1])
    info.pop("workspaceId")
    fake.answers["agent inspect"] = (0, json.dumps(info), "")
    fake.answers["agent ls"] = (0, json.dumps([{"id": OLD}]), "")

    with pytest.raises(ph_fresh.Refused, match="workspace"):
        ph_fresh.fresh(SID, prompt, locks_dir=locks, root=root)
    assert not any(c[0] == "run" for c in fake.calls)


def test_launch_failure_restores_claim_and_keeps_old_chat(env):
    fake, locks, root, _, prompt, _ = env
    fake.answers["run"] = (1, "", "boom")
    fake.answers["agent ls"] = (
        0,
        json.dumps([{"id": OLD, "workspaceId": WS}]),
        "",
    )

    with pytest.raises(ph_fresh.Refused, match="claim restored"):
        ph_fresh.fresh(SID, prompt, locks_dir=locks, root=root)
    assert (locks / f"{PH}-{SID}.paseo").read_text() == OLD
    assert not any(c[:2] == ("agent", "archive") for c in fake.calls)


def test_launch_unknown_restores_claim_and_keeps_old_chat(env):
    fake, locks, root, _, prompt, _ = env
    fake.answers["run"] = None
    fake.answers["agent ls"] = (
        0,
        json.dumps([{"id": OLD, "workspaceId": WS}]),
        "",
    )

    with pytest.raises(ph_fresh.Refused, match="claim restored"):
        ph_fresh.fresh(SID, prompt, locks_dir=locks, root=root)
    assert (locks / f"{PH}-{SID}.paseo").read_text() == OLD
    assert not any(c[:2] == ("agent", "archive") for c in fake.calls)


def test_refuses_without_paseo_claim(env):
    fake, locks, root, _, prompt, _ = env
    (locks / f"{PH}-{SID}.paseo").unlink()

    with pytest.raises(ph_fresh.Refused, match="no Paseo claim"):
        ph_fresh.fresh(SID, prompt, locks_dir=locks, root=root)
    assert fake.calls == []
