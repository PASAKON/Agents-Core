"""Unit tests for hub-only Phase 3 host strip + top3 on monitor_payload()."""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from lib import portfolio as pf
from tools import host_fill, portfolio_push

T = datetime(2026, 12, 27, 4, 0, 0, tzinfo=timezone.utc)


class FakeCursor:
    def __init__(self, rows):
        self._rows = rows

    def fetchall(self):
        return self._rows


class FakeHubConn:
    """Minimal hub connection serving only `hosts` and `job_resource_samples`."""

    def __init__(self, hosts=(), samples=(), *, fail_hosts=None, fail_samples=None):
        self.hosts = list(hosts)
        self.samples = list(samples)
        self.fail_hosts = fail_hosts
        self.fail_samples = fail_samples
        self.queries = []

    def execute(self, sql, params=()):
        self.queries.append((sql, params))
        if "FROM hosts" in sql:
            if self.fail_hosts:
                raise self.fail_hosts
            return FakeCursor(self.hosts)
        if "FROM job_resource_samples" in sql:
            if self.fail_samples:
                raise self.fail_samples
            return FakeCursor(self.samples)
        return FakeCursor([])


def _sqlite_hub(hosts=(), samples=()):
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        CREATE TABLE hosts (
            host TEXT PRIMARY KEY,
            status TEXT,
            probed_at TEXT,
            free_gb REAL,
            ram_free_gb REAL,
            cpus INTEGER,
            load_per_core REAL,
            ram_total_gb REAL,
            disk_total_gb REAL,
            cpu_pct REAL,
            config_json TEXT
        );
        CREATE TABLE job_resource_samples (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            host TEXT NOT NULL,
            project TEXT NOT NULL,
            peak_ram_gb REAL,
            sampled_at TEXT NOT NULL
        );
        """
    )
    for h in hosts:
        conn.execute(
            "INSERT INTO hosts (host, status, probed_at, free_gb, ram_free_gb, cpus, load_per_core, "
            "ram_total_gb, disk_total_gb, cpu_pct, config_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                h["host"],
                h.get("status"),
                h.get("probed_at"),
                h.get("free_gb"),
                h.get("ram_free_gb"),
                h.get("cpus"),
                h.get("load_per_core"),
                h.get("ram_total_gb"),
                h.get("disk_total_gb"),
                h.get("cpu_pct"),
                h.get("config_json"),
            ),
        )
    for s in samples:
        conn.execute(
            "INSERT INTO job_resource_samples (host, project, peak_ram_gb, sampled_at) VALUES (?, ?, ?, ?)",
            (s["host"], s["project"], s["peak_ram_gb"], s["sampled_at"]),
        )
    return conn


def test_default_monitor_payload_omits_host_strip_and_never_probes(monkeypatch):
    def boom():
        raise AssertionError("must never probe live")

    monkeypatch.setattr(host_fill, "collect", boom)
    monkeypatch.setattr(pf, "_monitor_all", lambda *a, **kw: [])
    payload = pf.monitor_payload(T, conn=FakeHubConn(), version=1)
    assert "host_strip" not in payload


def test_host_strip_fresh_stale_offline_left_excluded_and_future_skew(monkeypatch):
    def boom():
        raise AssertionError("must never probe live")

    monkeypatch.setattr(host_fill, "collect", boom)
    monkeypatch.setattr(pf, "_monitor_all", lambda *a, **kw: [])
    conn = FakeHubConn(
        hosts=[
            {
                "host": "contabo",
                "status": "online",
                "probed_at": (T - timedelta(seconds=60)).isoformat(),
                "load_per_core": 0.699,
                "ram_free_gb": 2.44,
                "free_gb": 11.74,
                "config_json": json.dumps({"ram_total_gb": 8.0, "disk_total_gb": 72.0}),
            },
            {
                "host": "winbox",
                "status": "online",
                "probed_at": (T - timedelta(seconds=601)).isoformat(),  # > 600s -> stale
                "load_per_core": 0.12,
                "ram_free_gb": 8.4,
                "free_gb": 85.0,
            },
            {
                "host": "mac",
                "status": "offline",
                "probed_at": (T - timedelta(seconds=30)).isoformat(),
                "load_per_core": 0.25,
                "ram_free_gb": 3.0,
                "free_gb": 9.5,
            },
            {
                "host": "drill-20261003-142539",
                "status": "left",
                "probed_at": (T - timedelta(seconds=10)).isoformat(),
                "load_per_core": 0.1,
                "ram_free_gb": 1.0,
                "free_gb": 10.0,
            },
            {
                "host": "node-b",
                "status": "online",
                "probed_at": (T + timedelta(seconds=301)).isoformat(),  # future skew -> stale
                "load_per_core": 0.5,
                "ram_free_gb": 4.0,
                "free_gb": 40.0,
            },
        ],
        samples=[
            {"host": "contabo", "project": "paseo", "ram_gb": 1.4},
            {"host": "contabo", "project": "mooniex-console", "ram_gb": 0.9},
            {"host": "contabo", "project": "mooniex-lunar", "ram_gb": 0.6},
            {"host": "contabo", "project": "tiny-proj", "ram_gb": 0.1},
            {"host": "contabo", "project": "session_SecretLeak123", "ram_gb": 9.9},
            {"host": "winbox", "project": "ea-mt5", "ram_gb": 0.51},
        ],
    )
    payload = pf.monitor_payload(T, conn=conn, version=1, include_hosts=True)
    strip = payload["host_strip"]
    assert strip["stale_after_s"] == 600
    by_name = {h["name"]: h for h in strip["hosts"]}
    assert [h["name"] for h in strip["hosts"]] == ["contabo", "winbox", "mac", "node-b"]
    assert "drill-20261003-142539" not in by_name

    c = by_name["contabo"]
    assert c["online"] is True
    assert c["stale"] is False
    assert c["age_s"] == 60
    assert c["load_per_core"] == 0.7
    assert c["free_ram_gb"] == 2.4
    assert c["free_disk_gb"] == 11.7
    # all three sensors known: disk used = 1 - 11.74/72 = 83.7% (highest over ram 69.5% and cpu 69.9%)
    assert c["highest_fill_pct"] == 83.7
    assert c["top3"] == [
        {"project_name": "paseo", "ram_gb": 1.4},
        {"project_name": "mooniex-console", "ram_gb": 0.9},
        {"project_name": "mooniex-lunar", "ram_gb": 0.6},
    ]

    w = by_name["winbox"]
    assert w["online"] is True
    assert w["stale"] is True
    assert w["age_s"] == 601
    # missing ram_total_gb / disk_total_gb -> must NOT publish load-only percentage
    assert w["highest_fill_pct"] is None
    assert w["top3"] == [{"project_name": "ea-mt5", "ram_gb": 0.51}]

    m = by_name["mac"]
    assert m["online"] is False
    assert m["stale"] is False
    assert m["age_s"] == 30
    assert m["highest_fill_pct"] is None

    b = by_name["node-b"]
    assert b["online"] is True
    assert b["stale"] is True
    assert b["age_s"] is None


def test_partial_sensors_always_return_null_highest_fill_pct():
    # mac example: load 20% known, disk/ram totals missing -> must return None (never 20%)
    conn = FakeHubConn(
        hosts=[
            {
                "host": "mac",
                "status": "online",
                "probed_at": (T - timedelta(seconds=20)).isoformat(),
                "load_per_core": 0.2,
                "ram_free_gb": 2.0,
                "free_gb": 9.5,
            },
            {
                "host": "contabo",
                "status": "online",
                "probed_at": (T - timedelta(seconds=20)).isoformat(),
                "load_per_core": 3.42,
                "ram_free_gb": 2.0,
                "free_gb": 11.7,
                "ram_total_gb": 8.0,  # disk_total_gb still missing -> None
            },
            {
                "host": "winbox",
                "status": "online",
                "probed_at": (T - timedelta(seconds=20)).isoformat(),
                "cpu_pct": 14.0,
                "ram_free_gb": 8.4,
                "ram_total_gb": 16.0,
                "free_gb": 85.0,
                "disk_total_gb": 475.0,
            },
        ]
    )
    by_name = {h["name"]: h for h in pf._host_strip_block(T, conn=conn)["hosts"]}
    assert by_name["mac"]["highest_fill_pct"] is None
    assert by_name["contabo"]["highest_fill_pct"] is None
    # all three known on winbox -> disk used 82.1% (highest over ram 47.5% and cpu 14.0%)
    assert by_name["winbox"]["highest_fill_pct"] == 82.1


@pytest.mark.parametrize("age_s,want_stale", [(600, False), (601, True)])
def test_stale_boundary_at_600_seconds(age_s, want_stale):
    conn = FakeHubConn(
        hosts=[
            {
                "host": "contabo",
                "status": "online",
                "probed_at": (T - timedelta(seconds=age_s)).isoformat(),
                "load_per_core": 0.5,
                "ram_free_gb": 4.0,
                "free_gb": 20.0,
            }
        ]
    )
    strip = pf._host_strip_block(T, conn=conn)
    c = strip["hosts"][0]
    assert c["age_s"] == age_s
    assert c["stale"] is want_stale


def test_missing_table_degrades_cleanly_but_permission_error_propagates():
    conn = FakeHubConn(
        fail_hosts=RuntimeError("no such table: hosts"),
        fail_samples=RuntimeError('relation "job_resource_samples" does not exist'),
    )
    strip = pf._host_strip_block(T, conn=conn)
    assert [h["name"] for h in strip["hosts"]] == ["contabo", "winbox", "mac"]
    for h in strip["hosts"]:
        assert h["online"] is False
        assert h["stale"] is True
        assert h["age_s"] is None
        assert h["highest_fill_pct"] is None
        assert h["top3"] == []

    # Permission/connection errors that merely mention the table name must NOT be swallowed
    perm_conn = FakeHubConn(fail_hosts=RuntimeError("permission denied for table hosts"))
    with pytest.raises(RuntimeError, match="permission denied"):
        pf._host_strip_block(T, conn=perm_conn)

    op_conn = FakeHubConn(fail_samples=ConnectionError("connection reset reading job_resource_samples"))
    with pytest.raises(ConnectionError, match="connection reset"):
        pf._host_strip_block(T, conn=op_conn)


def test_sqlite_end_to_end_top3_window_and_rounding():
    conn = _sqlite_hub(
        hosts=[
            {
                "host": "contabo",
                "status": "online",
                "probed_at": (T - timedelta(seconds=45)).isoformat(),
                "load_per_core": 1.25,
                "ram_free_gb": 1.9,
                "ram_total_gb": 8.0,
                "free_gb": 10.5,
                "disk_total_gb": 72.0,
            }
        ],
        samples=[
            {"host": "contabo", "project": "old-job", "peak_ram_gb": 9.0, "sampled_at": (T - timedelta(hours=25)).isoformat()},
            {"host": "contabo", "project": "alpha", "peak_ram_gb": 1.2, "sampled_at": (T - timedelta(hours=1)).isoformat()},
            {"host": "contabo", "project": "alpha", "peak_ram_gb": 1.8, "sampled_at": (T - timedelta(minutes=10)).isoformat()},
            {"host": "contabo", "project": "beta", "peak_ram_gb": 0.9, "sampled_at": (T - timedelta(minutes=20)).isoformat()},
            {"host": "contabo", "project": "gamma", "peak_ram_gb": 0.5, "sampled_at": (T - timedelta(minutes=30)).isoformat()},
            {"host": "contabo", "project": "delta", "peak_ram_gb": 0.2, "sampled_at": (T - timedelta(minutes=40)).isoformat()},
            {"host": "contabo", "project": "   ", "peak_ram_gb": 5.0, "sampled_at": (T - timedelta(minutes=5)).isoformat()},
        ],
    )
    strip = pf._host_strip_block(T, conn=conn)
    c = strip["hosts"][0]
    assert c["highest_fill_pct"] == 125.0
    assert c["top3"] == [
        {"project_name": "alpha", "ram_gb": 1.8},
        {"project_name": "beta", "ram_gb": 0.9},
        {"project_name": "gamma", "ram_gb": 0.5},
    ]


def test_portfolio_push_passes_include_hosts_only_when_enabled(monkeypatch, tmp_path):
    monkeypatch.setattr(portfolio_push, "VERSION_FILE", tmp_path / "missing.version")
    monkeypatch.setenv("PORTFOLIO_MONITOR_V", "2")
    calls = []
    monkeypatch.setattr(pf, "monitor_payload", lambda **kw: calls.append(kw) or {"ok": True})

    monkeypatch.delenv("PORTFOLIO_INCLUDE_HOSTS", raising=False)
    portfolio_push.build_payload()
    assert calls[-1] == {"version": 2}

    monkeypatch.setenv("PORTFOLIO_INCLUDE_HOSTS", "1")
    portfolio_push.build_payload()
    assert calls[-1] == {"version": 2, "include_hosts": True}


def test_only_the_publisher_turns_the_host_strip_on_by_default(monkeypatch, tmp_path):
    monkeypatch.setattr(portfolio_push, "VERSION_FILE", tmp_path / "missing.version")
    monkeypatch.setenv("PORTFOLIO_MONITOR_V", "2")
    monkeypatch.setattr(pf, "monitor_payload", lambda **kw: kw)

    monkeypatch.delenv("PORTFOLIO_INCLUDE_HOSTS", raising=False)
    assert portfolio_push.publisher_payload() == {"version": 2, "include_hosts": True}
    assert portfolio_push.build_payload() == {"version": 2}  # the COS gate's call: org_coo cannot read hosts

    monkeypatch.setenv("PORTFOLIO_INCLUDE_HOSTS", "0")
    assert portfolio_push.publisher_payload() == {"version": 2}


def test_host_strip_does_not_add_tables_to_coo_monitor_functions():
    import inspect
    src = "".join(
        inspect.getsource(getattr(pf, name))
        for name in ("monitor_payload", "_monitor_all", "_v2_rows", "_monitor_v2", "_order_progress")
    )
    assert "FROM hosts" not in src
    assert "FROM job_resource_samples" not in src
