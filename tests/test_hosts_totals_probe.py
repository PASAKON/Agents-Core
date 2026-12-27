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


def test_router_cap_reason_ignores_none_totals_and_holds_winbox_ph_without_ceo_hold():
    from lib import router

    policy = {"fill_limit_pct": 90}
    ph_task = {"role": "project_head", "project": "CtoDesk"}

    # Row with the 3 new columns present as None must NOT be treated as sensor-capable.
    empty_totals_row = {
        "host": "winbox",
        "ram_free_gb": 8.0,
        "free_gb": 85.0,
        "load_per_core": 0.90,
        "ram_total_gb": None,
        "disk_total_gb": None,
        "cpu_pct": None,
    }
    assert router._cap_reason("winbox", empty_totals_row, ph_task, policy, pin=None) == (None, False)

    # Row with real totals and NO ceo_hold IS sensor-capable; fail-closed gate refuses a winbox PH.
    real_totals_row = {
        "host": "winbox",
        "ram_free_gb": 8.0,
        "ram_total_gb": 16.0,
        "free_gb": 85.0,
        "disk_total_gb": 475.0,
        "cpu_pct": 10.0,
        "load_per_core": 0.10,
    }
    assert router._cap_reason("winbox", real_totals_row, ph_task, policy, pin=None) == (
        "PC lease held or unknown",
        False,
    )
    # A non-PH task passes on the same row when ceo_hold is absent.
    worker_task = {"role": "developer", "project": "CtoDesk"}
    assert router._cap_reason("winbox", real_totals_row, worker_task, policy, pin=None) == (None, False)
