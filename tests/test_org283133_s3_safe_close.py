"""Tests for ORG-283133 slice S3: safe, verified close of remote Paseo PH rooms.

All edges (Paseo CLI, mesh dispatch, locks, handoff files) are faked in tmp_path.
Covers probes 4, 4c, 5, 5b, 5c from state/ph-briefs/org-283133-probes.py plus
already-archived, lost-reply retry, double close, local-only tab, local archive
failure retry, CLI exit codes, and handoff survival in every case.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from lib import mesh  # noqa: E402
from tools import node_dispatch as nd, paseo_names, paseo_ph  # noqa: E402

AID = "3e19c142-7e4a-436b-b5e3-896e0ad7ed70"
PH_SID = "aaaaaaaa"
HUB_SID = "bbbbbbbb"
TAB_AID = "dddddddd-2222-4000-8000-000000000002"


def _seed_remote(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, with_owner: bool = True, with_paseo: bool = True) -> tuple[Path, Path]:
    locks = tmp_path / "locks"
    handoff_dir = tmp_path / "state" / "handoff"
    locks.mkdir(parents=True, exist_ok=True)
    handoff_dir.mkdir(parents=True, exist_ok=True)
    if with_paseo:
        (locks / f"project_head-{PH_SID}.paseo").write_text(AID + "\n", encoding="utf-8")
    if with_owner:
        (locks / f"project_head-{PH_SID}.spawned_by").write_text("cxo:cto:c93d9ff5\n", encoding="utf-8")
    handoff = handoff_dir / f"project_head-{PH_SID}.md"
    handoff.write_text("handover notes\n", encoding="utf-8")
    monkeypatch.setattr(paseo_ph, "ROOT", tmp_path)
    monkeypatch.setattr(paseo_ph, "LOCKS_DIR", locks)
    monkeypatch.setattr(nd.subprocess, "run", lambda *_a, **_kw: SimpleNamespace(returncode=0))
    return locks, handoff


def _seed_hub(
    tmp_path: Path,
    *,
    with_host: bool = True,
    with_owner: bool = True,
    with_tab: bool = True,
    home_row: bool = False,
    room_id: str = "r1111111",
) -> dict[str, Path]:
    locks = tmp_path / "locks"
    tabs = tmp_path / "tabs"
    rooms = tmp_path / "rooms"
    locks.mkdir(parents=True, exist_ok=True)
    tabs.mkdir(parents=True, exist_ok=True)
    (rooms / room_id).mkdir(parents=True, exist_ok=True)
    dyn = tmp_path / "dyn.json"
    dyn.write_text(
        json.dumps({"rooms": [{"id": room_id, "ph_sid": HUB_SID, "host": "winbox" if with_host else "", "owner_role": "cto" if with_owner else "", "owner_sid": "c93d9ff5" if with_owner else ""}]}),
        encoding="utf-8",
    )
    if with_host:
        (locks / f"project_head-{HUB_SID}.remote").write_text("winbox\n", encoding="utf-8")
    if with_owner:
        (locks / f"project_head-{HUB_SID}.spawned_by").write_text("cxo:cto:c93d9ff5\n", encoding="utf-8")
    if with_tab:
        (tabs / f"{TAB_AID}.json").write_text(
            json.dumps({
                "room_id": room_id,
                "ph_sid": HUB_SID,
                "workspace_id": "ws-ph-row",
                "home_row": home_row,
            }),
            encoding="utf-8",
        )
    return {
        "dynamic_path": dyn,
        "tabs_dir": tabs,
        "rooms_dir": rooms,
        "locks_dir": locks,
        "config_path": tmp_path / "missing.yaml",
    }


@pytest.mark.parametrize("rc,rows_stdout", [
    (1, json.dumps([{"id": AID, "workspaceId": "ws-1"}])),   # exit 1, still listed active
    (None, json.dumps([{"id": AID, "workspaceId": "ws-1"}])),  # timeout, still listed active
    (1, None),                                                # exit 1, unreadable agent list
    (None, None),                                             # timeout, unreadable agent list
])
def test_remote_close_failure_raises_and_keeps_all_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, rc: int | None, rows_stdout: str | None
) -> None:
    locks, handoff = _seed_remote(tmp_path, monkeypatch)

    def fake_run(*args: str, **_kw: Any) -> Any:
        if args[:2] == ("agent", "ls"):
            if rows_stdout is None:
                return None
            return SimpleNamespace(returncode=0, stdout=rows_stdout, stderr="")
        if args[:2] == ("agent", "archive"):
            return None if rc is None else SimpleNamespace(returncode=rc, stdout="", stderr="boom")
        return SimpleNamespace(returncode=0, stdout="[]", stderr="")

    monkeypatch.setattr(paseo_ph, "_run", fake_run)
    with pytest.raises(nd.Failure):
        nd.verb_close_paseo_ph("cto", "c93d9ff5", PH_SID)
    assert (locks / f"project_head-{PH_SID}.paseo").is_file()
    assert (locks / f"project_head-{PH_SID}.spawned_by").is_file()
    assert not (locks / f"project_head-{PH_SID}.closed").exists()
    assert handoff.is_file()


def test_remote_close_already_archived_proves_and_preserves_handoff(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    locks, handoff = _seed_remote(tmp_path, monkeypatch)

    def fake_run(*args: str, **_kw: Any) -> Any:
        if args[:2] == ("agent", "ls"):
            return SimpleNamespace(returncode=0, stdout="[]", stderr="")  # room no longer unarchived
        if args[:2] == ("agent", "archive"):
            return SimpleNamespace(returncode=1, stdout="", stderr="already archived")
        return SimpleNamespace(returncode=0, stdout="[]", stderr="")

    monkeypatch.setattr(paseo_ph, "_run", fake_run)
    res = nd.verb_close_paseo_ph("cto", "c93d9ff5", PH_SID)
    assert res["closed"] is True
    assert res["verified"] is True
    assert res["already"] is False
    assert res["handoff"] == str(handoff)
    assert handoff.is_file()
    assert not (locks / f"project_head-{PH_SID}.paseo").exists()
    assert not (locks / f"project_head-{PH_SID}.spawned_by").exists()
    closed_rec = json.loads((locks / f"project_head-{PH_SID}.closed").read_text(encoding="utf-8"))
    assert closed_rec["owner"] == "cxo:cto:c93d9ff5"
    assert closed_rec["closed_at"]


def test_remote_close_wrong_owner_and_double_close_and_lost_reply(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    locks, handoff = _seed_remote(tmp_path, monkeypatch)
    archive_calls = 0

    def fake_run(*args: str, **_kw: Any) -> Any:
        nonlocal archive_calls
        if args[:2] == ("agent", "archive"):
            archive_calls += 1
            return SimpleNamespace(returncode=0, stdout="{}", stderr="")
        return SimpleNamespace(returncode=0, stdout="[]", stderr="")

    monkeypatch.setattr(paseo_ph, "_run", fake_run)
    with pytest.raises(nd.Refusal, match="owner mismatch"):
        nd.verb_close_paseo_ph("cmo", "e785343f", PH_SID)
    assert (locks / f"project_head-{PH_SID}.paseo").is_file()
    assert handoff.is_file()
    assert archive_calls == 0

    # Real close succeeds (simulate reply lost before caller sees it)
    r1 = nd.verb_close_paseo_ph("cto", "c93d9ff5", PH_SID)
    assert r1["closed"] is True and r1["verified"] is True and r1["already"] is False
    assert r1["handoff"] == str(handoff)
    assert archive_calls == 1
    assert handoff.is_file()

    # Retry by same owner (lost reply / double close) -> closed + verified + already=True, no re-archive
    r2 = nd.verb_close_paseo_ph("cto", "c93d9ff5", PH_SID)
    assert r2["closed"] is True and r2["verified"] is True and r2["already"] is True
    assert r2["handoff"] == str(handoff)
    assert archive_calls == 1
    assert handoff.is_file()

    # Another owner trying after close -> refused
    with pytest.raises(nd.Refusal, match="owner mismatch"):
        nd.verb_close_paseo_ph("cmo", "e785343f", PH_SID)


def test_remote_close_missing_owner_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    locks, handoff = _seed_remote(tmp_path, monkeypatch, with_owner=False)
    monkeypatch.setattr(paseo_ph, "_run", lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("must not archive")))
    with pytest.raises(nd.Refusal, match="no owner record"):
        nd.verb_close_paseo_ph("cto", "c93d9ff5", PH_SID)
    assert (locks / f"project_head-{PH_SID}.paseo").is_file()
    assert handoff.is_file()


def test_hub_close_keeps_route_and_writes_closing_marker_on_failure_and_unverified(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = _seed_hub(tmp_path)
    monkeypatch.setattr(paseo_ph, "_run", lambda *_a, **_kw: SimpleNamespace(returncode=0, stdout="{}", stderr=""))

    # 5: remote returns ok: false
    monkeypatch.setattr(mesh, "dispatch", lambda *_a, **_kw: {"ok": False, "error": "refused"})
    r1 = paseo_ph.close_shadow_ph(HUB_SID, **paths)
    assert r1["closed"] is False
    assert (paths["locks_dir"] / f"project_head-{HUB_SID}.remote").is_file()
    assert (paths["locks_dir"] / f"project_head-{HUB_SID}.spawned_by").is_file()
    assert (paths["tabs_dir"] / f"{TAB_AID}.json").is_file()
    assert (paths["rooms_dir"] / "r1111111").is_dir()
    m1 = json.loads((paths["locks_dir"] / f"project_head-{HUB_SID}.closing").read_text(encoding="utf-8"))
    assert m1["attempts"] == 1 and "refused" in m1["last_error"] and m1["updated_at"]

    # old host reply without verified: true counts as unproven
    monkeypatch.setattr(mesh, "dispatch", lambda *_a, **_kw: {"ok": True, "result": {"closed": True}})
    r2 = paseo_ph.close_shadow_ph(HUB_SID, **paths)
    assert r2["closed"] is False
    assert "unverified" in r2["reason"]
    assert (paths["locks_dir"] / f"project_head-{HUB_SID}.remote").is_file()
    m2 = json.loads((paths["locks_dir"] / f"project_head-{HUB_SID}.closing").read_text(encoding="utf-8"))
    assert m2["attempts"] == 2

    # 5c: host unreachable -> does not lose route, increments attempts
    def asleep(*_a: Any, **_kw: Any) -> Any:
        raise mesh.MeshUnreachable("asleep")

    monkeypatch.setattr(mesh, "dispatch", asleep)
    r3 = paseo_ph.close_shadow_ph(HUB_SID, **paths)
    assert r3["closed"] is False
    assert "MeshUnreachable" in r3["reason"]
    assert (paths["locks_dir"] / f"project_head-{HUB_SID}.remote").is_file()
    m3 = json.loads((paths["locks_dir"] / f"project_head-{HUB_SID}.closing").read_text(encoding="utf-8"))
    assert m3["attempts"] == 3


def test_hub_close_refuses_missing_owner_missing_host_and_local_only_tab(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(*_a: Any, **_kw: Any) -> Any:
        raise AssertionError("mesh must not be called")

    monkeypatch.setattr(mesh, "dispatch", boom)
    monkeypatch.setattr(paseo_ph, "_run", lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("must not archive")))

    # 5b: missing owner
    p_no_owner = _seed_hub(tmp_path / "no_owner", with_owner=False)
    r_owner = paseo_ph.close_shadow_ph(HUB_SID, **p_no_owner)
    assert r_owner["closed"] is False and r_owner["reason"] == "missing_owner"
    assert (p_no_owner["locks_dir"] / f"project_head-{HUB_SID}.remote").is_file()
    assert not (p_no_owner["locks_dir"] / f"project_head-{HUB_SID}.closing").exists()

    # missing host with no tab
    p_no_host = _seed_hub(tmp_path / "no_host", with_host=False, with_tab=False)
    r_host = paseo_ph.close_shadow_ph(HUB_SID, **p_no_host)
    assert r_host["closed"] is False and r_host["reason"] == "missing_host"
    assert not (p_no_host["locks_dir"] / f"project_head-{HUB_SID}.closing").exists()

    # local-only tab (no host, has local tab binding) -> explicit case, never silent pass
    p_local = _seed_hub(tmp_path / "local_only", with_host=False, with_tab=True)
    r_local = paseo_ph.close_shadow_ph(HUB_SID, **p_local)
    assert r_local["closed"] is False and r_local.get("local_only") is True
    assert (p_local["tabs_dir"] / f"{TAB_AID}.json").is_file()
    assert not (p_local["locks_dir"] / f"project_head-{HUB_SID}.closing").exists()


def test_hub_close_local_tab_archive_fails_then_retries_without_reclosing_remote(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = _seed_hub(tmp_path, home_row=True)
    dispatch_calls: list[tuple[Any, ...]] = []

    def fake_dispatch(*a: Any, **_kw: Any) -> dict[str, Any]:
        dispatch_calls.append(a)
        return {"ok": True, "result": {"closed": True, "verified": True, "handoff": "/h/ph.md"}}

    monkeypatch.setattr(mesh, "dispatch", fake_dispatch)

    # First try: remote verified, local agent archive fails
    monkeypatch.setattr(paseo_ph, "_run", lambda *_a, **_kw: SimpleNamespace(returncode=1, stdout="", stderr="busy"))
    r1 = paseo_ph.close_shadow_ph(HUB_SID, **paths)
    assert r1["closed"] is False and r1["remote_verified"] is True
    assert len(dispatch_calls) == 1
    assert (paths["tabs_dir"] / f"{TAB_AID}.json").is_file()
    assert (paths["locks_dir"] / f"project_head-{HUB_SID}.remote").is_file()
    assert (paths["locks_dir"] / f"project_head-{HUB_SID}.closing").is_file()

    # Second try: agent archive succeeds, workspace archive fails
    def ws_fail(*args: str, **_kw: Any) -> Any:
        if args[:2] == ("workspace", "archive"):
            return SimpleNamespace(returncode=1, stdout="", stderr="ws busy")
        return SimpleNamespace(returncode=0, stdout="{}", stderr="")

    monkeypatch.setattr(paseo_ph, "_run", ws_fail)
    r2 = paseo_ph.close_shadow_ph(HUB_SID, **paths)
    assert r2["closed"] is False and r2["remote_verified"] is True
    assert len(dispatch_calls) == 1  # did not re-call remote after verified close

    # Third try: workspace archive succeeds -> full local cleanup, skips agent archive since already done
    archive_ops: list[tuple[str, ...]] = []

    def all_ok(*args: str, **_kw: Any) -> Any:
        archive_ops.append(args[:2])
        return SimpleNamespace(returncode=0, stdout="{}", stderr="")

    monkeypatch.setattr(paseo_ph, "_run", all_ok)
    r3 = paseo_ph.close_shadow_ph(HUB_SID, **paths)
    assert r3["closed"] is True and r3["verified"] is True and r3["handoff"] == "/h/ph.md"
    assert ("workspace", "archive") in archive_ops
    assert ("agent", "archive") not in archive_ops
    assert not (paths["tabs_dir"] / f"{TAB_AID}.json").exists()
    assert not (paths["locks_dir"] / f"project_head-{HUB_SID}.remote").exists()
    assert not (paths["locks_dir"] / f"project_head-{HUB_SID}.spawned_by").exists()
    assert not (paths["locks_dir"] / f"project_head-{HUB_SID}.closing").exists()


def test_close_shadow_cli_exits_nonzero_when_not_closed(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr(paseo_ph, "close_shadow_ph", lambda _sid: {"closed": False, "reason": "remote_unverified"})
    rc_fail = paseo_ph.main(["close-shadow", "--ph", HUB_SID])
    assert rc_fail != 0
    assert json.loads(capsys.readouterr().out)["closed"] is False

    monkeypatch.setattr(paseo_ph, "close_shadow_ph", lambda _sid: {"closed": True, "verified": True})
    rc_ok = paseo_ph.main(["close-shadow", "--ph", HUB_SID])
    assert rc_ok == 0
    assert json.loads(capsys.readouterr().out)["closed"] is True
