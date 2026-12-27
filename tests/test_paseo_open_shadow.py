"""Offline tests for paseo_ph open_shadow_tab retry, pre-prompt binding, CLI, and remote PH error."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from lib import mesh
from tools import paseo_ph, send_to_cxo

SHADOW_ACP_PATH = Path(__file__).resolve().parent.parent / "scripts" / "paseo" / "shadow-acp.py"


def _load_shadow_acp():
    spec = importlib.util.spec_from_file_location("shadow_acp_mod", SHADOW_ACP_PATH)
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)
    return mod


def test_open_shadow_tab_retries_slow_daemon_and_reuses_existing_agent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    locks = tmp_path / "locks"
    locks.mkdir()
    cxo_aid = "cccccccc-1111-4000-8000-000000000001"
    tab_aid = "eeeeeeee-3333-4000-8000-000000000003"
    (locks / "cmo-cmo11111.paseo").write_text(cxo_aid + "\n", encoding="utf-8")

    ls_attempts = {"n": 0}
    run_attempts = {"n": 0}

    def fake_run(*args: str, **kw: Any) -> Any:
        if args[:2] == ("agent", "ls"):
            assert kw.get("timeout") == 60
            ls_attempts["n"] += 1
            if ls_attempts["n"] == 1:
                return None  # simulate 20s timeout on first ls
            if run_attempts["n"] == 0:
                return SimpleNamespace(
                    returncode=0,
                    stdout=json.dumps([{"id": cxo_aid, "workspaceId": "ws-cmo"}]),
                    stderr="",
                )
            # On retry after timed-out `paseo run`, daemon now shows the tab created!
            return SimpleNamespace(
                returncode=0,
                stdout=json.dumps([
                    {"id": cxo_aid, "workspaceId": "ws-cmo"},
                    {"id": tab_aid, "workspaceId": "ws-cmo", "labels": {"org.shadow_room": "a1b2c3d4"}},
                ]),
                stderr="",
            )
        if args[0] == "run":
            run_attempts["n"] += 1
            # binding.json MUST exist before `paseo run` fires the first prompt!
            bpath = tmp_path / "rooms" / "a1b2c3d4" / "binding.json"
            assert bpath.is_file()
            assert json.loads(bpath.read_text())["room_id"] == "a1b2c3d4"
            return None  # simulate slow `paseo run` timeout
        return SimpleNamespace(returncode=0, stdout="{}", stderr="")

    monkeypatch.setattr(paseo_ph, "_run", fake_run)
    opened = paseo_ph.open_shadow_tab(
        ph_sid="4beb44a4",
        room_id="a1b2c3d4",
        host="mac",
        lane="cmo",
        owner_sid="cmo11111",
        project="CmoMac1",
        dynamic_path=tmp_path / "dyn.json",
        tabs_dir=tmp_path / "tabs",
        rooms_dir=tmp_path / "rooms",
        locks_dir=locks,
        attempts=3,
        delay_s=0.0,
    )
    assert opened["tab_agent_id"] == tab_aid
    assert ls_attempts["n"] == 3
    assert run_attempts["n"] == 1  # reused existing tab, never spawned a duplicate!
    assert (tmp_path / "tabs" / f"{tab_aid}.json").is_file()


def test_shadow_acp_resolves_binding_json_and_writes_tabs_file_before_first_prompt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sa = _load_shadow_acp()
    room_dir = tmp_path / "rooms" / "a1b2c3d4"
    room_dir.mkdir(parents=True)
    tabs_dir = tmp_path / "tabs"
    cfg = tmp_path / "shadow-rooms.yaml"
    cfg.write_text("rooms:\n  - id: a1b2c3d4\n    host: mac\n", encoding="utf-8")
    (room_dir / "binding.json").write_text(
        json.dumps({"host": "mac", "room_id": "a1b2c3d4", "ph_sid": "4beb44a4"}),
        encoding="utf-8",
    )
    monkeypatch.setattr(sa, "DYNAMIC_SHADOW_ROOMS_PATH", tmp_path / "none.json")

    aid = "eeeeeeee-3333-4000-8000-000000000009"
    resolved = sa.resolve_tab_room(
        "mac",
        str(room_dir),
        tabs_dir=tabs_dir,
        rooms_dir=tmp_path / "rooms",
        config_path=cfg,
        agent_id=aid,
    )
    assert resolved == "a1b2c3d4"
    written = tabs_dir / f"{aid}.json"
    assert written.is_file()
    assert json.loads(written.read_text())["ph_sid"] == "4beb44a4"


def test_paseo_ph_cli_open_shadow_reads_lock_records(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    locks = tmp_path / "locks"
    locks.mkdir()
    (locks / "project_head-4beb44a4.remote").write_text("mac\n", encoding="utf-8")
    (locks / "project_head-4beb44a4.spawned_by").write_text("cxo:cmo:cmo11111\n", encoding="utf-8")
    monkeypatch.setattr(paseo_ph, "LOCKS_DIR", locks)

    captured: dict[str, Any] = {}
    monkeypatch.setattr(
        paseo_ph,
        "open_shadow_tab",
        lambda **kw: (captured.update(kw) or {"tab_agent_id": "tab-ok", "room_id": kw["room_id"]}),
    )

    rc = paseo_ph.main(["open-shadow", "--ph", "4beb44a4", "--room", "a1b2c3d4", "--project", "CmoMac1"])
    assert rc == 0
    assert json.loads(capsys.readouterr().out)["tab_agent_id"] == "tab-ok"
    assert captured == {
        "ph_sid": "4beb44a4",
        "room_id": "a1b2c3d4",
        "host": "mac",
        "lane": "cmo",
        "owner_sid": "cmo11111",
        "project": "CmoMac1",
        "family": "agy",
    }


def test_send_to_ph_reports_missing_org_mesh_dispatch_when_remote_record_exists(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    locks = tmp_path / "locks"
    locks.mkdir()
    (locks / "project_head-4beb44a4.remote").write_text("mac\n", encoding="utf-8")
    monkeypatch.setattr(send_to_cxo, "LOCKS_DIR", locks)
    monkeypatch.setattr(mesh, "enabled", lambda: False)
    from tools import clevel_gate
    monkeypatch.setattr(clevel_gate, "live_lock", lambda *a, **kw: None)

    with pytest.raises(ValueError, match="ORG_MESH_DISPATCH is not set"):
        send_to_cxo._send_to_ph("4beb44a4", "hello")


@pytest.mark.parametrize("already_open", [True, False])
def test_open_shadow_tab_never_makes_a_second_tab(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, already_open: bool
) -> None:
    """Opened again by hand, or timed out on the very last try: the room's live tab is reused."""
    locks = tmp_path / "locks"
    locks.mkdir()
    cxo_aid = "cccccccc-1111-4000-8000-000000000001"
    tab_aid = "eeeeeeee-3333-4000-8000-000000000003"
    other = "dddddddd-2222-4000-8000-000000000002"
    (locks / "cmo-cmo11111.paseo").write_text(cxo_aid + "\n", encoding="utf-8")
    runs = {"n": 0}

    def fake_run(*args: str, **kw: Any) -> Any:
        if args[:2] == ("agent", "ls"):
            # The same PH on ANOTHER room must not be taken for this room's tab.
            rows = [
                {"id": cxo_aid, "workspaceId": "ws-cmo"},
                {"id": other, "labels": {"org.shadow_room": "ffffffff", "org.ph_sid": "4beb44a4"}},
            ]
            if already_open or runs["n"]:
                rows.append({"id": tab_aid, "labels": {"org.shadow_room": "a1b2c3d4"}})
            return SimpleNamespace(returncode=0, stdout=json.dumps(rows), stderr="")
        if args[0] == "run":
            runs["n"] += 1
            return None
        return SimpleNamespace(returncode=0, stdout="{}", stderr="")

    monkeypatch.setattr(paseo_ph, "_run", fake_run)
    opened = paseo_ph.open_shadow_tab(
        ph_sid="4beb44a4", room_id="a1b2c3d4", host="mac", lane="cmo", owner_sid="cmo11111",
        project="CmoMac1", dynamic_path=tmp_path / "dyn.json", tabs_dir=tmp_path / "tabs",
        rooms_dir=tmp_path / "rooms", locks_dir=locks, attempts=1, delay_s=0.0,
    )
    assert opened["tab_agent_id"] == tab_aid
    assert runs["n"] == (0 if already_open else 1)
