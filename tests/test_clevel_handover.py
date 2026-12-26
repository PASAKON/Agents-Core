"""tools/clevel_handover.py and the learner's limits. Paseo, tmux and the transcript are faked."""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from tests.test_paseo_clevel import ROLE, paseo  # noqa: F401 (fixture)
from tests.test_paseo_ph import AID, ROOT, SID, err, ph_repo  # noqa: F401 (fixture)
from tools import clevel_handover as ho
from tools import paseo_clevel, session_digest

OLD, NEW = "11111111-2222-3333-4444-555555555555", "99999999-2222-3333-4444-555555555555"
NAME = f"{ROLE}-{SID}"
EXAM = [{"q": f"question {i}", "a": f"right {i}", "standing": i == 1} for i in range(1, 11)]


class World:
    """One C-level: `rooms` is its tmux, `log` the order of the steps that matter."""

    def __init__(self, paseo, tmp_path):  # noqa: F811
        self.paseo, self.rooms, self.log, self.kill_works, self.starts = paseo, [NAME], [], True, True
        self.uuid = paseo.locks / f"{NAME}.uuid"
        self.claim = paseo.locks / f"{NAME}.paseo"
        self.uuid.write_text(OLD)
        self.h = ho.Handover(ROLE, SID)
        self.tmp = tmp_path

    def file(self, name, text):
        path = self.tmp / name
        path.write_text(text)
        return path

    def ready(self):
        ho.begin(self.h)
        ho.exam(self.h, self.file("e.json", json.dumps(EXAM)))
        (self.h.dir / "exam-answers.md").write_text("1. right")
        ho.grade(self.h, "", "test")
        (self.h.dir / "background.md").write_text("none")
        self.paseo.calls.clear()


@pytest.fixture
def world(paseo, monkeypatch, tmp_path):  # noqa: F811
    from lib import db, resource_gate
    from tools import tmux_session
    monkeypatch.setattr(ho, "HANDOFF", tmp_path / "handoff")
    monkeypatch.setattr(ho, "LOCKS_DIR", paseo.locks)
    w = World(paseo, tmp_path)
    monkeypatch.setattr(paseo_clevel, "tmux_rooms", lambda role: list(w.rooms))
    monkeypatch.setattr(resource_gate, "check", lambda *a, **k: None)
    monkeypatch.setattr(session_digest, "find_transcript", lambda *a, **k: Path(f"/x/{OLD}.jsonl"))
    monkeypatch.setattr(session_digest, "build", lambda src, out: {"ceo": 1, "cards": 0})
    monkeypatch.delenv("TMUX", raising=False)
    fake = paseo_clevel.paseo_ph._run

    def run(*args, timeout=20):
        if args[1] in ("reload", "archive"):
            w.log.append(args[1])
        if args[1] == "archive":
            w.paseo.answers.setdefault("inspect", (0, json.dumps({"Archived": True}), ""))
        if args[1] == "inspect" and "inspect" not in w.paseo.answers:
            return subprocess.CompletedProcess(args, 0, json.dumps({"Archived": False}), "")
        if args[1] == "reload" and w.starts:
            w.uuid.write_text(NEW)      # what the SessionStart hook does
        return fake(*args, timeout=timeout)

    def kill(argv, **kw):
        assert "session-kill.sh" in argv[1]
        w.log.append("kill")
        if w.kill_works:
            w.rooms.clear()
        return subprocess.CompletedProcess(argv, 0, "", "")

    def create(name, cwd, command):
        assert not w.claim.exists() and not w.rooms
        w.log.append("tmux")
        w.rooms.append(name)

    monkeypatch.setattr(paseo_clevel.paseo_ph, "_run", run)
    monkeypatch.setattr(ho.subprocess, "run", kill)
    w.rows, w.hub_works = [], True

    def register(role, sid, host=None, keep_spawned=False):
        if not w.hub_works:
            raise OSError("hub")
        w.rows.append((role, sid, keep_spawned))

    monkeypatch.setattr(db, "register_cxo_session", register)
    monkeypatch.setattr(tmux_session, "create", create)
    return w


def phase_of(w):
    return w.h.load()["phase"]


def test_the_learner_holds_no_role(world):
    ho.begin(world.h)
    run = next(c for c in world.paseo.calls if c[0] == "run")
    envs = [run[i + 1] for i, a in enumerate(run) if a == "--env"]
    token = f"{NAME}-{world.h.load()['nonce']}"
    assert envs == [f"ORG_PASEO_LEARNER={token}"]
    assert not world.claim.exists() and world.rooms == [NAME]
    assert ho.phase(token) == "learning"
    for wrong in (f"{NAME}-00000000", NAME, "x"):
        with pytest.raises(ho.Refused):
            ho.phase(wrong)
    with pytest.raises(ho.Refused, match="already learning"):
        ho.begin(world.h)


def test_begin_needs_the_switch_file_and_a_live_old_session(world):
    world.rooms.clear()
    with pytest.raises(ho.Refused, match="nobody to learn from"):
        ho.begin(world.h)
    (world.tmp / "org-clevel-on").unlink()
    with pytest.raises(ho.Refused, match="switched off"):
        ho.begin(world.h)
    assert not any(c[0] == "run" for c in world.paseo.calls)


def test_a_failed_start_can_be_repeated(world):
    world.paseo.answers["run"] = (1, "", "no")
    with pytest.raises(ho.Refused, match="did not start"):
        ho.begin(world.h)
    token = f"{NAME}-{world.h.load()['nonce']}"
    with pytest.raises(ho.Refused):
        ho.phase(token)
    world.paseo.answers["run"] = (0, json.dumps({"agentId": AID}), "")
    ho.begin(world.h)


def test_a_question_goes_by_letter_and_the_answer_comes_back(world, monkeypatch):
    from lib import mailbox
    from tools import agent_transport
    monkeypatch.setattr(mailbox, "INBOX_ROOT", world.tmp / "inbox")
    monkeypatch.setattr(agent_transport, "attempt_wake", lambda *a, **k: True)
    ho.begin(world.h)
    (world.h.dir / "questions" / "03.md").write_text("Who waits for an answer?")
    ho.ask(world.h, "03.md")
    [letter] = (world.tmp / "inbox").rglob("*.json")
    letter = json.loads(letter.read_text())
    assert letter["from"]["role"] == "learner" and "Who waits" in letter["body"] and "not an order" in letter["body"]
    ho.answer(world.h, "3", world.file("a.md", "The client."))
    assert (world.h.dir / "answers" / "03.md").read_text() == "The client."
    assert "answers/03.md" in world.paseo.calls[-1][-1]
    with pytest.raises(ho.Refused):
        ho.answer(world.h, "4", world.file("a.md", "x"))
    with pytest.raises(ho.Refused):
        ho.ask(world.h, "../notes.md")


@pytest.mark.parametrize("wrong,ok", [("", True), ("2,3", True), ("2,3,4", False), ("1", False)])
def test_the_exam(world, wrong, ok):
    ho.begin(world.h)
    with pytest.raises(ho.Refused):
        ho.exam(world.h, world.file("e.json", json.dumps(EXAM[1:])))      # no standing order in it
    ho.exam(world.h, world.file("e.json", json.dumps(EXAM)))
    assert "right" not in world.paseo.calls[-1][-1]
    assert not world.h.key.is_relative_to(world.h.dir)
    with pytest.raises(ho.Refused, match="no answered exam"):
        ho.grade(world.h, "", "test")
    (world.h.dir / "exam-answers.md").write_text("1. x")
    ho.grade(world.h, wrong, "test")
    assert world.h.load()["exam"]["passed"] is ok


def test_switch_waits_for_the_exam_and_the_background_list(world):
    ho.begin(world.h)
    with pytest.raises(ho.Refused, match="exam"):
        ho.switch(world.h)
    ho.exam(world.h, world.file("e.json", json.dumps(EXAM)))
    (world.h.dir / "exam-answers.md").write_text("x")
    ho.grade(world.h, "", "test")
    with pytest.raises(ho.Refused, match="background.md"):
        ho.switch(world.h)
    assert world.log == [] and world.rooms == [NAME]


def test_switch_closes_the_old_one_first_and_keeps_the_id(world):
    world.ready()
    ho.switch(world.h)
    assert world.log == ["kill", "reload"] and world.rooms == []
    assert world.claim.read_text() == AID and phase_of(world) == "granted"
    assert world.h.load()["old_uuid"] == OLD and world.uuid.read_text() == NEW
    assert world.rows == [(ROLE, SID, True)]        # the old room's close had closed the row


def test_a_hub_that_does_not_answer_is_said_and_undoes_nothing(world):
    world.ready()
    world.hub_works = False
    assert "WARNING: its hub row is not open" in ho.switch(world.h)
    assert phase_of(world) == "granted" and world.log == ["kill", "reload"]


class Killed(BaseException):
    """SIGTERM or SIGKILL: no handler of the switch runs."""


@pytest.mark.parametrize("at,log", [
    ("close", ["kill", "reload"]),              # before the old room closed
    ("digest", ["kill", "reload"]),             # the role is empty
    ("reload", ["kill", "reload"]),             # granted, the chat not restarted
    ("tell", ["kill", "reload"]),               # restarted, not told
    ("wait", ["kill", "reload"]),               # told, still starting: CTO's case of 23 Dec
])
def test_a_killed_switch_is_finished_by_running_it_again(world, monkeypatch, at, log):
    world.ready()

    def die(*a, **k):
        raise Killed

    with monkeypatch.context() as m:
        if at == "close":
            m.setattr(ho, "_close_old", die)
        if at == "digest":
            m.setattr(session_digest, "build", die)
        if at == "reload":
            real = paseo_clevel.paseo_ph._run
            m.setattr(paseo_clevel.paseo_ph, "_run", lambda *a, **k: die() if a[1] == "reload" else real(*a, **k))
        if at == "tell":
            m.setattr(ho, "_tell", die)
        if at == "wait":
            world.starts = False
            m.setattr(ho.time, "sleep", die)
        with pytest.raises(Killed):
            ho.switch(world.h)
    if at == "wait":
        world.uuid.write_text(NEW)
    ho.switch(world.h)
    told = [c for c in world.paseo.calls if c[:2] == ("agent", "send") or c[0] == "send"]
    assert world.log == log and len(told) == 1
    assert phase_of(world) == "granted" and world.rooms == [] and world.uuid.read_text() == NEW
    assert world.claim.read_text() == AID and world.h.load()["old_uuid"] == OLD
    assert "already runs" in ho.switch(world.h) and world.log == log


def test_two_switches_never_run_at_once(world):
    world.ready()
    with ho._only_one(world.h), pytest.raises(ho.Refused, match="still running"):
        ho.switch(world.h)
    assert world.log == [] and phase_of(world) == "learning"


def test_a_granted_switch_does_not_run_beside_a_tmux_room(world):
    world.ready()
    ho.switch(world.h)
    world.uuid.unlink()
    world.rooms.append(NAME)
    with pytest.raises(ho.Refused, match="one session per C-level"):
        ho.switch(world.h)
    assert world.log == ["kill", "reload"]


def test_an_old_session_that_does_not_close_keeps_the_role(world):
    world.ready()
    world.kill_works = False
    with pytest.raises(ho.Refused, match="keeps the role"):
        ho.switch(world.h)
    assert not world.claim.exists() and world.log == ["kill"] and phase_of(world) == "learning"


@pytest.mark.parametrize("inspect", [None, err("DAEMON_NOT_READY"), err("AGENT_NOT_FOUND"),
                                     (0, json.dumps({"Archived": True}), "")])
def test_the_old_one_stays_open_while_paseo_does_not_answer(world, inspect):
    world.ready()
    world.paseo.answers["inspect"] = inspect
    with pytest.raises(ho.Refused, match="does not answer"):
        ho.switch(world.h)
    assert world.log == [] and world.rooms == [NAME] and phase_of(world) == "learning"


@pytest.mark.parametrize("fault", ["reload", "never starts", "claimed elsewhere"])
def test_a_failed_switch_opens_the_old_one_again(world, monkeypatch, fault):
    world.ready()
    if fault == "reload":
        world.paseo.answers["reload"] = (1, "", "no")
    if fault == "never starts":
        world.starts = False
    if fault == "claimed elsewhere":
        monkeypatch.setattr(paseo_clevel, "refusal", lambda *a: "another one is live")
    if fault != "never starts":
        world.starts = False
    with pytest.raises(ho.Refused, match="open again in tmux"):
        ho.switch(world.h, wait_s=0)
    assert world.log[-2:] == ["archive", "tmux"] and world.rooms == [NAME]
    assert world.uuid.read_text().strip() == OLD and not world.claim.exists()


def test_no_proof_that_paseo_closed_means_no_tmux(world):
    world.ready()
    world.starts = False
    world.paseo.answers["inspect"] = (0, json.dumps({"Archived": False}), "")
    with pytest.raises(ho.Refused, match="NOT opened"):
        ho.switch(world.h, wait_s=0)
    assert "tmux" not in world.log and world.claim.exists()
    with pytest.raises(ho.Refused):
        ho.phase(f"{NAME}-{world.h.load()['nonce']}")
    world.paseo.answers["inspect"] = err("AGENT_NOT_FOUND")
    ho.back(world.h, old=True)
    assert world.rooms == [NAME] and world.uuid.read_text().strip() == OLD


@pytest.mark.parametrize("old,conversation", [(False, NEW), (True, OLD)])
def test_back_keeps_the_chosen_conversation(world, old, conversation):
    world.ready()
    ho.switch(world.h)
    ho.back(world.h, old)
    assert world.log[-2:] == ["archive", "tmux"] and world.uuid.read_text().strip() == conversation
    assert phase_of(world) == "returned" and world.rows == [(ROLE, SID, True)] * 2
    with pytest.raises(ho.Refused):
        ho.back(world.h)


def test_back_waits_for_paseo_and_changes_nothing_without_it(world, monkeypatch):
    world.ready()
    ho.switch(world.h)
    world.paseo.answers["inspect"] = None
    with pytest.raises(ho.Refused, match="nothing was changed"):
        ho.back(world.h, wait_s=0)
    assert phase_of(world) == "granted" and world.rooms == []
    slept = []

    def sleep(s):
        slept.append(s)
        world.paseo.answers.pop("inspect")      # it answers again
    monkeypatch.setattr(ho.time, "sleep", sleep)
    ho.back(world.h)
    assert slept == [5] and world.rooms == [NAME]


def test_cancel_leaves_the_old_session_alone(world):
    ho.begin(world.h)
    ho.cancel(world.h)
    assert world.log == ["archive"] and world.rooms == [NAME] and world.uuid.read_text() == OLD


# --- the learner's limits ---------------------------------------------------------------

@pytest.fixture
def guard(monkeypatch):
    import importlib.util
    spec = importlib.util.spec_from_file_location("learner_guard", ROOT / "scripts" / "paseo" / "learner-guard.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def own():
    return Path(os.path.realpath(ROOT)) / "state" / "handoff" / NAME


@pytest.mark.parametrize("tool,args,ok", [
    ("Read", {"file_path": f"{ROOT}/roles/cmo.md"}, True),
    ("Read", {"file_path": str(own() / "digest" / "ceo.md")}, True),
    ("Read", {"file_path": f"{ROOT}/state/handoff/{NAME}-exam.json"}, False),
    ("Read", {"file_path": f"{ROOT}/state/inbox/cto-1/x.json"}, False),
    ("Read", {"file_path": f"{own()}/../{NAME}-exam.json"}, False),
    ("Read", {"file_path": str(Path.home() / ".ssh" / "id_rsa")}, False),
    ("Grep", {"pattern": "x"}, False),
    ("Grep", {"pattern": "x", "path": str(ROOT)}, False),
    ("Grep", {"pattern": "x", "path": f"{ROOT}/roles"}, True),
    ("Glob", {"pattern": "../state/**", "path": f"{ROOT}/roles"}, False),
    ("Write", {"file_path": str(own() / "notes.md")}, True),
    ("Write", {"file_path": str(own() / "questions" / "01.md")}, True),
    ("Write", {"file_path": str(own() / "state.json")}, False),
    ("Edit", {"file_path": str(own() / "settings.json")}, False),
    ("Write", {"file_path": str(own() / "background.md")}, False),
    ("Write", {"file_path": f"{ROOT}/roles/cmo.md"}, False),
    ("Bash", {"command": "ls"}, False),
    ("Task", {"prompt": "x"}, False),
    ("mcp__org__send_to_cxo", {}, False),
    ("mcp__paseo__create_agent", {}, False),
])
def test_what_the_learner_may_do(guard, tool, args, ok):
    guard.ROOT = Path(os.path.realpath(ROOT))
    assert (guard.refusal(tool, args, own()) is None) is ok


@pytest.mark.parametrize("event,token", [("not json", f"{NAME}-0a0a0a0a"), ('{"tool_name": "Read"}', f"{NAME}-0a0a0a0a"),
                                         ('{"tool_name": "Read", "tool_input": {"file_path": "/x"}}', "")])
def test_a_guard_that_cannot_judge_refuses(event, token):
    r = subprocess.run([sys.executable, str(ROOT / "scripts" / "paseo" / "learner-guard.py")], input=event,
                       capture_output=True, text=True, env={**os.environ, "ORG_PASEO_LEARNER": token}, timeout=60)
    assert r.returncode == 2 and r.stderr


def test_the_wrapper_learner_then_role(ph_repo):  # noqa: F811
    folder = ph_repo / "state" / "handoff" / NAME
    folder.mkdir(parents=True)
    (ph_repo / "claude").write_text('#!/bin/sh\necho "role=${CXO_ROLE:-none} db=${ORG_DB_URL:-none}"\nprintf "%s\\n" "$@"\n')
    (ph_repo / "org-clevel-on").write_text(ROLE)

    def open_chat(script="org-claude.sh", first=(), **extra):
        env = {"PATH": os.environ["PATH"], "HOME": str(ph_repo), "ORG_PASEO_HOME": str(ph_repo), "ORG_HOST": "contabo",
               "ORG_SINGLE_CLEVEL": "0", "ORG_CLAUDE_BIN": str(ph_repo / "claude"), "ORG_DB_URL": "x",
               "ORG_PASEO_LEARNER": f"{NAME}-0a0a0a0a", **extra}
        return subprocess.run(["bash", str(ph_repo / "scripts" / "paseo" / script), *first, "--model", "m",
                               "--allow-dangerously-skip-permissions"],
                              capture_output=True, text=True, env=env, cwd=ph_repo, timeout=60)

    def phase(value, nonce="0a0a0a0a"):
        (folder / "state.json").write_text(json.dumps({"phase": value, "nonce": nonce}))

    assert open_chat().returncode == 2
    phase("learning")
    r = open_chat(CXO_ROLE="cto")
    assert r.returncode == 0, r.stderr
    argv = r.stdout.splitlines()
    assert argv[0] == "role=none db=none" and "--strict-mcp-config" in argv and "--mcp-config" not in argv
    assert argv[argv.index("--tools") + 1] == "Read,Grep,Glob,Write,Edit"
    assert not any("dangerously" in a for a in argv)
    hooks = json.loads((folder / "settings.json").read_text())["hooks"]
    assert "matcher" not in hooks["PreToolUse"][0] and hooks["PreToolUse"][0]["hooks"][0]["command"].endswith("|| exit 2")
    assert open_chat(ORG_PASEO_PH=SID).returncode == 2
    r = open_chat("org-other.sh", ("agy",))
    assert r.returncode == 2 and "not allowed" in r.stderr
    for value, nonce in (("switching", "0a0a0a0a"), ("cancelled", "0a0a0a0a"), ("learning", "ffffffff")):
        phase(value, nonce)
        assert open_chat().returncode == 2
    phase("granted")
    r = open_chat()
    assert r.returncode == 2 and "no claim" in r.stderr
    (ph_repo / "state" / "locks" / f"{NAME}.paseo").write_text(AID)
    r = open_chat()
    assert r.returncode == 0 and r.stdout.startswith(f"role={ROLE} "), r.stderr
    assert "--tools" not in r.stdout.splitlines()

    # The role also goes along to AGY: only with its own flag, and only while the handover says granted.
    paseo = ph_repo / "scripts" / "paseo"
    (paseo / "agy-hooks" / ".agents").mkdir(parents=True, exist_ok=True)
    (paseo / "agy-hooks" / ".agents" / "hooks.json").write_text("{}")
    (paseo / "acp-default-mode.py").write_text(
        "import os, sys; print(os.environ['CXO_ROLE'], os.environ['ORG_PASEO_CLEVEL'], *sys.argv[1:3])\n")

    def open_agy(cli="agy", **extra):
        env = {"PATH": os.environ["PATH"], "HOME": str(ph_repo), "ORG_PASEO_HOME": str(ph_repo), "ORG_HOST": "contabo",
               "ORG_SINGLE_CLEVEL": "0", "ORG_DB_URL": "x", "ORG_PASEO_LEARNER": f"{NAME}-0a0a0a0a", **extra}
        return subprocess.run(["bash", str(paseo / "org-other.sh"), cli, "acp"], capture_output=True, text=True,
                              env=env, cwd=ph_repo, timeout=60)

    r = open_agy()
    assert r.returncode == 2 and "switched off for C-level" in r.stderr
    (ph_repo / "org-agy-clevel-on").touch()
    r = open_agy()
    assert r.returncode == 0 and r.stdout.strip() == f"{ROLE} {SID} agy acp", r.stderr
    assert open_agy("codex").returncode == 2 and open_agy(ORG_PASEO_COO="1").returncode == 2
    assert open_agy(ORG_PASEO_LEARNER=f"{NAME}-ffffffff").returncode == 2
    for value in ("learning", "switching", "cancelled"):
        phase(value)
        r = open_agy()
        assert r.returncode == 2 and "not allowed" in r.stderr and not r.stdout
