"""Tests for worker placement `router.place` (docs/design/worker-placement.md §1, §4.1)."""
from __future__ import annotations

from datetime import datetime, timezone

from lib import config, router

NOW = datetime(2026, 12, 25, 10, 0, 0, tzinfo=timezone.utc)


def _row(host: str, *, ram_pct: float = 40.0, cpu_pct: float = 20.0, disk_pct: float = 40.0,
         running: int = 0, max_workers: int = 3, ram_free_gb: float = 4.0) -> dict:
    return {
        "host": host,
        "status": "online",
        "probed_at": NOW.isoformat(),
        "provides": ["always_on", "api", "ffmpeg"],
        "runners": ["claude", "agy", "codex"],
        "running": running,
        "max_workers": max_workers,
        "ram_free_gb": ram_free_gb,
        "load_per_core": 0.2,
        "facts": {
            "ram_total_gb": 10.0,
            "ram_free_gb": round(10.0 * (1.0 - ram_pct / 100.0), 2),
            "cpu_pct": cpu_pct,
            "disk_total_gb": 100.0,
            "free_gb": round(100.0 * (1.0 - disk_pct / 100.0), 2),
        },
    }


def test_hosts_yaml_has_router_place_table():
    place = router.settings()["place"]
    assert place["clevel"] == ["contabo"]
    assert place["code"] == ["contabo", "winbox", "mac"]  # CEO Q-20261227-0024-5c5f
    assert place["deploy"] == ["contabo"]
    assert place["merge"] == ["contabo"]
    assert router.settings()["fit"] == "peak"  # CEO Q-20261227-0111-438d
    assert router.move_excluded() == set()
    assert place["care"] == ["contabo"]
    assert place["text"] == ["contabo", "winbox", "mac"]
    assert place["edit"] == ["mac"]
    assert place["game"] == ["winbox"]
    assert place["trade"] == ["winbox"]
    assert place["studio"] == ["mac"]


def test_kind_from_task_and_project(monkeypatch):
    monkeypatch.setattr(config, "projects", lambda: {"demo": {"kind": "game", "paths": {"winbox": "C:/demo"}}})
    assert router.task_kind({"kind": "code", "project": "demo"}) == "code"
    assert router.task_kind({"project": "demo"}) == "game"
    assert router.task_kind({"project": "unknown"}) is None


def test_pick_host_respects_place_and_does_not_spill_single_host(monkeypatch):
    monkeypatch.setattr(config, "projects", lambda: {
        "proj": {"paths": {"contabo": "/opt/proj", "mac": "/Users/gob/proj", "winbox": "C:/proj"}}
    })
    rows = [_row("contabo", ram_pct=95.0), _row("mac"), _row("winbox")]
    # deploy is contabo only -> waits; code moves on (CEO Q-20261227-0024-5c5f)
    p = router.pick_host({"id": "t0", "role": "developer", "project": "proj", "kind": "code"},
                         hosts_rows=rows, now=NOW)
    assert p.host in ("winbox", "mac")
    p = router.pick_host({"id": "t1", "role": "developer", "project": "proj", "kind": "deploy"},
                         hosts_rows=rows, now=NOW)
    assert p.host is None
    assert "contabo" in p.rejected

    # pinned to mac for kind=deploy -> refused before probing
    p2 = router.pick_host({"id": "t2", "role": "developer", "project": "proj", "kind": "deploy", "host": "mac"},
                          hosts_rows=rows, now=NOW)
    assert p2.host is None
    assert "runs only on contabo" in p2.line

    # edit -> mac
    p3 = router.pick_host({"id": "t3", "role": "developer", "project": "proj", "kind": "edit"},
                          hosts_rows=rows, now=NOW)
    assert p3.host == "mac"

    # text -> contabo full, falls through to winbox or the Mac
    p4 = router.pick_host({"id": "t4", "role": "developer", "project": "proj", "kind": "text"},
                          hosts_rows=rows, now=NOW)
    assert p4.host in ("winbox", "mac")

    # game -> winbox
    p5 = router.pick_host({"id": "t5", "role": "developer", "project": "proj", "kind": "game"},
                          hosts_rows=rows, now=NOW)
    assert p5.host == "winbox"


def test_no_kind_keeps_existing_behavior(monkeypatch):
    monkeypatch.setattr(config, "projects", lambda: {
        "proj": {"paths": {"contabo": "/opt/proj", "mac": "/Users/gob/proj"}}
    })
    rows = [_row("contabo", ram_pct=95.0), _row("mac")]
    p = router.pick_host({"id": "t6", "role": "developer", "project": "proj"},
                         hosts_rows=rows, now=NOW)
    assert p.host == "mac"
