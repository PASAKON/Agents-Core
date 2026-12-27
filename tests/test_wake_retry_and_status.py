"""Offline tests for wake error capture, bounded-backoff retry queue, CTO single blocker, and coo_letter_done wake status."""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
from types import SimpleNamespace
from typing import Any

import pytest

from lib import mailbox, notify
from runners import cos_dispatch, cos_gate
from tools import agent_transport, mail_wake, paseo_ph, send_to_cxo


def test_paseo_ph_wake_detail_captures_timeout_and_stderr(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    locks = tmp_path / "locks"
    locks.mkdir()
    aid = "aaaaaaaa-2222-4000-8000-000000000001"
    (locks / "cfo-c88f28f3.paseo").write_text(aid + "\n", encoding="utf-8")

    # 1. TimeoutExpired preserved as explicit error message
    def _timeout_run(*_a: Any, **_kw: Any) -> Any:
        raise subprocess.TimeoutExpired(cmd="paseo", timeout=20)

    monkeypatch.setattr(paseo_ph.subprocess, "run", _timeout_run)
    det_to = paseo_ph.wake_detail("c88f28f3", "[New message from COO]", locks_dir=locks, role="cfo")
    assert det_to is not None and det_to["woke"] is False
    assert det_to["error"] == "timeout after 20s"

    # 2. Non-zero exit code + stderr preserved
    def _rc_run(*args: Any, **_kw: Any) -> Any:
        if "inspect" in args:
            return SimpleNamespace(returncode=0, stdout='{"status":"idle"}', stderr="")
        return SimpleNamespace(returncode=1, stdout="", stderr="daemon overloaded\nplease retry")

    monkeypatch.setattr(paseo_ph.subprocess, "run", _rc_run)
    det_rc = paseo_ph.wake_detail("c88f28f3", "[New message from COO]", locks_dir=locks, role="cfo")
    assert det_rc is not None and det_rc["woke"] is False
    assert det_rc["error"] == "rc=1: daemon overloaded please retry"


def test_paseo_wake_logs_error_queues_retry_and_alerts_cto_once_without_resending(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    locks = tmp_path / "locks"
    locks.mkdir()
    inbox = tmp_path / "inbox"
    aid = "aaaaaaaa-2222-4000-8000-000000000002"
    (locks / "cfo-c88f28f3.paseo").write_text(aid + "\n", encoding="utf-8")
    (locks / "cto-active").write_text("c93d9ff5\n", encoding="utf-8")

    monkeypatch.setattr(agent_transport, "LOCKS_DIR", locks)
    monkeypatch.setattr(paseo_ph, "LOCKS_DIR", locks)
    monkeypatch.setattr(mailbox, "INBOX_ROOT", inbox)
    monkeypatch.setattr(mail_wake, "wake", lambda *a, **kw: {"woke": True})

    logs: list[str] = []
    monkeypatch.setattr(notify, "info", lambda msg: logs.append(str(msg)))

    def _fail_run(*args: Any, **_kw: Any) -> Any:
        if "inspect" in args:
            return SimpleNamespace(returncode=0, stdout='{"status":"idle"}', stderr="")
        raise subprocess.TimeoutExpired(cmd="paseo", timeout=20)

    monkeypatch.setattr(paseo_ph.subprocess, "run", _fail_run)

    mailbox.send("cfo", "c88f28f3", "original letter", "coo", "4da7cfa6", root=inbox)

    # Initial wake fails -> logs exact error + creates ONE retry file (no duplicate letter!)
    assert agent_transport.paseo_wake("cfo", "c88f28f3", "COO", "send_to_cxo") is False
    assert any("wake failed (paseo): cfo-c88f28f3: timeout after 20s" in ln for ln in logs)
    assert agent_transport.last_wake_error() == "timeout after 20s"
    retry_file = locks / ".wake-retry-cfo-c88f28f3.json"
    assert retry_file.is_file()
    assert mailbox.peek("cto", "c93d9ff5", root=inbox) == []

    t0 = json.loads(retry_file.read_text(encoding="utf-8"))["first_failed_at"]
    # Before 30s backoff: no retry yet
    assert agent_transport.process_wake_retries(locks_dir=locks, inbox_root=inbox, now=t0 + 10) == []

    # Retry 1 (+30s): fails -> schedules +90s
    r1 = agent_transport.process_wake_retries(locks_dir=locks, inbox_root=inbox, now=t0 + 31)
    assert len(r1) == 1 and r1[0]["outcome"] == "retrying" and r1[0]["attempts"] == 1
    assert mailbox.peek("cto", "c93d9ff5", root=inbox) == []

    # Retry 2 (+121s): fails -> schedules +270s
    r2 = agent_transport.process_wake_retries(locks_dir=locks, inbox_root=inbox, now=t0 + 122)
    assert len(r2) == 1 and r2[0]["outcome"] == "retrying" and r2[0]["attempts"] == 2
    assert mailbox.peek("cto", "c93d9ff5", root=inbox) == []

    # Retry 3 (+392s): exhausted -> sends EXACTLY ONE blocker letter to CTO
    r3 = agent_transport.process_wake_retries(locks_dir=locks, inbox_root=inbox, now=t0 + 393)
    assert len(r3) == 1 and r3[0]["outcome"] == "exhausted" and r3[0]["alerted_cto"] is True
    cto_letters = mailbox.peek("cto", "c93d9ff5", root=inbox)
    assert len(cto_letters) == 1
    assert "cfo-c88f28f3" in json.dumps(cto_letters[0])

    # Subsequent ticks do NOT spam CTO again
    assert agent_transport.process_wake_retries(locks_dir=locks, inbox_root=inbox, now=t0 + 2000) == []
    assert len(mailbox.peek("cto", "c93d9ff5", root=inbox)) == 1

    # No duplicate letters dropped in CFO's mailbox (still only the original 1)
    assert len(mailbox.peek("cfo", "c88f28f3", root=inbox)) == 1


def test_wake_retry_resets_round_after_1h_post_alert(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    locks = tmp_path / "locks"
    locks.mkdir()
    monkeypatch.setattr(agent_transport, "LOCKS_DIR", locks)
    monkeypatch.setattr(notify, "info", lambda *_: None)

    path = locks / ".wake-retry-cfo-c88f28f3.json"
    path.write_text(json.dumps({
        "role": "cfo",
        "sid": "c88f28f3",
        "label": "COO",
        "attempts": 3,
        "max_attempts": 3,
        "first_failed_at": 100.0,
        "next_retry_at": 500.0,
        "last_error": "timeout after 20s",
        "alerted_cto": True,
        "alerted_at": 500.0,
    }), encoding="utf-8")

    # Within 1h cooldown: stays alerted, does NOT reset
    r_within = agent_transport.record_wake_failure(
        "cfo", "c88f28f3", "COO", error="still down", locks_dir=locks, now=500.0 + 1800
    )
    assert r_within is not None and r_within["alerted_cto"] is True and r_within["attempts"] == 3
    assert r_within["last_error"] == "still down"

    # Past 1h cooldown: starts a fresh retry round (attempts=0, alerted_cto=False)
    r_reset = agent_transport.record_wake_failure(
        "cfo", "c88f28f3", "COO", error="new letter fail", locks_dir=locks, now=500.0 + 3601
    )
    assert r_reset is not None
    assert r_reset["alerted_cto"] is False
    assert r_reset["attempts"] == 0
    assert r_reset["alerted_at"] is None
    assert r_reset["next_retry_at"] == 500.0 + 3601 + agent_transport.WAKE_RETRY_BACKOFF_S[0]


def test_wake_retry_clears_when_inbox_empty_and_retries_when_unreadable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    locks = tmp_path / "locks"
    locks.mkdir()
    inbox = tmp_path / "inbox"
    monkeypatch.setattr(agent_transport, "LOCKS_DIR", locks)
    monkeypatch.setattr(notify, "info", lambda *_: None)

    # 1. Empty inbox -> clears marker without calling wake_fn
    agent_transport.record_wake_failure("cfo", "c88f28f3", "COO", error="timeout", locks_dir=locks, now=100.0)
    wakes_empty: list[str] = []
    out_empty = agent_transport.process_wake_retries(
        locks_dir=locks,
        inbox_root=inbox,
        now=131.0,
        wake_fn=lambda r, s, _l: wakes_empty.append(f"{r}-{s}") or True,
    )
    assert out_empty == [{"target": "cfo-c88f28f3", "outcome": "cleared_empty", "attempts": 0, "error": "", "alerted_cto": False}]
    assert wakes_empty == []
    assert not (locks / ".wake-retry-cfo-c88f28f3.json").exists()

    # 2. Unreadable inbox -> retries wake normally
    agent_transport.record_wake_failure("cmo", "e785343f", "CTO", error="timeout", locks_dir=locks, now=100.0)
    monkeypatch.setattr(mailbox, "peek", lambda *a, **kw: (_ for _ in ()).throw(OSError("perm denied")))
    wakes_unreadable: list[str] = []
    out_unreadable = agent_transport.process_wake_retries(
        locks_dir=locks,
        inbox_root=inbox,
        now=131.0,
        wake_fn=lambda r, s, _l: wakes_unreadable.append(f"{r}-{s}") or True,
    )
    assert wakes_unreadable == ["cmo-e785343f"]
    assert out_unreadable[0]["outcome"] == "recovered"


def test_wake_retry_caps_to_2_per_tick_oldest_first(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    locks = tmp_path / "locks"
    locks.mkdir()
    monkeypatch.setattr(agent_transport, "LOCKS_DIR", locks)
    monkeypatch.setattr(notify, "info", lambda *_: None)

    for role, sid, next_at in (
        ("cgo", "a5da7403", 120.0),
        ("cfo", "c88f28f3", 100.0),
        ("cmo", "e785343f", 110.0),
    ):
        (locks / f".wake-retry-{role}-{sid}.json").write_text(json.dumps({
            "role": role,
            "sid": sid,
            "label": "CTO",
            "attempts": 0,
            "max_attempts": 3,
            "first_failed_at": next_at - 30.0,
            "next_retry_at": next_at,
            "last_error": "timeout",
            "alerted_cto": False,
        }), encoding="utf-8")

    called: list[str] = []
    out = agent_transport.process_wake_retries(
        locks_dir=locks,
        now=200.0,
        has_unread_fn=lambda *_: True,
        wake_fn=lambda r, s, _l: called.append(f"{r}-{s}") or False,
    )
    assert called == ["cfo-c88f28f3", "cmo-e785343f"]
    assert [x["target"] for x in out] == ["cfo-c88f28f3", "cmo-e785343f"]
    # Oldest 2 retried; 3rd waits for next tick
    assert json.loads((locks / ".wake-retry-cgo-a5da7403.json").read_text(encoding="utf-8"))["attempts"] == 0


def test_wake_retry_recovers_and_clears_marker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    locks = tmp_path / "locks"
    locks.mkdir()
    monkeypatch.setattr(agent_transport, "LOCKS_DIR", locks)
    monkeypatch.setattr(notify, "info", lambda *_: None)

    agent_transport.record_wake_failure("cfo", "c88f28f3", "CTO", error="timeout after 20s", locks_dir=locks, now=100.0)
    # Second failure does NOT reset backoff or attempts
    rec2 = agent_transport.record_wake_failure("cfo", "c88f28f3", "CTO", error="rc=1: busy", locks_dir=locks, now=115.0)
    assert rec2 is not None and rec2["next_retry_at"] == 130.0 and rec2["last_error"] == "rc=1: busy"

    out = agent_transport.process_wake_retries(
        locks_dir=locks, now=131.0, has_unread_fn=lambda *_: True, wake_fn=lambda *_: True
    )
    assert out == [{"target": "cfo-c88f28f3", "outcome": "recovered", "attempts": 1, "error": "", "alerted_cto": False}]
    assert not (locks / ".wake-retry-cfo-c88f28f3.json").exists()


def test_wake_for_letter_reports_ok_held_failed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(notify, "info", lambda *_: None)

    monkeypatch.setattr(mailbox, "wake_due", lambda *a, **kw: False)
    assert send_to_cxo.wake_for_letter("cfo", "c88f28f3", "COO", "normal", "fyi") is None
    assert send_to_cxo.last_wake_status() == ("held", "debounce or fyi/report")

    monkeypatch.setattr(mailbox, "wake_due", lambda *a, **kw: True)
    monkeypatch.setattr(send_to_cxo, "_attempt_wake", lambda *a, **kw: True)
    assert send_to_cxo.wake_for_letter("cfo", "c88f28f3", "COO", "urgent", "ask") is True
    assert send_to_cxo.last_wake_status() == ("ok", "")

    def _fail_wake(*_a: Any, **_kw: Any) -> bool:
        agent_transport._set_last_wake_error("timeout after 20s")
        return False

    monkeypatch.setattr(send_to_cxo, "_attempt_wake", _fail_wake)
    assert send_to_cxo.wake_for_letter("cfo", "c88f28f3", "COO", "urgent", "ask") is False
    assert send_to_cxo.last_wake_status() == ("failed", "timeout after 20s")

    # Stale Paseo error must NOT leak onto a tmux wake failure that writes no last_wake_error
    agent_transport._set_last_wake_error("stale paseo error")
    monkeypatch.setattr(send_to_cxo, "_attempt_wake", lambda *a, **kw: False)
    assert send_to_cxo.wake_for_letter("cfo", "c88f28f3", "COO", "urgent", "ask") is False
    assert send_to_cxo.last_wake_status() == ("failed", "wake failed")


def test_coo_letter_done_and_letter_status_expose_wake_field(monkeypatch: pytest.MonkeyPatch) -> None:
    recorded: list[tuple[str, dict]] = []
    monkeypatch.setattr(cos_dispatch, "_event", lambda _tid, kind, payload: recorded.append((kind, payload)))

    done_fail = cos_dispatch._letter_done(
        845371, role="cfo", ok=True, reason="delivered (wake failed; retrying)", wake="failed", wake_error="timeout after 20s"
    )
    assert done_fail["wake"] == "failed"
    assert done_fail["wake_error"] == "timeout after 20s"

    done_held = cos_dispatch._letter_done(
        845372, role="cfo", ok=True, reason="delivered (wake held)", wake="held"
    )
    assert done_held["wake"] == "held" and "wake_error" not in done_held

    done_ok = cos_dispatch._letter_done(
        845373, role="cfo", ok=True, reason="delivered", wake="ok"
    )
    assert done_ok["wake"] == "ok"

    # Verify cos_gate.op_letter_status surfaces wake + wake_error to COS
    class _FakeCur:
        def __init__(self, rows: list[dict]) -> None:
            self._rows = rows

        def fetchone(self) -> dict | None:
            return self._rows[0] if self._rows else None

        def fetchall(self) -> list[dict]:
            return self._rows

    class _FakeConn:
        def __enter__(self) -> "_FakeConn":
            return self

        def __exit__(self, *a: Any) -> None:
            pass

        def execute(self, sql: str, params: tuple) -> _FakeCur:
            if "id=?" in sql:
                return _FakeCur([{"id": 845371, "payload": json.dumps({"by_session": "cos1"}), "ts": "2026-12-27T14:32:14Z"}])
            return _FakeCur([{"id": 845372, "payload": json.dumps(done_fail), "ts": "2026-12-27T14:32:15Z"}])

    monkeypatch.setattr(cos_gate, "_coo_session", lambda _sid: None)
    monkeypatch.setattr(cos_gate.db, "get_conn", lambda: _FakeConn())
    status = cos_gate.op_letter_status({"op": "letter_status", "session_id": "cos1", "request_id": 845371}, 1000)
    assert status == {
        "request_id": 845371,
        "done": True,
        "letter_ok": True,
        "reason": "delivered (wake failed; retrying)",
        "wake": "failed",
        "wake_error": "timeout after 20s",
    }
