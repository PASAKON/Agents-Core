"""Tests for Paseo wake dedupe using queued_at + mailbox.drain() .drained token."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from lib import mailbox  # noqa: E402
from tools import paseo_ph  # noqa: E402


def _cp(stdout: str = "", rc: int = 0) -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess(args=[], returncode=rc, stdout=stdout, stderr="")


def _setup_room(
    tmp_path: Path,
    role: str = "coo",
    sid: str = "4da7cfa6",
    aid: str = "11111111-2222-3333-4444-555555555555",
) -> tuple[Path, Path, Path, str]:
    ldir = tmp_path / "state" / "locks"
    inbox_root = tmp_path / "state" / "inbox"
    box = inbox_root / f"{role}-{sid}"
    ldir.mkdir(parents=True, exist_ok=True)
    box.mkdir(parents=True, exist_ok=True)
    (ldir / f"{role}-{sid}.paseo").write_text(aid + "\n", encoding="utf-8")
    return ldir, inbox_root, box, aid


def _write_letter(box: Path, name: str = "letter.json", body: str = "unread") -> None:
    (box / name).write_text(json.dumps({"body": body}), encoding="utf-8")


def test_dedupes_across_updated_at_bumps_during_same_turn(tmp_path: Path, monkeypatch) -> None:
    ldir, _inbox_root, box, aid = _setup_room(tmp_path)
    _write_letter(box, "20261230T000001Z-sys-a.json")

    room = {"Status": "running", "updatedAt": "2026-12-30T00:00:00Z"}
    sent: list[tuple[str, ...]] = []

    def fake_run(*args: str, timeout: float = 20):
        if args[:2] == ("agent", "inspect"):
            return _cp(json.dumps(room))
        if args[:2] == ("agent", "send"):
            sent.append(args)
            return _cp("{}")
        raise AssertionError(f"unexpected call: {args}")

    monkeypatch.setattr(paseo_ph, "_run", fake_run)

    r1 = paseo_ph.wake_detail("4da7cfa6", "[New message from ADVISOR-BRIDGE]", locks_dir=ldir, role="coo", now=1000.0)
    assert r1 is not None and r1["woke"] is True and r1.get("deduped") is None

    # Simulate multi-tool turn: updatedAt bumps, mailbox.drain() has NOT run yet.
    room["updatedAt"] = "2026-12-30T00:02:00Z"
    r2 = paseo_ph.wake_detail("4da7cfa6", "[New message from ADVISOR-BRIDGE]", locks_dir=ldir, role="coo", now=1120.0)
    assert r2 is not None and r2["woke"] is True and r2["deduped"] is True
    assert len(sent) == 1

    marker = json.loads((ldir / f".paseo-wake-queued-{aid}.json").read_text(encoding="utf-8"))
    assert marker["queued_at"] == 1000.0
    assert marker["drain_token"] == "0"


def test_drain_updates_token_and_allows_fresh_wake_while_running(tmp_path: Path, monkeypatch) -> None:
    ldir, inbox_root, box, _aid = _setup_room(tmp_path)
    _write_letter(box, "20261230T000001Z-sys-a.json")

    room = {"Status": "running", "updatedAt": "2026-12-30T00:00:00Z"}
    sent: list[tuple[str, ...]] = []

    def fake_run(*args: str, timeout: float = 20):
        if args[:2] == ("agent", "inspect"):
            return _cp(json.dumps(room))
        if args[:2] == ("agent", "send"):
            sent.append(args)
            return _cp("{}")
        raise AssertionError(f"unexpected call: {args}")

    monkeypatch.setattr(paseo_ph, "_run", fake_run)

    r1 = paseo_ph.wake_detail("4da7cfa6", "[New message from ADVISOR-BRIDGE]", locks_dir=ldir, role="coo", now=2000.0)
    assert r1 is not None and r1["woke"] is True and r1.get("deduped") is None
    assert len(sent) == 1

    # Turn 1 finishes and drains the inbox, then Turn 2 receives a new letter while still running.
    drained = mailbox.drain("coo", "4da7cfa6", root=inbox_root)
    assert len(drained) == 1
    assert (box / mailbox.DRAINED_FILE).is_file()
    _write_letter(box, "20261230T000050Z-sys-b.json", body="turn 2")

    r2 = paseo_ph.wake_detail("4da7cfa6", "[New message from ADVISOR-BRIDGE]", locks_dir=ldir, role="coo", now=2050.0)
    assert r2 is not None and r2["woke"] is True and r2.get("deduped") is None
    assert len(sent) == 2


def test_ttl_expiry_allows_fresh_wake_on_stalled_room(tmp_path: Path, monkeypatch) -> None:
    ldir, _inbox_root, box, _aid = _setup_room(tmp_path)
    _write_letter(box, "20261230T000001Z-sys-a.json")

    room = {"Status": "running", "updatedAt": "2026-12-30T00:00:00Z"}
    sent: list[tuple[str, ...]] = []

    def fake_run(*args: str, timeout: float = 20):
        if args[:2] == ("agent", "inspect"):
            return _cp(json.dumps(room))
        if args[:2] == ("agent", "send"):
            sent.append(args)
            return _cp("{}")
        raise AssertionError(f"unexpected call: {args}")

    monkeypatch.setattr(paseo_ph, "_run", fake_run)

    r1 = paseo_ph.wake_detail("4da7cfa6", "[New message from CTO]", locks_dir=ldir, role="coo", now=3000.0)
    assert r1 is not None and r1["woke"] is True and r1.get("deduped") is None

    # Inside 20m TTL -> deduped.
    r_in = paseo_ph.wake_detail(
        "4da7cfa6", "[New message from CTO]", locks_dir=ldir, role="coo", now=3000.0 + paseo_ph.WAKE_DEDUP_TTL_S - 1.0
    )
    assert r_in is not None and r_in["deduped"] is True
    assert len(sent) == 1

    # Past 20m TTL -> allowed to send a fresh wake nudge.
    r_after = paseo_ph.wake_detail(
        "4da7cfa6", "[New message from CTO]", locks_dir=ldir, role="coo", now=3000.0 + paseo_ph.WAKE_DEDUP_TTL_S + 1.0
    )
    assert r_after is not None and r_after["woke"] is True and r_after.get("deduped") is None
    assert len(sent) == 2


def test_drained_symlink_is_replaced_not_followed(tmp_path: Path) -> None:
    _ldir, inbox_root, box, _aid = _setup_room(tmp_path)
    victim = tmp_path / "victim.txt"
    victim.write_text("KEEP", encoding="utf-8")
    os.symlink(victim, box / mailbox.DRAINED_FILE)

    mailbox.drain("coo", "4da7cfa6", root=inbox_root)
    assert victim.read_text(encoding="utf-8") == "KEEP"
    assert not (box / mailbox.DRAINED_FILE).is_symlink()
    assert (box / mailbox.DRAINED_FILE).is_file()
