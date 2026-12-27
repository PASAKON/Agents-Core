"""Regression tests for Issue #890: host-queue letter sent once per queue stay."""
from __future__ import annotations

import asyncio
from unittest import mock

import pytest

from tools import delegate, host_queue


@pytest.fixture()
def isolated_queue(tmp_path, monkeypatch):
    qpath = tmp_path / "host_queue.jsonl"
    monkeypatch.setattr(host_queue, "QUEUE_PATH", qpath)
    return qpath


def _fake_task(task_id: str = "task-89000001") -> dict:
    return {
        "id": task_id,
        "status": "pending",
        "role": "developer",
        "owner_cto": "c93d9ff5",
        "owner_role": "cto",
        "host": None,
        "title": "test queued task",
    }


def test_host_queue_letter_sent_once_across_three_retries_and_again_after_requeue(isolated_queue, monkeypatch):
    task = _fake_task()
    sent: list[tuple[str, str]] = []
    logs: list[str] = []

    monkeypatch.setattr(delegate.host_router, "enabled", lambda: True)
    monkeypatch.setattr(delegate.db, "get_task", lambda tid: dict(task))
    monkeypatch.setattr(delegate.db, "set_fields", lambda tid, **kw: logs.append(kw.get("delegate_log", "")))
    monkeypatch.setattr(delegate, "_ph_ownership_refusal", lambda t: None)
    monkeypatch.setattr(
        delegate.send_to_cto,
        "send",
        lambda tid, msg, **kw: sent.append((tid, msg)),
    )

    async def fake_route(t, h):
        return None, "host-router: all hosts >= 90%"

    monkeypatch.setattr(delegate, "_route_host", fake_route)

    # Three drainer retries while the task stays in the queue -> 1 letter, 3 hub log lines.
    for _ in range(3):
        asyncio.run(delegate.delegate_task(task["id"]))

    assert len(logs) == 3
    assert len(sent) == 1
    assert "queued for host capacity" in sent[0][1]

    # Task leaves the queue and re-enters -> sends a new letter.
    host_queue.remove(task["id"])
    asyncio.run(delegate.delegate_task(task["id"]))

    assert len(logs) == 4
    assert len(sent) == 2
