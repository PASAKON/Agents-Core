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


@pytest.mark.parametrize("hub", [False, True])
def test_host_queue_letter_sent_once_across_drains_and_again_after_requeue(isolated_queue, monkeypatch, hub):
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
    if hub:
        rows: dict[str, dict] = {}
        monkeypatch.setattr(host_queue.org_queue, "enabled", lambda: True)
        monkeypatch.setattr(host_queue.org_queue, "load", lambda kind: list(rows.values()))
        monkeypatch.setattr(host_queue.org_queue, "take", lambda kind, tid: rows.pop(tid, None))
        monkeypatch.setattr(host_queue.org_queue, "enqueue",
                            lambda kind, e: rows.__setitem__(e["task_id"], e) or 0)
    else:
        monkeypatch.setattr(host_queue.org_queue, "enabled", lambda: False)
        monkeypatch.setattr(host_queue, "_hub_sync_enabled", lambda: False)

    # The first attempt queues the task; two real drains then retry it -> 1 letter, 3 hub log lines.
    asyncio.run(delegate.delegate_task(task["id"]))
    for _ in range(2):
        asyncio.run(host_queue.drain())
        assert host_queue.is_queued(task["id"])

    assert len(logs) == 3
    assert len(sent) == 1
    assert "queued for host capacity" in sent[0][1]

    # Task leaves the queue and re-enters -> sends a new letter.
    host_queue.remove(task["id"])
    asyncio.run(delegate.delegate_task(task["id"]))

    assert len(logs) == 4
    assert len(sent) == 2
