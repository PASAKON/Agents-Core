"""Tests for lost-conversation recovery in `tools/ph_brain.py`."""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from tools import ph_brain


@pytest.fixture(autouse=True)
def isolated_ph_hub(monkeypatch, tmp_path):
    from lib import db

    monkeypatch.delenv("ORG_DB_URL", raising=False)
    monkeypatch.delenv("ORG_SHARED_QUOTA_SYNC", raising=False)
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "tasks.db")
    monkeypatch.setattr(ph_brain.ph_state, "host_name", lambda: "contabo")
    monkeypatch.setattr(ph_brain.ph_state, "require_hub", lambda: None)
    ph_brain.ph_state.init()


def _write_snapshot(tmp_path: Path) -> Path:
    snap = tmp_path / "quota-snapshot.json"
    snap.write_text(
        json.dumps(
            {
                "buckets": {
                    "claude": {"weekly_remaining": 0.0, "daily_remaining": 1.0},
                    "agy-claude": {"weekly_remaining": 0.94, "daily_remaining": 0.94},
                    "agy-gemini": {"weekly_remaining": 0.96, "daily_remaining": 0.96},
                }
            }
        ),
        encoding="utf-8",
    )
    return snap


def _seed_state(
    brains_dir: Path,
    *,
    ph_id: str = "d07b3c04",
    project: str = "MoonieX-Option",
    lane: str = "cto",
    conversation_id: str = "05ad40e4-1111-2222-3333-444444444444",
    last_summary: str = "Previous milestone summary",
    turn_count: int = 4,
) -> Path:
    state = ph_brain.load_brain_state(ph_id, brains_dir=brains_dir, fetch_hub=False)
    state.update(
        {
            "project": project,
            "lane": lane,
            "owner": f"{lane}-main",
            "conversation_id": conversation_id,
            "active_model": ph_brain.PRIMARY_MODEL,
            "turn_count": turn_count,
            "last_summary": last_summary,
        }
    )
    return ph_brain.save_brain_state(state, brains_dir=brains_dir)


def _cmd_flag(cmd: list[str], flag: str) -> str | None:
    if flag not in cmd:
        return None
    return cmd[cmd.index(flag) + 1]


def test_conversation_not_found_retries_once_fresh_and_updates_state(monkeypatch, tmp_path):
    brains_dir = tmp_path / "brains"
    snap = _write_snapshot(tmp_path)
    old_id = "05ad40e4-1111-2222-3333-444444444444"
    new_id = "99999999-aaaa-bbbb-cccc-dddddddddddd"
    _seed_state(
        brains_dir,
        ph_id="d07b3c04",
        project="MoonieX-Option",
        lane="cto",
        conversation_id=old_id,
        last_summary="S" * 2500,
        turn_count=4,
    )

    calls: list[list[str]] = []

    def fake_run(cmd, **kwargs):
        calls.append(list(cmd))
        if len(calls) == 1:
            return SimpleNamespace(
                returncode=1,
                stdout="",
                stderr=f'Print mode: conversation "{old_id}" not found\n',
            )
        return SimpleNamespace(
            returncode=0,
            stdout=json.dumps({"conversation_id": new_id, "response": "Re-read STATUS.md and resumed."}),
            stderr="",
        )

    monkeypatch.setattr(ph_brain.subprocess, "run", fake_run)

    res = ph_brain.run_turn(
        ph_id="d07b3c04",
        message="Check worker status",
        brains_dir=brains_dir,
        snapshot_path=snap,
        agy_bin="agy",
        add_dirs=[],
    )

    assert res["ok"] is True
    assert res["model_used"] == ph_brain.PRIMARY_MODEL
    assert res["fallback_triggered"] is False
    assert res["conversation_id"] == new_id
    assert res["response"] == "Re-read STATUS.md and resumed."
    assert len(calls) == 2

    assert _cmd_flag(calls[0], "--model") == ph_brain.PRIMARY_MODEL
    assert _cmd_flag(calls[0], "--conversation") == old_id

    assert _cmd_flag(calls[1], "--model") == ph_brain.PRIMARY_MODEL
    assert "--conversation" not in calls[1]
    retry_prompt = _cmd_flag(calls[1], "-p") or ""
    assert "MoonieX-Option" in retry_prompt
    assert "cto" in retry_prompt
    assert "re-read your STATUS.md" in retry_prompt
    assert "Check worker status" in retry_prompt
    assert ("S" * 2000) in retry_prompt
    assert ("S" * 2001) not in retry_prompt

    saved = ph_brain.load_brain_state("d07b3c04", brains_dir=brains_dir, fetch_hub=False)
    assert saved["lost_conversation_id"] == old_id
    assert saved["conversation_id"] == new_id
    assert saved["turn_count"] == 5


@pytest.mark.parametrize(
    ("stream", "err_text"),
    [
        ("stdout", 'Print mode: conversation "05ad40e4-1111-2222-3333-444444444444" not found\n'),
        ("stderr", "rpc error: GetConversationDetail: conversation 05ad40e4-1111-2222-3333-444444444444 not found locally\n"),
        ("stdout", '{"error":"GetConversationDetail: not found locally","response":""}\n'),
    ],
)
def test_lost_conversation_error_variants_trigger_fresh_retry(monkeypatch, tmp_path, stream, err_text):
    brains_dir = tmp_path / "brains"
    snap = _write_snapshot(tmp_path)
    old_id = "05ad40e4-1111-2222-3333-444444444444"
    new_id = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
    _seed_state(brains_dir, ph_id="d07b3c04", conversation_id=old_id, last_summary="Last checkpoint")

    calls: list[list[str]] = []

    def fake_run(cmd, **kwargs):
        calls.append(list(cmd))
        if len(calls) == 1:
            return SimpleNamespace(
                returncode=1,
                stdout=err_text if stream == "stdout" else "",
                stderr=err_text if stream == "stderr" else "",
            )
        return SimpleNamespace(
            returncode=0,
            stdout=json.dumps({"conversation_id": new_id, "response": "Recovered"}),
            stderr="",
        )

    monkeypatch.setattr(ph_brain.subprocess, "run", fake_run)

    res = ph_brain.run_turn(
        ph_id="d07b3c04",
        message="Continue",
        brains_dir=brains_dir,
        snapshot_path=snap,
        agy_bin="agy",
        add_dirs=[],
    )

    assert res["ok"] is True
    assert len(calls) == 2
    assert _cmd_flag(calls[0], "--model") == ph_brain.PRIMARY_MODEL
    assert _cmd_flag(calls[1], "--model") == ph_brain.PRIMARY_MODEL
    assert "--conversation" not in calls[1]
    saved = ph_brain.load_brain_state("d07b3c04", brains_dir=brains_dir, fetch_hub=False)
    assert saved["lost_conversation_id"] == old_id
    assert saved["conversation_id"] == new_id


def test_lost_conversation_never_retries_more_than_once(monkeypatch, tmp_path):
    brains_dir = tmp_path / "brains"
    snap = _write_snapshot(tmp_path)
    old_id = "05ad40e4-old"
    _seed_state(brains_dir, ph_id="d07b3c04", conversation_id=old_id)

    calls: list[list[str]] = []

    def fake_run(cmd, **kwargs):
        calls.append(list(cmd))
        return SimpleNamespace(
            returncode=1,
            stdout="",
            stderr=f'Print mode: conversation "{old_id}" not found\n',
        )

    monkeypatch.setattr(ph_brain.subprocess, "run", fake_run)

    with pytest.raises(RuntimeError):
        ph_brain.run_turn(
            ph_id="d07b3c04",
            message="Continue",
            brains_dir=brains_dir,
            snapshot_path=snap,
            agy_bin="agy",
            add_dirs=[],
        )

    assert len(calls) == 2
    assert _cmd_flag(calls[0], "--conversation") == old_id
    assert "--conversation" not in calls[1]
    assert _cmd_flag(calls[0], "--model") == ph_brain.PRIMARY_MODEL
    assert _cmd_flag(calls[1], "--model") == ph_brain.PRIMARY_MODEL

    saved = ph_brain.load_brain_state("d07b3c04", brains_dir=brains_dir, fetch_hub=False)
    assert saved["lost_conversation_id"] == old_id
    assert saved["conversation_id"] is None


@pytest.mark.parametrize(
    "stderr_text",
    [
        "RESOURCE_EXHAUSTED 429 Individual quota reached\n",
        "internal error: upstream 502 bad gateway\n",
    ],
)
def test_other_errors_keep_model_fallback_on_same_conversation(monkeypatch, tmp_path, stderr_text):
    brains_dir = tmp_path / "brains"
    snap = _write_snapshot(tmp_path)
    conv_id = "keep-conv-1234"
    _seed_state(brains_dir, ph_id="d07b3c04", project="Alpha", lane="cmo", conversation_id=conv_id)

    calls: list[list[str]] = []

    def fake_run(cmd, **kwargs):
        calls.append(list(cmd))
        if len(calls) == 1:
            return SimpleNamespace(returncode=1, stdout="", stderr=stderr_text)
        return SimpleNamespace(
            returncode=0,
            stdout=json.dumps({"conversation_id": conv_id, "response": "Fallback succeeded"}),
            stderr="",
        )

    monkeypatch.setattr(ph_brain.subprocess, "run", fake_run)

    res = ph_brain.run_turn(
        ph_id="d07b3c04",
        message="Continue on fallback",
        brains_dir=brains_dir,
        snapshot_path=snap,
        agy_bin="agy",
        add_dirs=[],
    )

    assert res["ok"] is True
    assert res["model_used"] == ph_brain.FALLBACK_MODEL
    assert res["fallback_triggered"] is True
    assert res["conversation_id"] == conv_id
    assert len(calls) == 2
    assert _cmd_flag(calls[0], "--model") == ph_brain.PRIMARY_MODEL
    assert _cmd_flag(calls[1], "--model") == ph_brain.FALLBACK_MODEL
    assert _cmd_flag(calls[0], "--conversation") == conv_id
    assert _cmd_flag(calls[1], "--conversation") == conv_id

    saved = ph_brain.load_brain_state("d07b3c04", brains_dir=brains_dir, fetch_hub=False)
    assert saved["conversation_id"] == conv_id
    assert saved.get("lost_conversation_id") is None


def test_fresh_retry_quota_limit_falls_back_to_next_model_without_old_conversation(monkeypatch, tmp_path):
    brains_dir = tmp_path / "brains"
    snap = _write_snapshot(tmp_path)
    old_id = "05ad40e4-old"
    new_id = "fresh-sonnet-999"
    _seed_state(brains_dir, ph_id="d07b3c04", conversation_id=old_id, last_summary="Prior summary")

    calls: list[list[str]] = []

    def fake_run(cmd, **kwargs):
        calls.append(list(cmd))
        if len(calls) == 1:
            return SimpleNamespace(
                returncode=1,
                stdout="",
                stderr=f'Print mode: conversation "{old_id}" not found\n',
            )
        if len(calls) == 2:
            return SimpleNamespace(
                returncode=1,
                stdout="",
                stderr="RESOURCE_EXHAUSTED 429 Individual quota reached\n",
            )
        return SimpleNamespace(
            returncode=0,
            stdout=json.dumps({"conversation_id": new_id, "response": "Recovered on fallback"}),
            stderr="",
        )

    monkeypatch.setattr(ph_brain.subprocess, "run", fake_run)

    res = ph_brain.run_turn(
        ph_id="d07b3c04",
        message="Keep going",
        brains_dir=brains_dir,
        snapshot_path=snap,
        agy_bin="agy",
        add_dirs=[],
    )

    assert res["ok"] is True
    assert res["model_used"] == ph_brain.FALLBACK_MODEL
    assert res["conversation_id"] == new_id
    assert len(calls) == 3
    assert _cmd_flag(calls[0], "--conversation") == old_id
    assert "--conversation" not in calls[1]
    assert "--conversation" not in calls[2]
    assert "re-read your STATUS.md" in (_cmd_flag(calls[2], "-p") or "")

    saved = ph_brain.load_brain_state("d07b3c04", brains_dir=brains_dir, fetch_hub=False)
    assert saved["lost_conversation_id"] == old_id
    assert saved["conversation_id"] == new_id


def test_healthy_reply_mentioning_not_found_does_not_reseed(monkeypatch, tmp_path):
    brains_dir = tmp_path / "brains"
    snap = _write_snapshot(tmp_path)
    conv_id = "healthy-conv-1"
    _seed_state(brains_dir, ph_id="d07b3c04", conversation_id=conv_id)

    calls: list[list[str]] = []

    def fake_run(cmd, **kwargs):
        calls.append(list(cmd))
        return SimpleNamespace(
            returncode=0,
            stdout=json.dumps(
                {
                    "conversation_id": conv_id,
                    "response": 'Investigated old log: Print mode: conversation "abc" not found.',
                }
            ),
            stderr="",
        )

    monkeypatch.setattr(ph_brain.subprocess, "run", fake_run)

    res = ph_brain.run_turn(
        ph_id="d07b3c04",
        message="Summarize findings",
        brains_dir=brains_dir,
        snapshot_path=snap,
        agy_bin="agy",
        add_dirs=[],
    )

    assert res["ok"] is True
    assert len(calls) == 1
    assert res["conversation_id"] == conv_id
    saved = ph_brain.load_brain_state("d07b3c04", brains_dir=brains_dir, fetch_hub=False)
    assert saved["conversation_id"] == conv_id
    assert saved.get("lost_conversation_id") is None
