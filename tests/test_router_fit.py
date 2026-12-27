"""Tests for router.fit=peak and tools/host_fit.py (fake probes only)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from unittest.mock import Mock

import pytest

from lib import router
from tools import host_fit, host_queue

NOW = datetime(2026, 12, 27, 10, 0, 0, tzinfo=timezone.utc)


def _row(
    name: str,
    *,
    ram_free: float = 8.0,
    ram_total: float = 16.0,
    disk_free: float = 70.0,
    disk_total: float = 100.0,
    cpu_pct: float = 30.0,
    load_per_core: float | None = 0.30,
    running: int = 0,
    max_workers: int = 3,
    ceo_hold: bool | None = None,
    running_jobs: list[dict] | None = None,
    probed_at: str | None = None,
) -> dict:
    facts = {
        "ram_free_gb": ram_free,
        "ram_total_gb": ram_total,
        "free_gb": disk_free,
        "disk_total_gb": disk_total,
        "cpu_pct": cpu_pct,
        "load_per_core": load_per_core,
    }
    if ceo_hold is not None:
        facts["ceo_hold"] = ceo_hold
    if running_jobs is not None:
        facts["running_jobs"] = running_jobs
    return {
        "host": name,
        "status": "online",
        "probed_at": probed_at or NOW.isoformat(),
        "provides": ["api", "always_on"],
        "runners": ["claude"],
        "running": running,
        "max_workers": max_workers,
        "ram_free_gb": ram_free,
        "load_per_core": load_per_core,
        "facts": facts,
    }


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    monkeypatch.setattr(router, "role_runners", lambda task: ["claude"])
    monkeypatch.setattr(router.config, "hosts", lambda: {
        n: dict(max_workers=c, runners=["claude"], provides=["api"])
        for n, c in (("contabo", 3), ("winbox", 3), ("mac", 2))
    })
    monkeypatch.setattr(router.config, "project_path_for_host", lambda *args: "/fake")
    monkeypatch.setattr(router.config, "projects", lambda: {"demo": {}, "mooniex-agents": {}})
    monkeypatch.setattr(router.db, "list_tasks", lambda **kwargs: [])
    monkeypatch.setattr(host_queue, "QUEUE_PATH", tmp_path / "queue.jsonl")


def test_hosts_yaml_runs_peak():
    """CEO 2026-12-27, Q-20261227-0111-438d."""
    assert router.settings()["fit"] == "peak"
    assert router.fit_mode() == "peak"


def test_peak_ram_headroom_and_floor():
    # code peak = 1.5 GB RAM; running job has peak 1.5, using 0.5 -> headroom 1.0
    # free 3.4 - headroom 1.0 - new 1.5 = 0.9 < 1.0 -> rejected
    row_tight = _row("winbox", ram_free=3.4, ram_total=16.0,
                     running_jobs=[{"kind": "code", "ram_now_gb": 0.5}])
    p1 = router.pick_host(
        {"id": "t1", "project": "demo", "role": "developer", "kind": "text"},
        hosts_rows=[row_tight], now=NOW, fit="peak",
    )
    # text peak = 0.5 -> 3.4 - 1.0 - 0.5 = 1.9 >= 1.0 -> fits
    assert p1.host == "winbox"

    # With new peak 1.5 (unknown kind -> default 1.5): 3.4 - 1.0 - 1.5 = 0.9 < 1.0 -> fails
    p2 = router.pick_host(
        {"id": "t2", "project": "demo", "role": "developer"},
        hosts_rows=[row_tight], now=NOW, fit="peak",
    )
    assert p2.host is None
    assert "RAM after peak 0.90 GB" in p2.rejected["winbox"]

    # Over-peak running job clamps headroom at 0 (never negative)
    ev = router.evaluate_peak(
        "winbox",
        _row("winbox", ram_free=2.5, ram_total=16.0,
             running_jobs=[{"kind": "code", "ram_now_gb": 4.0}]),
        {"id": "t3", "project": "demo", "role": "developer"},
        router.settings(),
        now=NOW,
    )
    assert ev["ram_headroom_gb"] == 0.0
    assert ev["ram_after_gb"] == 1.0
    assert ev["fits"] is True


def test_peak_disk_floor_and_mac_ph_exception():
    # Default peak_disk = 1.0 GB; disk_total=100, floor=10 GB. free=10.5 -> 9.5 < 10 -> fail
    row = _row("winbox", disk_free=10.5, disk_total=100.0)
    p = router.pick_host(
        {"id": "t1", "project": "demo", "role": "developer"},
        hosts_rows=[row], now=NOW, fit="peak",
    )
    assert p.host is None
    assert "disk after peak 9.50 GB" in p.rejected["winbox"]

    # Mac PH disk exception still works in peak mode when >= 5 GB free
    mac_full = _row("mac", disk_free=6.0, disk_total=228.0)
    ph = {"id": "t2", "project": "BlackLiquidity", "role": "project_head", "host": "mac"}
    assert router.pick_host(ph, hosts_rows=[mac_full], now=NOW, fit="peak").host == "mac"
    mac_low = _row("mac", disk_free=4.9, disk_total=228.0)
    assert router.pick_host(ph, hosts_rows=[mac_low], now=NOW, fit="peak").host is None


def test_peak_choice_contabo_under_070_else_most_room_then_fewer_jobs():
    # Contabo load 0.69 < 0.70 -> Contabo wins even with less RAM room
    rows = [
        _row("contabo", ram_free=4.0, ram_total=16.0, load_per_core=0.69, cpu_pct=69.0),
        _row("winbox", ram_free=12.0, ram_total=16.0, load_per_core=0.20, cpu_pct=20.0),
    ]
    task = {"id": "t1", "project": "demo", "role": "developer", "kind": "text"}
    assert router.pick_host(task, hosts_rows=rows, now=NOW, fit="peak").host == "contabo"

    # Contabo load 0.70 -> not preferred; winbox has more room so winbox wins
    rows[0]["facts"]["load_per_core"] = 0.70
    rows[0]["facts"]["cpu_pct"] = 70.0
    rows[0]["load_per_core"] = 0.70
    assert router.pick_host(task, hosts_rows=rows, now=NOW, fit="peak").host == "winbox"

    # Tie on RAM room -> fewer running jobs wins
    tie = [
        _row("contabo", ram_free=8.0, ram_total=16.0, load_per_core=0.75, cpu_pct=75.0, running=2),
        _row("winbox", ram_free=8.0, ram_total=16.0, load_per_core=0.20, cpu_pct=20.0, running=1),
    ]
    assert router.pick_host(task, hosts_rows=tie, now=NOW, fit="peak").host == "winbox"


@pytest.mark.parametrize("kind", ["clevel", "care", "deploy", "merge"])
def test_contabo_only_kinds_never_refused_for_cpu_alone(monkeypatch, kind):
    # Even if _exception_slot would fail, Contabo-only kinds must pass on CPU alone when RAM is ok.
    monkeypatch.setattr(router, "_exception_slot", Mock(return_value=False))
    high_cpu = _row("contabo", ram_free=4.0, ram_total=16.0, cpu_pct=180.0, load_per_core=1.80)
    pick = router.pick_host(
        {"id": "t1", "project": "demo", "role": "developer", "kind": kind},
        hosts_rows=[high_cpu], now=NOW, fit="peak",
    )
    assert pick.host == "contabo"
    assert "CPU exception" in pick.line
    assert "warn" in pick.line

    # RAM limit still holds (< 1.6 GB free -> refused)
    low_ram = _row("contabo", ram_free=1.5, ram_total=16.0, cpu_pct=180.0, load_per_core=1.80)
    pick_low = router.pick_host(
        {"id": "t2", "project": "demo", "role": "developer", "kind": kind},
        hosts_rows=[low_ram], now=NOW, fit="peak",
    )
    assert pick_low.host is None


def test_peak_skips_ceo_hold_missing_and_stale():
    hold = _row("winbox", ceo_hold=True)
    assert router.pick_host(
        {"id": "t1", "project": "demo", "role": "developer"},
        hosts_rows=[hold], now=NOW, fit="peak",
    ).host is None

    stale = _row("winbox", probed_at=(NOW - timedelta(seconds=61)).isoformat())
    assert router.pick_host(
        {"id": "t2", "project": "demo", "role": "developer"},
        hosts_rows=[stale], now=NOW, fit="peak",
    ).host is None

    missing_disk = _row("contabo")
    del missing_disk["facts"]["disk_total_gb"]
    p = router.pick_host(
        {"id": "t3", "project": "demo", "role": "developer"},
        hosts_rows=[missing_disk], now=NOW, fit="peak",
    )
    assert p.host is None
    assert "missing facts" in p.rejected["contabo"]


def test_peak_warn_at_85():
    row = _row("contabo", ram_free=2.5, ram_total=16.0, cpu_pct=85.0, load_per_core=0.85)
    ev = router.evaluate_peak(
        "contabo", row, {"id": "t1", "project": "demo", "role": "developer", "kind": "text"},
        router.settings(), now=NOW,
    )
    assert ev["fits"] is True
    assert ev["warn"] is True


def test_peak_keeps_pinned_host():
    rows = [
        _row("contabo", ram_free=12.0, ram_total=16.0, load_per_core=0.10, cpu_pct=10.0),
        _row("winbox", ram_free=6.0, ram_total=16.0, load_per_core=0.20, cpu_pct=20.0),
    ]
    pick = router.pick_host(
        {"id": "t1", "project": "demo", "role": "developer", "kind": "text", "host": "winbox"},
        hosts_rows=rows, now=NOW, fit="peak",
    )
    assert pick.host == "winbox"


def test_host_fit_cli_side_by_side(monkeypatch, capsys):
    rows = [
        _row("contabo", ram_free=4.0, ram_total=16.0, load_per_core=0.80, cpu_pct=80.0),
        _row("winbox", ram_free=12.0, ram_total=16.0, load_per_core=0.20, cpu_pct=20.0),
    ]
    monkeypatch.setattr(host_fit.host_fill, "collect", lambda: [
        {"name": r["host"], "online": True, "running": r["running"], "facts": r["facts"]}
        for r in rows
    ])
    assert host_fit.main(["--kind", "text", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["choice"]["percent"] == "contabo"
    assert payload["choice"]["peak"] == "winbox"
    assert len(payload["hosts"]) == 2
    assert host_fit.main(["--kind", "text"]) == 0
    text = capsys.readouterr().out
    assert "percent -> contabo" in text
    assert "peak    -> winbox" in text


def test_three_recent_code_jobs_push_fourth_off_contabo(monkeypatch):
    one_min_ago = (NOW - timedelta(minutes=1)).isoformat()
    twelve_min_ago = (NOW - timedelta(minutes=12)).isoformat()
    calls = []

    def fake_list_tasks(status=None, limit=500):
        calls.append((status, limit))
        return [
            {"id": "t1", "host": "contabo", "project": "demo", "kind": "code", "spawned_at": one_min_ago},
            {"id": "t2", "host": "contabo", "project": "demo", "kind": "code", "spawned_at": one_min_ago},
            {"id": "t3", "host": "contabo", "project": "demo", "kind": "code", "spawned_at": one_min_ago},
        ]

    monkeypatch.setattr(router.db, "list_tasks", fake_list_tasks)
    rows = [
        _row("contabo", ram_free=4.0, ram_total=16.0, load_per_core=0.30, cpu_pct=30.0, running=3, max_workers=5),
        _row("winbox", ram_free=12.0, ram_total=16.0, load_per_core=0.20, cpu_pct=20.0, running=0, max_workers=5),
    ]
    # Read once per pick (not once per host); 3 recent code jobs reserve 3 * 1.5 = 4.5 GB -> 4.0 - 4.5 - 1.5 = -2.0
    pick = router.pick_host(
        {"id": "t4", "project": "demo", "role": "developer", "kind": "text"},
        hosts_rows=rows, now=NOW, fit="peak",
    )
    assert len(calls) == 1
    assert pick.host == "winbox"
    assert "RAM after peak" in pick.rejected["contabo"]

    # Jobs older than 10 min reserve half peak (0.75 GB each)
    ev = router.evaluate_peak(
        "contabo",
        _row("contabo", ram_free=4.0, ram_total=16.0, running=2, max_workers=5),
        {"id": "t5", "project": "demo", "role": "developer", "kind": "text"},
        router.settings(),
        now=NOW,
        running_jobs=[
            {"kind": "code", "spawned_at": twelve_min_ago},
            {"kind": "code", "spawned_at": twelve_min_ago},
        ],
    )
    assert ev["ram_headroom_gb"] == 1.5
    assert ev["ram_headroom_basis"] == "jobs"
    assert ev["ram_after_gb"] == 2.0
    assert ev["fits"] is True


def test_hub_read_failure_falls_back_to_count_and_percent_unchanged(monkeypatch):
    def boom(*args, **kwargs):
        raise RuntimeError("hub unreachable")

    monkeypatch.setattr(router.db, "list_tasks", boom)
    rows = [
        _row("contabo", ram_free=4.0, ram_total=16.0, load_per_core=0.30, cpu_pct=30.0, running=2, max_workers=5),
        _row("winbox", ram_free=12.0, ram_total=16.0, load_per_core=0.20, cpu_pct=20.0, running=0, max_workers=5),
    ]
    # Peak mode: hub read fails -> 2 * 1.5 (default peak) = 3.0 GB headroom -> 4.0 - 3.0 - 0.5 = 0.5 < 1.0 -> winbox
    ev = router.evaluate_peak(
        "contabo", rows[0], {"id": "t1", "project": "demo", "role": "developer", "kind": "text"},
        router.settings(), now=NOW,
    )
    assert ev["ram_headroom_gb"] == 3.0
    assert ev["ram_headroom_basis"] == "count"
    assert ev["fits"] is False

    pick_peak = router.pick_host(
        {"id": "t1", "project": "demo", "role": "developer", "kind": "text"},
        hosts_rows=rows, now=NOW, fit="peak",
    )
    assert pick_peak.host == "winbox"
    assert "RAM after peak 0.50 GB" in pick_peak.rejected["contabo"]

    # Percent mode: ignores hub running_jobs entirely and gives the same pick as before (contabo)
    pick_pct = router.pick_host(
        {"id": "t1", "project": "demo", "role": "developer", "kind": "text"},
        hosts_rows=rows, now=NOW, fit="percent",
    )
    assert pick_pct.host == "contabo"
