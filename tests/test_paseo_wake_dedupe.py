"""Tests for Paseo queued-wake dedupe and refusing AGY `schedule` in rooms."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools import agy_permit, paseo_ph  # noqa: E402


def _cp(stdout: str = "", rc: int = 0) -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess(args=[], returncode=rc, stdout=stdout, stderr="")


def _setup_room(tmp_path: Path, role: str = "coo", sid: str = "4da7cfa6", aid: str = "11111111-2222-3333-4444-555555555555"):
    ldir = tmp_path / "state" / "locks"
    ldir.mkdir(parents=True, exist_ok=True)
    (ldir / f"{role}-{sid}.paseo").write_text(aid + "\n", encoding="utf-8")
    return ldir, aid


def test_agy_permit_refuses_schedule_tool():
    assert agy_permit.covers("schedule") is True
    msg = agy_permit.refusal("schedule", {"Prompt": "x", "DurationSeconds": 60}, str(ROOT), "coo")
    assert msg is not None
    assert msg.startswith("Refused by rule:")
    assert "schedule tool holds a Paseo room 'running'" in msg


def test_wake_detail_dedupes_while_running_and_resends_after_turn_advances(tmp_path: Path, monkeypatch):
    ldir, aid = _setup_room(tmp_path)
    inbox = tmp_path / "state" / "inbox" / "coo-4da7cfa6"
    inbox.mkdir(parents=True, exist_ok=True)
    (inbox / "20261229T000000Z-cto-c93d9ff5.json").write_text(
        json.dumps({"body": "unread letter"}), encoding="utf-8"
    )

    state = {"status": "running", "updatedAt": "2026-12-29T08:00:00Z"}
    sent: list[tuple[str, ...]] = []

    def fake_run(*args: str, timeout: float = 20):
        if args[:2] == ("agent", "inspect"):
            return _cp(json.dumps({"Status": state["status"], "updatedAt": state["updatedAt"]}))
        if args[:2] == ("agent", "send"):
            sent.append(args)
            return _cp("{}")
        raise AssertionError(f"unexpected call: {args}")

    monkeypatch.setattr(paseo_ph, "_run", fake_run)

    # 11 wake nudges while running on the same turn -> exactly 1 `agent send`.
    results = [
        paseo_ph.wake_detail("4da7cfa6", "[New message from CTO]", locks_dir=ldir, role="coo")
        for _ in range(11)
    ]
    assert len(sent) == 1
    assert results[0]["woke"] is True
    assert results[0].get("deduped") is None
    assert all(r["woke"] is True and r.get("deduped") is True for r in results[1:])
    assert (ldir / f".paseo-wake-queued-{aid}.json").is_file()

    # updatedAt advancing mid-turn WITHOUT mailbox.drain() must stay deduped.
    state["updatedAt"] = "2026-12-29T08:05:00Z"
    r_mid = paseo_ph.wake_detail("4da7cfa6", "[New message from CTO]", locks_dir=ldir, role="coo")
    assert r_mid["woke"] is True and r_mid.get("deduped") is True
    assert len(sent) == 1

    # Once mailbox.drain() runs (turn boundary), next wake sends again even while still running.
    from lib import mailbox
    mailbox.drain("coo", "4da7cfa6", root=tmp_path / "state" / "inbox")
    (inbox / "20261229T080500Z-cto-c93d9ff5.json").write_text(
        json.dumps({"body": "second unread letter"}), encoding="utf-8"
    )
    r_adv = paseo_ph.wake_detail("4da7cfa6", "[New message from CTO]", locks_dir=ldir, role="coo")
    assert r_adv["woke"] is True and r_adv.get("deduped") is None
    assert len(sent) == 2

    # Once status transitions to idle, marker is cleared and wake sends again.
    state["status"] = "idle"
    r_idle = paseo_ph.wake_detail("4da7cfa6", "[New message from CTO]", locks_dir=ldir, role="coo")
    assert r_idle["woke"] is True and r_idle.get("deduped") is None
    assert len(sent) == 3
    assert not (ldir / f".paseo-wake-queued-{aid}.json").exists()


def test_wake_detail_skips_when_local_inbox_empty_and_clears_marker(tmp_path: Path, monkeypatch):
    ldir, aid = _setup_room(tmp_path)
    inbox = tmp_path / "state" / "inbox" / "coo-4da7cfa6"
    inbox.mkdir(parents=True, exist_ok=True)
    marker = ldir / f".paseo-wake-queued-{aid}.json"
    marker.write_text(json.dumps({"updated_at": "2026-12-29T08:00:00Z"}), encoding="utf-8")

    calls: list[tuple[str, ...]] = []

    def fake_run(*args: str, timeout: float = 20):
        calls.append(args)
        return _cp(json.dumps({"Status": "idle"}))

    monkeypatch.setattr(paseo_ph, "_run", fake_run)

    res = paseo_ph.wake_detail("4da7cfa6", "[New message from CTO]", locks_dir=ldir, role="coo")
    assert res == {
        "woke": True,
        "deduped": True,
        "reason": "inbox_empty",
        "stuck_since": None,
        "agent_id": aid,
        "reloaded": False,
        "error": None,
    }
    assert calls == []
    assert not marker.exists()


def test_wake_detail_non_wake_prompt_not_deduped_or_skipped(tmp_path: Path, monkeypatch):
    ldir, aid = _setup_room(tmp_path)
    inbox = tmp_path / "state" / "inbox" / "coo-4da7cfa6"
    inbox.mkdir(parents=True, exist_ok=True)
    marker = ldir / f".paseo-wake-queued-{aid}.json"
    marker.write_text(json.dumps({"updated_at": "2026-12-29T08:00:00Z"}), encoding="utf-8")

    sent: list[tuple[str, ...]] = []

    def fake_run(*args: str, timeout: float = 20):
        if args[:2] == ("agent", "inspect"):
            return _cp(json.dumps({"Status": "running", "updatedAt": "2026-12-29T08:00:00Z"}))
        if args[:2] == ("agent", "send"):
            sent.append(args)
            return _cp("{}")
        raise AssertionError(f"unexpected call: {args}")

    monkeypatch.setattr(paseo_ph, "_run", fake_run)

    res = paseo_ph.wake_detail("4da7cfa6", "Direct user prompt", locks_dir=ldir, role="coo")
    assert res["woke"] is True
    assert len(sent) == 1
