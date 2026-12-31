"""Tests for #142 AGY Cortex trajectory auto-healer & proactive ph_fresh rotator."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from tools import agy_permit, ph_cortex_guard


def _seed_ph_locks(
    locks: Path,
    brain: Path,
    *,
    sid: str,
    project: str,
    agent_id: str,
    conv_id: str,
    transcript_lines: list[dict],
) -> None:
    locks.mkdir(parents=True, exist_ok=True)
    (locks / f"project_head-{sid}.paseo").write_text(f"{agent_id}\n", encoding="utf-8")
    (locks / f"project_head-{sid}.project").write_text(f"{project}\n", encoding="utf-8")
    (locks / f"project_head-{sid}.spawned_by").write_text("cto:c93d9ff5\n", encoding="utf-8")
    (locks / f"project_head-{sid}.agy_conv").write_text(
        json.dumps({"conversation_id": conv_id, "owner_pid": 12345, "owner_start": "999"}) + "\n",
        encoding="utf-8",
    )
    tdir = brain / conv_id / ".system_generated" / "logs"
    tdir.mkdir(parents=True, exist_ok=True)
    (tdir / "transcript.jsonl").write_text(
        "\n".join(json.dumps(x) for x in transcript_lines) + "\n",
        encoding="utf-8",
    )


def test_handoff_quoting_an_old_error_does_not_rotate_a_healthy_room(tmp_path: Path):
    error = "expected tool step at index 6145, got CORTEX_STEP_TYPE_ERROR_MESSAGE"
    locks = tmp_path / "locks"
    brain = tmp_path / "brain"
    _seed_ph_locks(
        locks, brain, sid="42d94121", project="CtoTools",
        agent_id="fee48401-f5bf-4a9b-ac90-ffc8ca62726d", conv_id="fresh",
        transcript_lines=[
            {"step_index": 3, "type": "GENERIC", "content": f"Error snippet: {error}"},
            {"step_index": 19, "type": "PLANNER_RESPONSE", "content": "Done"},
        ],
    )
    info = {"status": "idle", "lastMessage": error}
    result = ph_cortex_guard.inspect_ph("42d94121", locks_dir=locks, brain_dir=brain, inspect_fn=lambda _: info)
    assert result["action_needed"] == "none"
    assert result["max_step_index"] == 19
    info["lastError"] = error
    result = ph_cortex_guard.inspect_ph("42d94121", locks_dir=locks, brain_dir=brain, inspect_fn=lambda _: info)
    assert result["action_needed"] == "auto_heal"


def test_auto_heals_cortex_step_type_error_even_when_wedged_running(tmp_path: Path):
    locks = tmp_path / "state" / "locks"
    brain = tmp_path / "brain"
    sid = "42d94121"
    _seed_ph_locks(
        locks,
        brain,
        sid=sid,
        project="CtoTools",
        agent_id="fee48401-f5bf-4a9b-ac90-ffc8ca62726d",
        conv_id="39e35c84-810c-4c02-881a-2499302a5539",
        transcript_lines=[
            {"step_index": 6144, "type": "PLANNER_RESPONSE"},
            {
                "step_index": 6145,
                "type": "ERROR",
                "content": "agent executor error: expected tool step at index 6145, got CORTEX_STEP_TYPE_ERROR_MESSAGE",
            },
        ],
    )

    def fake_inspect(aid: str) -> dict:
        return {"id": aid, "status": "running", "archived": False}

    fresh_calls: list[dict] = []
    notified: list[dict] = []

    def fake_fresh(s: str, prompt_file: Path, *, status_file: Path, locks_dir: Path, root: Path, allow_error_stop: bool = False) -> dict:
        assert status_file.is_file()
        assert prompt_file.is_file()
        fresh_calls.append({"sid": s, "allow_error_stop": allow_error_stop})
        return {
            "sid": s,
            "project": "CtoTools",
            "workspace": "ws-cto",
            "old_agent": "fee48401-f5bf-4a9b-ac90-ffc8ca62726d",
            "new_agent": "newagent-1111-2222-3333-444444444444",
            "status_file": str(status_file),
        }

    res = ph_cortex_guard.auto_heal_or_rotate_all(
        locks_dir=locks,
        brain_dir=brain,
        root=tmp_path,
        threshold=2800,
        inspect_fn=fake_inspect,
        fresh_fn=fake_fresh,
        notify_fn=lambda s, lk, out: notified.append(out),
    )
    assert res["error_count"] == 0
    assert res["rotated_count"] == 1
    assert fresh_calls == [{"sid": sid, "allow_error_stop": True}]
    assert notified[0]["action_needed"] == "auto_heal"
    assert notified[0]["max_step_index"] == 6145


def test_proactive_rotation_rotates_idle_above_threshold_but_never_interrupts_healthy_running(tmp_path: Path):
    locks = tmp_path / "state" / "locks"
    brain = tmp_path / "brain"
    sid_idle = "19240a71"
    sid_busy = "aaaaaaaa"
    _seed_ph_locks(
        locks,
        brain,
        sid=sid_idle,
        project="CtoDesk",
        agent_id="e9b2726d-2059-4e0c-bc5e-3873d0948bb1",
        conv_id="9ea899fe-2da9-42ef-9626-57cac7414bd2",
        transcript_lines=[{"step_index": 3100, "type": "PLANNER_RESPONSE"}],
    )
    _seed_ph_locks(
        locks,
        brain,
        sid=sid_busy,
        project="CtoBusy",
        agent_id="bbbbbbbb-2059-4e0c-bc5e-3873d0948bb1",
        conv_id="cccccccc-2da9-42ef-9626-57cac7414bd2",
        transcript_lines=[{"step_index": 3500, "type": "PLANNER_RESPONSE"}],
    )

    def fake_inspect(aid: str) -> dict:
        if aid.startswith("e9b2726d"):
            return {"id": aid, "status": "idle", "archived": False}
        return {"id": aid, "status": "running", "archived": False}

    fresh_calls: list[dict] = []

    def fake_fresh(s: str, prompt_file: Path, *, status_file: Path, locks_dir: Path, root: Path, allow_error_stop: bool = False) -> dict:
        fresh_calls.append({"sid": s, "allow_error_stop": allow_error_stop})
        return {
            "sid": s,
            "project": "CtoDesk",
            "workspace": "ws-cto",
            "old_agent": "e9b2726d-2059-4e0c-bc5e-3873d0948bb1",
            "new_agent": "freshdesk-1111-2222-3333-444444444444",
            "status_file": str(status_file),
        }

    res = ph_cortex_guard.auto_heal_or_rotate_all(
        locks_dir=locks,
        brain_dir=brain,
        root=tmp_path,
        threshold=2800,
        inspect_fn=fake_inspect,
        fresh_fn=fake_fresh,
        notify_fn=lambda *_a: None,
    )
    assert res["error_count"] == 0
    assert res["rotated_count"] == 1
    assert fresh_calls == [{"sid": sid_idle, "allow_error_stop": False}]
    busy_row = next(r for r in res["scanned"] if r["sid"] == sid_busy)
    assert busy_row["action_needed"] == "none"
    assert "above_threshold_but_busy" in busy_row["reason"]


def test_agy_permit_allows_clevel_ph_fresh_and_ph_cortex_guard_only():
    cwd = str(agy_permit.ROOT)
    assert (
        agy_permit.refusal(
            "run_command",
            {"CommandLine": "bash scripts/hub/org-python.sh -m tools.ph_fresh 42d94121 --prompt-file docs/plans/ctotools-STATUS.md"},
            cwd,
            "cto",
        )
        is None
    )
    assert (
        agy_permit.refusal(
            "run_command",
            {"CommandLine": "bash scripts/hub/org-python.sh -m tools.ph_cortex_guard scan --json"},
            cwd,
            "cto",
        )
        is None
    )
    assert (
        agy_permit.refusal(
            "run_command",
            {"CommandLine": "bash scripts/hub/org-python.sh -m tools.ph_fresh 42d94121 --prompt-file docs/plans/ctotools-STATUS.md"},
            cwd,
            "project_head",
        )
        is not None
    )


def _age_file(path: Path, hours_ago: float, now_ts: float) -> None:
    import os
    ts = now_ts - (hours_ago * 3600.0)
    os.utime(path, (ts, ts))


def test_sweep_idle_ephemeral_phs_closes_only_stale_non_standing(tmp_path: Path):
    locks = tmp_path / "state" / "locks"
    brain = tmp_path / "brain"
    now_ts = 1_800_000_000.0

    # 1. Idle >24h ephemeral PH (4beb44a4 CmoFlowBroll) -> MUST close + clean remnants
    _seed_ph_locks(
        locks,
        brain,
        sid="4beb44a4",
        project="CmoFlowBroll",
        agent_id="11111111-2222-3333-4444-555555555555",
        conv_id="aaaa1111-2222-3333-4444-555555555555",
        transcript_lines=[{"step_index": 100, "type": "PLANNER_RESPONSE"}],
    )
    (locks / "project_head-4beb44a4.remote").write_text("winbox\n", encoding="utf-8")
    (locks / "project_head-4beb44a4.host").write_text("winbox\n", encoding="utf-8")
    for p in locks.glob("project_head-4beb44a4.*"):
        _age_file(p, 30.0, now_ts)
    _age_file(
        brain / "aaaa1111-2222-3333-4444-555555555555" / ".system_generated" / "logs" / "transcript.jsonl",
        30.0,
        now_ts,
    )

    # 2. All 5 standing PH SIDs idle >48h -> MUST NEVER close
    for standing_sid in ("19240a71", "42d94121", "9981093b", "30807fdd", "7d219706"):
        _seed_ph_locks(
            locks,
            brain,
            sid=standing_sid,
            project=f"Stand{standing_sid}",
            agent_id=f"{standing_sid}-2222-3333-4444-555555555555",
            conv_id=f"conv{standing_sid[:4]}-2222-3333-4444-555555555555",
            transcript_lines=[{"step_index": 10, "type": "PLANNER_RESPONSE"}],
        )
        for p in locks.glob(f"project_head-{standing_sid}.*"):
            _age_file(p, 60.0, now_ts)
        _age_file(
            brain / f"conv{standing_sid[:4]}-2222-3333-4444-555555555555" / ".system_generated" / "logs" / "transcript.jsonl",
            60.0,
            now_ts,
        )

    # 3. Standing project name idle >48h -> MUST NEVER close
    _seed_ph_locks(
        locks,
        brain,
        sid="deadbeef",
        project="ProjectManager",
        agent_id="22222222-2222-3333-4444-555555555555",
        conv_id="bbbb1111-2222-3333-4444-555555555555",
        transcript_lines=[{"step_index": 10, "type": "PLANNER_RESPONSE"}],
    )
    for p in locks.glob("project_head-deadbeef.*"):
        _age_file(p, 60.0, now_ts)
    _age_file(
        brain / "bbbb1111-2222-3333-4444-555555555555" / ".system_generated" / "logs" / "transcript.jsonl",
        60.0,
        now_ts,
    )

    # 4. Running ephemeral PH idle >48h -> MUST NEVER close
    _seed_ph_locks(
        locks,
        brain,
        sid="cafebabe",
        project="EphemeralBusy",
        agent_id="33333333-2222-3333-4444-555555555555",
        conv_id="cccc1111-2222-3333-4444-555555555555",
        transcript_lines=[{"step_index": 10, "type": "PLANNER_RESPONSE"}],
    )
    for p in locks.glob("project_head-cafebabe.*"):
        _age_file(p, 60.0, now_ts)
    _age_file(
        brain / "cccc1111-2222-3333-4444-555555555555" / ".system_generated" / "logs" / "transcript.jsonl",
        60.0,
        now_ts,
    )

    # 5. Orphan .remote >24h with no .paseo/.uuid -> cleaned
    orphan_rem = locks / "project_head-f00dbabe.remote"
    orphan_host = locks / "project_head-f00dbabe.host"
    orphan_rem.write_text("mac\n", encoding="utf-8")
    orphan_host.write_text("mac\n", encoding="utf-8")
    _age_file(orphan_rem, 30.0, now_ts)

    closed: list[str] = []

    def fake_inspect(aid: str) -> dict:
        if aid.startswith("33333333"):
            return {"id": aid, "status": "running", "archived": False}
        return {"id": aid, "status": "idle", "archived": False}

    def fake_close(s: str) -> dict:
        closed.append(s)
        return {"closed": True, "verified": True, "ph_sid": s}

    actions = ph_cortex_guard.sweep_idle_ephemeral_phs(
        locks_dir=locks,
        brain_dir=brain,
        now_ts=now_ts,
        inspect_fn=fake_inspect,
        closer_fn=fake_close,
    )
    assert closed == ["4beb44a4"]
    assert not (locks / "project_head-4beb44a4.remote").exists()
    assert not (locks / "project_head-4beb44a4.host").exists()
    assert not (locks / "project_head-4beb44a4.paseo").exists()
    assert not orphan_rem.exists()
    assert not orphan_host.exists()
    by_sid = {a["sid"]: a["action"] for a in actions}
    assert by_sid == {
        "4beb44a4": "closed_idle_ephemeral",
        "f00dbabe": "cleaned_orphan_remote",
    }
