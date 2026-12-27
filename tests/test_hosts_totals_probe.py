"""Tests that verb_probe() writes Phase 3 host totals cleanly both BEFORE and AFTER the 3 columns exist."""
from __future__ import annotations

from lib import db as db_mod
from tools import node_dispatch


def _stub_probe(monkeypatch):
    monkeypatch.setattr(node_dispatch, "_self_host", lambda: "contabo")
    monkeypatch.setattr(node_dispatch, "_os_name", lambda: "linux")
    monkeypatch.setattr(node_dispatch, "_cpu_facts", lambda: (4, 0.75))
    monkeypatch.setattr(node_dispatch, "_measure_provides", lambda: ({}, []))
    monkeypatch.setattr(node_dispatch, "_running_workers", lambda host: 1)
    monkeypatch.setattr(node_dispatch, "_git_version", lambda: "abc123")
    monkeypatch.setattr(node_dispatch, "_installed_runners", lambda: ["claude"])
    monkeypatch.setattr(node_dispatch, "_is_windows", lambda: False)
    monkeypatch.setattr(
        node_dispatch,
        "_fill_facts",
        lambda: {
            "ram_total_gb": 8.0,
            "ram_free_gb": 2.4,
            "cpu_pct": None,
            "disk_total_gb": 72.0,
            "free_gb": 11.7,
        },
    )


def test_verb_probe_skips_totals_before_columns_exist(monkeypatch):
    _stub_probe(monkeypatch)
    seen = []
    monkeypatch.setattr(db_mod, "host_table_columns", lambda: {"host", "free_gb", "ram_free_gb", "load_per_core"})
    monkeypatch.setattr(db_mod, "upsert_host", lambda host, **kw: seen.append((host, kw)))

    node_dispatch.verb_probe()
    assert len(seen) == 1
    host, kw = seen[0]
    assert host == "contabo"
    assert kw["free_gb"] == 11.7
    assert "ram_total_gb" not in kw
    assert "disk_total_gb" not in kw
    assert "cpu_pct" not in kw


def test_verb_probe_writes_totals_after_columns_exist(monkeypatch):
    _stub_probe(monkeypatch)
    seen = []
    monkeypatch.setattr(
        db_mod,
        "host_table_columns",
        lambda: {"host", "free_gb", "ram_free_gb", "load_per_core", "ram_total_gb", "disk_total_gb", "cpu_pct"},
    )
    monkeypatch.setattr(db_mod, "upsert_host", lambda host, **kw: seen.append((host, kw)))

    node_dispatch.verb_probe()
    assert len(seen) == 1
    _, kw = seen[0]
    assert kw["ram_total_gb"] == 8.0
    assert kw["disk_total_gb"] == 72.0
    assert kw["cpu_pct"] == 75.0


def test_verb_probe_retries_without_totals_on_undefined_column_race(monkeypatch):
    _stub_probe(monkeypatch)
    seen = []
    monkeypatch.setattr(
        db_mod,
        "host_table_columns",
        lambda: {"host", "ram_total_gb", "disk_total_gb", "cpu_pct"},
    )

    def flaky_upsert(host, **kw):
        seen.append((host, kw))
        if "ram_total_gb" in kw:
            raise RuntimeError('column "ram_total_gb" of relation "hosts" does not exist')

    monkeypatch.setattr(db_mod, "upsert_host", flaky_upsert)
    node_dispatch.verb_probe()
    assert len(seen) == 2
    assert "ram_total_gb" in seen[0][1]
    assert "ram_total_gb" not in seen[1][1]
