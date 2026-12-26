"""A Project Head in the Mac's Paseo daemon, started over the org mesh. Paseo, ssh and the hub are fake."""
from __future__ import annotations

import json
import os
from unittest.mock import Mock

import pytest

from lib import mesh
from tools import node_dispatch as nd
from tools import paseo_ph, spawn_ph
from test_node_dispatch_spawn_ph import OWNER, OWNER_UUID, PH, _no_hub_registry, box, clevel, mac  # noqa: F401
from test_paseo_ph import AID, Fake

SID = "0a1b2c3d"
STARTED = (0, json.dumps({"agentId": AID}), "")


@pytest.fixture
def paseo(mac, monkeypatch, tmp_path):
    """The Mac as the node sees it, with a Paseo daemon that answers."""
    fake = Fake()
    fake.answers.update(run=STARTED, inspect=(0, "{}", ""))
    monkeypatch.setattr(paseo_ph, "_run", fake)
    monkeypatch.setattr(paseo_ph, "LOCKS_DIR", mac.locks)
    monkeypatch.setattr(paseo_ph, "preflight", lambda: None)
    monkeypatch.setattr(spawn_ph, "ROOT", tmp_path)
    monkeypatch.setattr(spawn_ph, "_ph_engine", lambda: ("m", "medium"))
    mac.fake = fake
    return mac


def start(*extra):
    return nd._run("spawn_ph", ["cto", OWNER, "LuminaSkies", *extra])


def started(*extra) -> dict:
    out, code = start(*extra)
    assert code == 0, out
    return out["result"]


def runs(fake):
    return [c for c in fake.calls if c[0] == "run"]


# --- 1: the optional runner ---

def test_without_a_runner_the_mac_starts_tmux_and_asks_paseo_nothing(paseo):
    result = started()
    assert set(result) == {"session_id", "project", "owner", "via"} and result["via"] == "tmux"
    paseo.tmux_create.assert_called_once()
    assert runs(paseo.fake) == []
    assert not list(paseo.locks.glob("*.paseo"))
    assert (paseo.briefs / f"{PH}-{result['session_id']}.md").read_text() == spawn_ph.mesh_brief(
        f"cto-{OWNER}", OWNER_UUID, "cto", windows=False)


@pytest.mark.parametrize("extra", [("tmux",), ("Paseo",), ("paseo", "x"), ("--runner=paseo",)])
def test_only_the_word_paseo_is_a_fourth_argument(paseo, extra):
    out, code = start(*extra)
    assert code == 2 and "takes 3 argument(s)" in out["error"]
    paseo.tmux_create.assert_not_called()
    assert runs(paseo.fake) == [] and paseo.claim_files() == []


def test_a_node_that_predates_the_runner_refuses_and_starts_nothing(clevel, monkeypatch, capsys):
    """The old node's own answer to four arguments, as the caller gets it."""
    clevel.return_value = {"ok": False, "verb": "spawn_ph", "error": "spawn_ph takes 3 argument(s), got 4"}
    assert spawn_ph.main(["mesh", "--host", "mac", "--project", "LuminaSkies", "--runner", "paseo"]) == 1
    assert "does not know --runner paseo" in capsys.readouterr().err
    clevel.assert_called_once_with("mac", "spawn_ph", "cto", OWNER, "LuminaSkies", "paseo",
                                   timeout=spawn_ph.PASEO_MESH_TIMEOUT_S)


@pytest.mark.parametrize("runner, warns", [("paseo", True), ("tmux", False)])
def test_no_answer_says_that_a_paseo_start_may_have_worked(clevel, monkeypatch, capsys, runner, warns):
    monkeypatch.setattr(mesh, "dispatch", Mock(side_effect=mesh.MeshUnreachable("timed out")))
    assert spawn_ph.main(["mesh", "--host", "mac", "--project", "PaseoTest", "--runner", runner]) == 1
    err = capsys.readouterr().err
    assert "mac did not answer over the mesh: timed out" in err
    assert ("may have started" in err and "PaseoTest" in err and "archive it" in err) is warns


def test_the_mesh_command_without_a_runner_sends_the_same_request_as_before(clevel):
    assert spawn_ph.main(["mesh", "--host", "mac", "--project", "LuminaSkies", "--runner", "tmux"]) == 0
    clevel.assert_called_once_with("mac", "spawn_ph", "cto", OWNER, "LuminaSkies")


def test_the_request_passes_the_checks_on_the_dialling_side():
    argv = mesh.build_argv("mac", "spawn_ph", ["cto", OWNER, "LuminaSkies", "paseo"])
    assert argv[-1] == f"spawn_ph cto {OWNER} LuminaSkies paseo"


def test_spawn_with_host_sends_the_runner_and_keeps_the_brief_for_a_letter(clevel, monkeypatch):
    from lib import config
    monkeypatch.setattr(config, "self_host", lambda: "contabo")
    monkeypatch.setattr(spawn_ph, "pick_ph_host", lambda p, h: Mock(host=h))
    clevel.return_value = {"ok": True, "result": {"session_id": SID, "project": "LuminaSkies",
                                                  "owner": f"cto-{OWNER}", "via": "paseo"}}
    out = spawn_ph.spawn("LuminaSkies", "do it", host="mac", kind="loop", cadence=24, runner="paseo")
    assert out["brief_to_send"] == "do it" and out["host"] == "mac"
    assert clevel.call_args.args == ("mac", "spawn_ph", "cto", OWNER, "LuminaSkies", "paseo")
    dry = spawn_ph.spawn("LuminaSkies", host="mac", kind="loop", cadence=24, runner="paseo", dry_run=True)
    assert dry["args"][-1] == "paseo"


# --- 2: the same gates, claim and owner record; preflight before any claim ---

def test_a_paseo_start_writes_the_same_claim_and_owner_record(paseo):
    result = started("paseo")
    sid = result["session_id"]
    assert result == {"session_id": sid, "project": "LuminaSkies", "owner": f"cto-{OWNER}",
                      "runner": "paseo", "paseo_agent": AID, "room_id": AID[:8], "via": "paseo"}
    assert (paseo.locks / f"{PH}-{sid}.spawned_by").read_text() == f"cxo:cto:{OWNER}"
    assert (paseo.locks / f"{PH}-{sid}.project").read_text() == "LuminaSkies"
    assert (paseo.locks / f"{PH}-{sid}.paseo").read_text() == AID
    text = (paseo.briefs / f"{PH}-{sid}.md").read_text()
    assert text.startswith(spawn_ph.mesh_brief(f"cto-{OWNER}", OWNER_UUID, "cto", windows=False))
    assert f"state/handoff/{PH}-{sid}.md" in text
    assert nd._claim.call_args.args[0] == "ph:mac:luminaskies:start"
    paseo.tmux_create.assert_not_called()


def test_preflight_runs_before_any_claim(paseo, monkeypatch):
    monkeypatch.setattr(paseo_ph, "preflight", lambda: "daemon down")
    out, code = start("paseo")
    assert code == 2 and out["error"] == "daemon down"
    assert list(paseo.locks.iterdir()) == [] and not paseo.briefs.exists() and paseo.fake.calls == []
    paseo.owner_uuid.assert_not_called()


@pytest.mark.parametrize("gate", ["flag", "resource", "held"])
def test_the_gates_of_the_mesh_spawn_still_apply(paseo, monkeypatch, gate):
    if gate == "flag":
        monkeypatch.delenv("ORG_PH_ROLES")
    elif gate == "resource":
        monkeypatch.setattr(spawn_ph.resource_gate, "check", lambda *a, **k: "RAM is low")
    else:
        started("paseo")
    before = len(runs(paseo.fake))
    out, code = start("paseo")
    assert code == 2, out
    assert len(runs(paseo.fake)) == before


def test_the_cli_is_found_under_the_short_path_of_an_ssh_command(monkeypatch, tmp_path):
    seen = {}
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    monkeypatch.setattr(paseo_ph.subprocess, "run", lambda argv, **kw: seen.update(kw["env"]))
    paseo_ph._run("agent", "ls")
    assert seen["PATH"].split(os.pathsep) == ["/usr/bin", "/bin", "/opt/homebrew/bin", "/usr/local/bin"]


# --- 3: the launch rules of _spawn_paseo ---

def test_an_unconfirmed_start_keeps_the_claim(paseo):
    paseo.fake.answers.update(run=None, ls=None)
    out, code = start("paseo")
    assert code == 2 and "is kept" in out["error"]
    assert len(paseo.claim_files()) == 2 and len(list(paseo.locks.glob(f"{PH}-*.paseo"))) == 1


def test_a_failed_start_takes_the_claim_back(paseo):
    paseo.fake.answers["run"] = (1, "", "no")
    out, code = start("paseo")
    assert code == 2 and "paseo spawn failed" in out["error"]
    assert list(paseo.locks.glob(f"{PH}-*")) == []


# --- 5: winbox ---

def test_winbox_supports_the_paseo_runner_on_both_sides(box, clevel, monkeypatch, tmp_path):
    assert spawn_ph.main(["mesh", "--host", "winbox", "--project", "LuminaSkies", "--runner", "paseo"]) == 0
    clevel.assert_called_once_with("winbox", "spawn_ph", "cto", OWNER, "LuminaSkies", "paseo",
                                   timeout=spawn_ph.PASEO_MESH_TIMEOUT_S)
    fake = Fake()
    fake.answers.update(run=STARTED, inspect=(0, "{}", ""))
    monkeypatch.setattr(paseo_ph, "_run", fake)
    monkeypatch.setattr(paseo_ph, "LOCKS_DIR", box.locks)
    monkeypatch.setattr(paseo_ph, "preflight", lambda **kw: None)
    monkeypatch.setattr(spawn_ph, "ROOT", tmp_path)
    out, code = start("paseo")                           # the node itself, a winbox
    assert code == 0, out
    res = out["result"]
    assert res["via"] == "paseo" and res["paseo_agent"] == AID and res["room_id"] == AID[:8]
    box.powershell.assert_not_called()
    assert (box.locks / f"{PH}-{res['session_id']}.paseo").read_text() == AID


# --- 6: nothing secret travels ---

def test_no_secret_in_the_request_the_env_or_the_audit(paseo, monkeypatch):
    for key in ("ORG_DB_URL", "ANTHROPIC_API_KEY", "PASEO_PASSWORD"):
        monkeypatch.setenv(key, "s3cret-value")
    started("paseo")
    (run,) = runs(paseo.fake)
    keys = {run[i + 1].split("=")[0] for i, a in enumerate(run) if a == "--env"}
    assert keys == {"ORG_PASEO_PH", "CXO_ROLE", "CXO_SESSION", "CXO_SESSION_ID", "ORG_PH_ROLES",
                    "ORG_PH_LANE", "ORG_PH_PROJECT", "ORG_PH_OWNER"}
    assert "s3cret-value" not in " ".join(run) + str(nd._audit.call_args)
