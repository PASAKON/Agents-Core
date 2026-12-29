"""Subprocess-level tests for scripts/hook-inbox.py resolving ORG_ROOT
(GH #154, fix for task-3009a00d's undrained letter).

scripts/test_mailbox.py already covers hook-inbox.py in-process (import +
monkeypatch, same interpreter, same sys.path). That style can prove the
ORG_ROOT branch exists but can NEVER reproduce the actual bug: an in-process
import always resolves `Path(__file__)` against the one lib/mailbox.py
already on sys.path, so the worktree-vs-hub confusion never happens there.

These tests instead SPAWN `python3 scripts/hook-inbox.py` with cwd pointed
at a throwaway directory that carries its OWN copy of hook-inbox.py + lib/
(the same shape `${CLAUDE_PROJECT_DIR}/scripts/hook-inbox.py` produces for a
real DEV worktree) so `Path(__file__).resolve().parent.parent` inside that
subprocess genuinely resolves to the fake worktree, not this checkout.

Run standalone:   python scripts/test_hook_inbox.py
Or under pytest:  pytest scripts/test_hook_inbox.py
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent

_ENV_STRIP = (
    "ORG_ROOT", "WORKER_TASK_ID", "WORKER_ROLE",
    "CXO_ROLE", "CXO_SESSION_ID", "CTO_SESSION_ID",
    # the hook skips its publisher start under pytest; each test says so itself
    "PYTEST_CURRENT_TEST", "ORG_LIVE_SESSIONS",
)


def _make_fake_worktree(tmp_path: Path) -> Path:
    """<tmp>/worktree/{scripts/hook-inbox.py, lib/{__init__.py, mailbox.py}}
    -- self-contained, same shape a real DEV worktree has. No state/ of its
    own, matching the real bug report (task-3009a00d's worktree had none)."""
    wt = tmp_path / "worktree"
    (wt / "scripts").mkdir(parents=True)
    (wt / "lib").mkdir(parents=True)
    shutil.copy(REPO_ROOT / "scripts" / "hook-inbox.py",
                wt / "scripts" / "hook-inbox.py")
    shutil.copy(REPO_ROOT / "lib" / "__init__.py", wt / "lib" / "__init__.py")
    shutil.copy(REPO_ROOT / "lib" / "mailbox.py", wt / "lib" / "mailbox.py")
    return wt


def _letter(body: str) -> str:
    return json.dumps({
        "from": {"role": "cto", "session_id": "abc"},
        "to": {"role": "developer", "session_id": "task-x"},
        "chain": ["cto:abc"],
        "sent_at": "2026-01-01T00:00:00Z",
        "body": body,
    })


def _run_hook(wt: Path, env_extra: dict, payload: str = "{}") -> subprocess.CompletedProcess:
    env = {k: v for k, v in os.environ.items() if k not in _ENV_STRIP}
    env.update(env_extra)
    return subprocess.run(
        [sys.executable, str(wt / "scripts" / "hook-inbox.py")],
        cwd=str(wt), input=payload, capture_output=True, text=True,
        env=env, timeout=15,
    )


def test_org_root_set_drains_the_hub_box(tmp_path: Path):
    """ORG_ROOT pointed at a fake hub -> the hook, run from the fake
    worktree, still finds and drains the hub's letter (the fix)."""
    wt = _make_fake_worktree(tmp_path)
    hub = tmp_path / "hub"
    box = hub / "state" / "inbox" / "developer-task-x"
    box.mkdir(parents=True)
    (box / "20260101T000000000000Z-cto-abc.json").write_text(
        _letter("ทดสอบ ORG_ROOT drains the hub box"), encoding="utf-8")

    result = _run_hook(wt, {
        "ORG_ROOT": str(hub),
        "WORKER_TASK_ID": "task-x",
        "WORKER_ROLE": "developer",
    })

    assert result.returncode == 0, result.stderr
    assert "ทดสอบ ORG_ROOT drains the hub box" in result.stdout
    assert list(box.glob("*.json")) == []           # drained -- exactly once
    assert not (wt / "state").exists()               # never touched the worktree


def test_without_org_root_nothing_drains(tmp_path: Path):
    """Same setup, ORG_ROOT simply absent -- the hook falls back to
    __file__, which resolves inside the fake WORKTREE (no state/ there), so
    the hub's letter is never seen and never drained. This documents
    today's pre-ORG_ROOT behaviour explicitly rather than leaving it an
    assumption: the fallback is exercised, not just declared."""
    wt = _make_fake_worktree(tmp_path)
    hub = tmp_path / "hub"
    box = hub / "state" / "inbox" / "developer-task-x"
    box.mkdir(parents=True)
    letter = box / "20260101T000000000000Z-cto-abc.json"
    letter.write_text(_letter("should never surface without ORG_ROOT"),
                       encoding="utf-8")

    result = _run_hook(wt, {
        "WORKER_TASK_ID": "task-x",
        "WORKER_ROLE": "developer",
    })

    assert result.returncode == 0, result.stderr
    assert "should never surface without ORG_ROOT" not in result.stdout
    assert letter.exists()                            # never drained


# ---------------------------------------------------------------------------
# live-sessions publisher start (task-9c563bea)
#
# The fake worktree gets a STUB tools/live_sessions.py that only records the
# call: the real ensure_publisher would spawn a process. What is proved here is
# when the hook calls it and that nothing it does can reach the prompt.
# ---------------------------------------------------------------------------

_STUB = """\
import os
from pathlib import Path


def ensure_publisher():
    Path(os.environ["LS_MARKER"]).write_text("called")
    if os.environ.get("LS_RAISE"):
        raise RuntimeError("boom")
    print("the stub prints, the hook must not")
    return True
"""


def _with_publisher_stub(tmp_path: Path) -> tuple[Path, Path]:
    wt = _make_fake_worktree(tmp_path)
    (wt / "tools").mkdir()
    (wt / "tools" / "__init__.py").write_text("", encoding="utf-8")
    (wt / "tools" / "live_sessions.py").write_text(_STUB, encoding="utf-8")
    return wt, tmp_path / "marker"


def _c_level(marker: Path, **extra) -> dict:
    return {"CXO_ROLE": "cmo", "CXO_SESSION_ID": "c1f1dd67", "LS_MARKER": str(marker), **extra}


def test_a_c_level_prompt_starts_the_publisher_even_with_an_empty_box(tmp_path: Path):
    wt, marker = _with_publisher_stub(tmp_path)
    result = _run_hook(wt, _c_level(marker, ORG_ROOT=str(tmp_path / "hub")))
    assert result.returncode == 0, result.stderr
    assert marker.read_text() == "called"
    assert result.stdout == ""          # nothing printed, the stub's print included


def test_a_c_level_without_a_session_id_still_starts_it(tmp_path: Path):
    wt, marker = _with_publisher_stub(tmp_path)
    result = _run_hook(wt, {"CXO_ROLE": "cto", "LS_MARKER": str(marker)})
    assert result.returncode == 0 and result.stdout == ""
    assert marker.exists()


def test_a_worker_prompt_never_starts_it(tmp_path: Path):
    wt, marker = _with_publisher_stub(tmp_path)
    for env in ({"WORKER_TASK_ID": "task-x", "WORKER_ROLE": "developer"},
                {"WORKER_TASK_ID": "task-x", "CXO_ROLE": "developer", "CXO_SESSION_ID": "s"}):
        result = _run_hook(wt, {**env, "LS_MARKER": str(marker), "ORG_ROOT": str(tmp_path / "hub")})
        assert result.returncode == 0, result.stderr
        assert not marker.exists(), env


def test_a_bare_shell_never_starts_it(tmp_path: Path):
    wt, marker = _with_publisher_stub(tmp_path)
    result = _run_hook(wt, {"LS_MARKER": str(marker)})
    assert result.returncode == 0 and result.stdout == ""
    assert not marker.exists()


def test_a_test_run_never_starts_it(tmp_path: Path):
    """scripts/test_mailbox.py calls main() with CXO_ROLE set."""
    wt, marker = _with_publisher_stub(tmp_path)
    result = _run_hook(wt, _c_level(marker, PYTEST_CURRENT_TEST="x::y (call)"))
    assert result.returncode == 0
    assert not marker.exists()


def test_a_raising_publisher_start_costs_the_prompt_nothing(tmp_path: Path):
    """The start raises, yet the hook returns 0, prints nothing of it, and still
    drains and prints the letter."""
    wt, marker = _with_publisher_stub(tmp_path)
    hub = tmp_path / "hub"
    box = hub / "state" / "inbox" / "cmo-c1f1dd67"
    box.mkdir(parents=True)
    (box / "20260101T000000000000Z-cto-abc.json").write_text(
        _letter("letter after a raising start"), encoding="utf-8")
    result = _run_hook(wt, _c_level(marker, LS_RAISE="1", ORG_ROOT=str(hub)))
    assert result.returncode == 0, result.stderr
    assert marker.exists()
    assert "letter after a raising start" in result.stdout
    assert "boom" not in result.stdout + result.stderr
    assert "the stub prints" not in result.stdout


def test_a_missing_module_costs_the_prompt_nothing(tmp_path: Path):
    """A host that has not pulled tools/live_sessions.py yet."""
    wt = _make_fake_worktree(tmp_path)
    result = _run_hook(wt, {"CXO_ROLE": "cmo", "CXO_SESSION_ID": "c1f1dd67",
                            "ORG_ROOT": str(tmp_path / "hub")})
    assert result.returncode == 0 and result.stdout == "" and result.stderr == ""


def test_subagent_explicit_markers_never_drain_parent_mailbox(tmp_path: Path):
    wt = _make_fake_worktree(tmp_path)
    hub = tmp_path / "hub"
    box = hub / "state" / "inbox" / "project_head-19240a71"
    box.mkdir(parents=True)
    letter = box / "20261229T161000000000Z-cto-c93d9ff5.json"
    letter.write_text(_letter("parent order"), encoding="utf-8")

    env = {"ORG_ROOT": str(hub), "CXO_ROLE": "project_head", "CXO_SESSION_ID": "19240a71"}
    for payload in (
        {"conversationId": "sub-1", "parentConversationId": "parent-1"},
        {"conversationId": "sub-2", "isSubagent": True},
        {"agent_id": "sub-3"},
    ):
        res = _run_hook(wt, env, payload=json.dumps(payload))
        assert res.returncode == 0
        assert "parent order" not in res.stdout
        assert letter.exists()

    res_env = _run_hook(wt, {**env, "AGY_SUBAGENT": "1"})
    assert res_env.returncode == 0 and letter.exists()


def test_agy_different_conversation_id_never_drains_parent_mailbox(tmp_path: Path):
    wt = _make_fake_worktree(tmp_path)
    hub = tmp_path / "hub"
    box = hub / "state" / "inbox" / "project_head-19240a71"
    box.mkdir(parents=True)
    env = {"ORG_ROOT": str(hub), "CXO_ROLE": "project_head", "CXO_SESSION_ID": "19240a71"}

    # Parent binds conversationId on its first invocation (empty inbox).
    r_bind = _run_hook(wt, env, payload=json.dumps({"conversationId": "9ea899fe-parent"}))
    assert r_bind.returncode == 0
    assert json.loads(r_bind.stdout) == {}

    # Letter arrives for the parent PH.
    letter = box / "20261229T161052000000Z-cto-c93d9ff5.json"
    letter.write_text(_letter("CTO order for parent only"), encoding="utf-8")

    # Invoked subagent inherits parent CXO_ROLE/CXO_SESSION_ID with a different conversationId.
    r_sub = _run_hook(wt, env, payload=json.dumps({"conversationId": "62457367-subagent"}))
    assert r_sub.returncode == 0
    assert json.loads(r_sub.stdout) == {}
    assert letter.exists(), "subagent must not drain parent mailbox"

    # Parent receives the letter cleanly on its own next invocation.
    r_parent = _run_hook(wt, env, payload=json.dumps({"conversationId": "9ea899fe-parent"}))
    assert r_parent.returncode == 0
    assert "CTO order for parent only" in json.loads(r_parent.stdout)["injectSteps"][0]["ephemeralMessage"]
    assert not letter.exists()

    # Model switch / restart: same .paseo id, old owner_pid gone (or changed starttime) -> re-binds & drains.
    owner_file = hub / "state" / "locks" / "project_head-19240a71.agy_conv"
    owner_file.write_text(
        json.dumps({"conversation_id": "old-conv-before-switch", "owner_pid": 999999, "owner_start": "1"}),
        encoding="utf-8",
    )
    letter2 = box / "20261229T171000000000Z-cto-c93d9ff5.json"
    letter2.write_text(_letter("after model switch"), encoding="utf-8")
    r_rebind = _run_hook(wt, env, payload=json.dumps({"conversationId": "new-conv-after-switch"}))
    assert r_rebind.returncode == 0
    assert "after model switch" in json.loads(r_rebind.stdout)["injectSteps"][0]["ephemeralMessage"]
    assert not letter2.exists()
    rebound = json.loads(owner_file.read_text(encoding="utf-8"))
    assert rebound["conversation_id"] == "new-conv-after-switch"
    assert rebound["owner_pid"] != 999999
