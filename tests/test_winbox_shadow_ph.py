"""Unit tests for O-20261226-2129-e042: Winbox Paseo PHs, Shadow Tabs, dynamic allow-list, and close-shadow lifecycle."""
from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from lib import mesh  # noqa: E402
from tools import node_dispatch as nd, paseo_names, paseo_ph, spawn_ph  # noqa: E402


def _load_shadow_acp():
    spec = importlib.util.spec_from_file_location("shadow_acp_winbox", ROOT / "scripts" / "paseo" / "shadow-acp.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_windows_home_cli_run_and_providers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    local_app = tmp_path / "LocalAppData"
    app_data = tmp_path / "Roaming"
    monkeypatch.delenv("ORG_PASEO_HOME", raising=False)
    monkeypatch.delenv("ORG_PASEO_CLI", raising=False)
    monkeypatch.setenv("LOCALAPPDATA", str(local_app))
    monkeypatch.setenv("APPDATA", str(app_data))
    monkeypatch.setattr(paseo_ph, "_is_nt", lambda: True)
    monkeypatch.setattr(paseo_ph.shutil, "which", lambda name: r"C:\node\node.exe" if name == "node" else r"C:\Git\bin\bash.exe")

    expected_home = local_app / "mooniex-paseo" / "home"
    assert paseo_ph.home() == expected_home
    assert paseo_ph._cli() == str(expected_home.parent / "app/node_modules/@getpaseo/cli/bin/paseo")

    provs = paseo_ph.providers()
    assert provs["claude"]["command"][0].lower().endswith("bash.exe")
    assert provs["codex"]["command"][0].lower().endswith("bash.exe")
    assert provs["antigravity"]["command"][0].lower().endswith("bash.exe")
    assert provs["antigravity"]["command"][-2:] == ["agy", "acp"]

    captured: dict[str, Any] = {}

    def fake_sub_run(cmd: list[str], **kw: Any) -> Any:
        captured["cmd"] = cmd
        captured["env"] = kw["env"]
        return SimpleNamespace(returncode=0, stdout="[]", stderr="")

    monkeypatch.setattr(paseo_ph.subprocess, "run", fake_sub_run)
    r = paseo_ph._run("agent", "ls", "--json")
    assert r is not None and r.returncode == 0
    assert captured["cmd"][0] == r"C:\node\node.exe"
    assert captured["cmd"][1].endswith("@getpaseo/cli/bin/paseo")
    assert str(local_app / "agy" / "bin") in captured["env"]["PATH"]
    assert str(app_data / "npm") in captured["env"]["PATH"]


def test_config_plans_winbox_ph_models_and_agy_default(monkeypatch: pytest.MonkeyPatch) -> None:
    assert paseo_ph.agy_engine("CtoWin1") == ("gemini-helium", "high")
    assert paseo_ph.agy_engine("CtoWin2") == ("gemini-helium", "high")
    monkeypatch.delenv("ORG_PH_DEFAULT_AGY_MODEL", raising=False)
    assert paseo_ph.agy_engine("UnknownProj", default_model="gemini-helium-high") == ("gemini-helium", "high")


def test_node_dispatch_winbox_shadow_verbs_and_dynamic_paseo_allowlist(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    locks = tmp_path / "locks"
    locks.mkdir()
    aid = "a1b2c3d4-0000-4000-8000-000000000001"
    (locks / "project_head-11223344.paseo").write_text(aid + "\n", encoding="utf-8")
    (locks / "project_head-99999999.paseo").write_text("label:99999999\n", encoding="utf-8")

    monkeypatch.setattr(paseo_ph, "LOCKS_DIR", locks)
    monkeypatch.setattr(nd, "SHADOW_CONFIG_PATH", tmp_path / "missing.yaml")
    monkeypatch.setattr(nd, "SHADOW_STATE_DIR", tmp_path / "shadow-state")
    monkeypatch.setattr(nd, "_self_host", lambda: "winbox")

    allowed = nd._shadow_allowed_rooms()
    assert "a1b2c3d4" in allowed
    assert "deadbeef" not in allowed

    with pytest.raises(nd.Refusal, match="not allowed"):
        nd._check_shadow_room("shadow_send", "deadbeef")

    nd._check_shadow_room("shadow_send", "a1b2c3d4")

    # Stub Paseo CLI for shadow_send / shadow_read / shadow_set_model on winbox
    def fake_run(*args: str, **_kw: Any) -> Any:
        if args[:2] == ("agent", "inspect"):
            return SimpleNamespace(
                returncode=0,
                stdout=json.dumps({
                    "Id": aid,
                    "Status": "idle",
                    "PendingPermissions": [],
                    "Provider": "antigravity",
                    "Model": "gemini-helium",
                    "ThinkingOption": "high",
                }),
                stderr="",
            )
        if args[:2] == ("agent", "send"):
            return SimpleNamespace(returncode=0, stdout="{}", stderr="")
        if args[:2] == ("agent", "logs"):
            return SimpleNamespace(returncode=0, stdout=json.dumps({"items": []}), stderr="")
        if args[:2] == ("provider", "models"):
            return SimpleNamespace(
                returncode=0,
                stdout=json.dumps([{
                    "id": "gemini-helium",
                    "model": "Gemini Helium",
                    "description": "Fast reasoning",
                    "thinkingOptionIds": ["medium", "high"],
                    "thinkingOptions": [{"id": "medium", "label": "Medium"}, {"id": "high", "label": "High"}],
                }]),
                stderr="",
            )
        return SimpleNamespace(returncode=1, stdout="", stderr="unexpected")

    monkeypatch.setattr(paseo_ph, "_run", fake_run)
    payload_hex = json.dumps({"text": "hi winbox", "nonce": "nonce-1234"}).encode("utf-8").hex()
    assert nd.verb_shadow_send("a1b2c3d4", payload_hex)["sent"] is True
    read_res = nd.verb_shadow_read("a1b2c3d4", "0")
    assert read_res["room_id"] == "a1b2c3d4"
    models_res = nd.verb_shadow_read("a1b2c3d4", "__models__")
    assert models_res["current"]["model"] == "gemini-helium"
    assert models_res["models"]["agy"][0] == {
        "id": "gemini-helium",
        "name": "Gemini Helium",
        "description": "Fast reasoning",
        "thinking_options": ["medium", "high"],
        "thinking_labels": {"medium": "Medium", "high": "High"},
    }

    monkeypatch.setattr(nd, "_shadow_apply_model", lambda *_a: {"ok": True, "switched_provider": False})
    set_res = nd.verb_shadow_set_model("a1b2c3d4", "agy", "gemini-helium", "high")
    assert set_res["changed"] is True


def test_shadow_acp_dynamic_rooms_and_winbox_thai_messages(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    acp = _load_shadow_acp()
    dyn_path = tmp_path / "dynamic-rooms.json"
    dyn_path.write_text(json.dumps({"rooms": [{"id": "abcd1234", "ph_sid": "11223344", "host": "winbox"}]}), encoding="utf-8")
    monkeypatch.setattr(acp, "SHADOW_CONFIG_PATH", tmp_path / "missing.yaml")
    monkeypatch.setattr(acp, "DYNAMIC_SHADOW_ROOMS_PATH", dyn_path)
    assert "abcd1234" in acp.allowed_shadow_rooms()

    def down_transport(*_a: Any, **_kw: Any) -> dict[str, Any]:
        raise mesh.MeshUnreachable("winbox offline")

    server = acp.ShadowACP(room_id="abcd1234", host="winbox", family="agy", transport=down_transport)
    resp = server.handle_message({"jsonrpc": "2.0", "id": 1, "method": "session/new", "params": {}})
    assert resp and "error" in resp
    assert "Winbox" in resp["error"]["message"]
    assert "Mac" not in resp["error"]["message"]


def test_a_project_head_gets_its_own_home_row_and_closing_archives_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CEO 27 Dec 2026: a Project Head sits on the home page beside the C-levels; the drawer is for workers."""
    from tools import paseo_clevel
    locks = tmp_path / "locks"
    locks.mkdir()
    cxo, tab = "cccccccc-1111-4000-8000-000000000001", "dddddddd-2222-4000-8000-000000000002"
    (locks / "cto-c93d9ff5.paseo").write_text(cxo + "\n", encoding="utf-8")
    calls: list[tuple[str, ...]] = []

    def fake_run(*args: str, **_kw: Any) -> Any:
        calls.append(args)
        out: Any = {}
        if args[:2] == ("agent", "ls"):
            out = [{"id": cxo, "workspaceId": "ws-cto"}, {"id": tab, "workspaceId": "ws-ea"}]
        elif args[0] == "run":
            out = {"agentId": tab}
        return SimpleNamespace(returncode=0, stdout=json.dumps(out), stderr="")

    rows: list[tuple[str, bool]] = []
    monkeypatch.setattr(paseo_ph, "_run", fake_run)
    monkeypatch.setattr(paseo_clevel, "own_room",
                        lambda title, path=None, *, home_screen_ph=False: rows.append((title, home_screen_ph)) or "ws-ea")
    paths = {"dynamic_path": tmp_path / "dyn.json", "tabs_dir": tmp_path / "tabs", "rooms_dir": tmp_path / "rooms", "locks_dir": locks}
    opened = paseo_ph.open_shadow_tab(ph_sid="7d219706", room_id="a1b2c3d4", host="winbox", lane="cto",
                                      owner_sid="c93d9ff5", project="ExpertAdvisor", **paths)
    assert opened["workspace_id"] == "ws-ea" and rows == [(opened["title"], True)]
    assert "PH#7d2 - ExpertAdvisor" in opened["title"]
    run = next(c for c in calls if c[0] == "run")
    assert run[run.index("--workspace") + 1] == "ws-ea"

    from lib import mesh
    monkeypatch.setattr(mesh, "dispatch", lambda *a, **k: {"ok": True, "result": {"closed": True, "verified": True}})
    paseo_ph.close_shadow_ph("7d219706", config_path=tmp_path / "none.yaml", **paths)
    assert ("workspace", "archive", "ws-ea") in calls


def test_open_shadow_tab_attaches_to_cxo_workspace_and_close_shadow_cleans_all(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    locks = tmp_path / "locks"
    locks.mkdir()
    dyn_path = tmp_path / "dynamic-rooms.json"
    tabs_dir = tmp_path / "tabs"
    rooms_dir = tmp_path / "rooms"
    cxo_aid = "cccccccc-1111-4000-8000-000000000001"
    tab_aid = "dddddddd-2222-4000-8000-000000000002"
    (locks / "cto-c93d9ff5.paseo").write_text(cxo_aid + "\n", encoding="utf-8")
    (locks / "project_head-11223344.remote").write_text("winbox\n", encoding="utf-8")
    (locks / "project_head-11223344.spawned_by").write_text("cxo:cto:c93d9ff5\n", encoding="utf-8")

    calls: list[tuple[str, ...]] = []

    def fake_run(*args: str, **_kw: Any) -> Any:
        calls.append(args)
        if args[:2] == ("agent", "ls"):
            return SimpleNamespace(
                returncode=0,
                stdout=json.dumps([
                    {"id": cxo_aid, "workspaceId": "ws-cto-main"},
                    {"id": tab_aid, "workspaceId": "ws-cto-main"},
                ]),
                stderr="",
            )
        if args[0] == "run":
            # Dynamic room + cwd must ALREADY exist before `paseo run` executes!
            assert (rooms_dir / "a1b2c3d4").is_dir()
            assert dyn_path.is_file()
            return SimpleNamespace(returncode=0, stdout=json.dumps({"agentId": tab_aid}), stderr="")
        if args[:2] in (("agent", "update"), ("agent", "archive")):
            return SimpleNamespace(returncode=0, stdout="{}", stderr="")
        return SimpleNamespace(returncode=1, stdout="", stderr="unexpected")

    monkeypatch.setattr(paseo_ph, "_run", fake_run)
    opened = paseo_ph.open_shadow_tab(
        ph_sid="11223344",
        room_id="a1b2c3d4",
        host="winbox",
        lane="cto",
        owner_sid="c93d9ff5",
        project="CtoWin1",
        dynamic_path=dyn_path,
        tabs_dir=tabs_dir,
        rooms_dir=rooms_dir,
        locks_dir=locks,
    )
    assert opened["tab_agent_id"] == tab_aid
    assert opened["workspace_id"] == "ws-cto-main"
    assert opened["provider"] == "win-agy"
    assert opened["title"] == "🖥️ Developer#112 (CTO) - CtoWin1"
    # Never rename the shared CXO workspace!
    assert not any(c[:2] == ("workspace", "rename") for c in calls)
    binding = json.loads((tabs_dir / f"{tab_aid}.json").read_text())
    assert binding["home_row"] is False
    assert binding["work_name"] == "CtoWin1"
    assert (tabs_dir / f"{tab_aid}.json").is_file()

    # Refuses when CXO workspace cannot be found
    monkeypatch.setattr(paseo_ph, "_run", lambda *a, **kw: SimpleNamespace(returncode=0, stdout="[]", stderr=""))
    with pytest.raises(paseo_ph.LaunchFailed, match="workspaceId"):
        paseo_ph.open_shadow_tab(
            ph_sid="11223344", room_id="a1b2c3d4", host="winbox", lane="cto",
            owner_sid="c93d9ff5", project="CtoWin1", dynamic_path=dyn_path,
            tabs_dir=tabs_dir, rooms_dir=rooms_dir, locks_dir=locks,
        )

    # Restore fake_run and test close_shadow_ph
    monkeypatch.setattr(paseo_ph, "_run", fake_run)
    dispatched: list[tuple[Any, ...]] = []
    monkeypatch.setattr(mesh, "dispatch", lambda *a, **kw: dispatched.append(a) or {"ok": True, "result": {"closed": True, "verified": True}})

    closed = paseo_ph.close_shadow_ph(
        "11223344",
        dynamic_path=dyn_path,
        tabs_dir=tabs_dir,
        rooms_dir=rooms_dir,
        locks_dir=locks,
        config_path=tmp_path / "missing.yaml",
    )
    assert closed["closed"] is True
    assert dispatched == [("winbox", "close_paseo_ph", "cto", "c93d9ff5", "11223344")]
    assert not (tabs_dir / f"{tab_aid}.json").exists()
    assert not (rooms_dir / "a1b2c3d4").exists()
    assert not (locks / "project_head-11223344.remote").exists()
    assert not (locks / "project_head-11223344.spawned_by").exists()
    assert json.loads(dyn_path.read_text(encoding="utf-8"))["rooms"] == []


def test_verb_close_paseo_ph_verifies_owner_and_cleans_locks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    locks = tmp_path / "state" / "locks"
    handoff_dir = tmp_path / "state" / "handoff"
    locks.mkdir(parents=True)
    handoff_dir.mkdir(parents=True)
    aid = "a1b2c3d4-0000-4000-8000-000000000001"
    (locks / "project_head-11223344.spawned_by").write_text("cxo:cto:c93d9ff5\n", encoding="utf-8")
    (locks / "project_head-11223344.paseo").write_text(aid + "\n", encoding="utf-8")
    (locks / "project_head-11223344.lock").write_text("1\n", encoding="utf-8")
    (handoff_dir / "project_head-11223344.md").write_text("state\n", encoding="utf-8")

    monkeypatch.setattr(paseo_ph, "ROOT", tmp_path)
    monkeypatch.setattr(paseo_ph, "LOCKS_DIR", locks)
    archived: list[str] = []
    monkeypatch.setattr(paseo_names, "close", lambda x: archived.append(x) or SimpleNamespace(returncode=0, stdout="{}", stderr=""))
    monkeypatch.setattr(nd.subprocess, "run", lambda *_a, **_kw: SimpleNamespace(returncode=0))

    with pytest.raises(nd.Refusal, match="owner mismatch"):
        nd.verb_close_paseo_ph("cmo", "deadbeef", "11223344")
    assert archived == []

    res = nd.verb_close_paseo_ph("cto", "c93d9ff5", "11223344")
    assert res == {
        "closed": True,
        "verified": True,
        "already": False,
        "session_id": "11223344",
        "handoff": str(handoff_dir / "project_head-11223344.md"),
    }
    assert archived == [aid]
    assert [p.name for p in locks.glob("project_head-11223344.*")] == ["project_head-11223344.closed"]
    assert (handoff_dir / "project_head-11223344.md").exists()


def test_spawn_ph_allows_paseo_on_winbox_and_auto_opens_shadow_tab(monkeypatch: pytest.MonkeyPatch) -> None:
    assert spawn_ph._paseo_host_refusal("mac") is None
    assert spawn_ph._paseo_host_refusal("winbox") is None
    assert spawn_ph._paseo_host_refusal("contabo") is not None

    monkeypatch.setattr(mesh, "dispatch", lambda *_a, **_kw: {
        "ok": True,
        "result": {"session_id": "11223344", "paseo_agent": "a1b2c3d4-0000-4000-8000-000000000001", "room_id": "a1b2c3d4"},
    })
    monkeypatch.setattr(spawn_ph, "_record_remote_ph", lambda *_a: None)
    monkeypatch.setattr(paseo_ph, "enabled", lambda: True)
    monkeypatch.setattr(paseo_ph, "open_shadow_tab", lambda **kw: {"tab_agent_id": "tab1", **kw})

    reply = spawn_ph._dispatch_ph("winbox", "cto", "c93d9ff5", "CtoWin1", "paseo")
    assert reply["result"]["shadow_tab"]["tab_agent_id"] == "tab1"
    assert reply["result"]["shadow_tab"]["room_id"] == "a1b2c3d4"


def test_shell_scripts_syntax_and_windows_checks() -> None:
    for rel in ("scripts/paseo/room.sh", "scripts/paseo/org-other.sh"):
        r = subprocess.run(["bash", "-n", str(ROOT / rel)], capture_output=True, text=True)
        assert r.returncode == 0, f"bash -n failed for {rel}: {r.stderr}"
    room_sh = (ROOT / "scripts/paseo/room.sh").read_text(encoding="utf-8")
    assert "LOCALAPPDATA" in room_sh and "cygpath" in room_sh
    other_sh = (ROOT / "scripts/paseo/org-other.sh").read_text(encoding="utf-8")
    assert ".venv/Scripts/python.exe" in other_sh
    assert 'cli_base="${cli_base%.exe}"' in other_sh
    assert "python3 - " not in other_sh
    assert 'python3 "$ROOT/scripts/paseo/' not in other_sh


def test_paseo_names_worker_helper_and_tick_skips_worker_claims(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert paseo_names.worker("video_editor", "998abc12", "cmo", "BlackLiquidity", host="mac") == (
        "💻 Video Editor#998 (CMO) - BlackLiquidity"
    )
    locks = tmp_path / "locks"
    locks.mkdir()
    aid = "aaaaaaaa-1111-4000-8000-000000000099"
    (locks / "project_manager-95501234.paseo").write_text(aid + "\n", encoding="utf-8")
    monkeypatch.setattr(paseo_names, "_next", 0.0)
    monkeypatch.setattr(
        paseo_names, "_rows",
        lambda kind: (
            [{"id": aid, "workspaceId": "ws-cos", "name": ""}]
            if kind == "agent"
            else [{"workspaceId": "ws-cos", "name": "main", "cwd": "/opt/org", "project": "org"}]
        ),
    )
    given: list[tuple[str, str]] = []
    monkeypatch.setattr(paseo_names, "give", lambda a, n: given.append((a, n)))
    assert paseo_names.tick(locks_dir=locks) == []
    assert given == []
