"""Offline tests for tools/usage_monitor_push.py (IRON-RULES §54 push model)."""
from __future__ import annotations

import datetime as dt
import json
import sqlite3
import sys
from contextlib import nullcontext
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools import usage_monitor_push as ump  # noqa: E402


def _seed_sqlite_hub() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        CREATE TABLE spend_entries (
            spend_id TEXT PRIMARY KEY, lane TEXT, provider TEXT, unit TEXT,
            reserved_amount REAL, settled_amount REAL, status TEXT,
            reserved_by TEXT, created_at TEXT, result TEXT, cause TEXT
        );
        CREATE TABLE spend_grants (
            grant_id TEXT PRIMARY KEY, card_id TEXT UNIQUE, lane TEXT,
            unit TEXT, amount REAL, granted_at TEXT, expires_at TEXT, scope TEXT
        );
        CREATE TABLE token_usage (
            app TEXT, call_id TEXT, ts TEXT, date_bkk TEXT, host TEXT, surface TEXT,
            plan_or_api TEXT, model TEXT, role TEXT, lane TEXT, session_id TEXT,
            parent_session TEXT, task_id TEXT, project TEXT,
            input_tokens INTEGER, cache_write_tokens INTEGER, cache_read_tokens INTEGER,
            output_tokens INTEGER, thinking_tokens INTEGER, source_version TEXT
        );
        CREATE TABLE token_daily_rollups (
            date_bkk TEXT, host TEXT, app TEXT, surface TEXT, plan_or_api TEXT,
            model TEXT, lane TEXT, role TEXT, project TEXT, session_id TEXT,
            calls INTEGER, input_tokens INTEGER, cache_write_tokens INTEGER,
            cache_read_tokens INTEGER, output_tokens INTEGER, thinking_tokens INTEGER
        );
        CREATE TABLE token_collector_health (
            host TEXT PRIMARY KEY, last_success_at TEXT, last_error_at TEXT,
            last_error TEXT, spool_bytes INTEGER, rows_written_total INTEGER
        );
        """
    )
    conn.execute(
        "INSERT INTO spend_entries VALUES ('s1','cmo','fal','usd',5.0,3.5,'settled','cmo-1','2026-12-26T02:00:00Z','rejected','prompt')"
    )
    conn.execute(
        "INSERT INTO spend_entries VALUES ('s2','cmo','fal','usd',2.0,2.0,'settled','cmo-1','2026-12-24T02:00:00Z','used',NULL)"
    )
    conn.execute(
        "INSERT INTO spend_grants VALUES ('gr-1','RUN-20261226-0001-abcd','cmo','usd',10.0,'2026-12-26T01:00:00Z','2026-12-26T16:59:59Z','day')"
    )
    conn.execute(
        "INSERT INTO token_usage VALUES ('claude','c1','2026-12-26T03:00:00Z','2026-12-26','contabo','cli','plan','opus-5-6','cto','cto','s1','','','',100,20,500,30,5,'v1')"
    )
    conn.execute(
        "INSERT INTO token_daily_rollups VALUES ('2026-12-25','mac','agy','cli','plan','gemini-helium','unassigned','unassigned','','',2,200,0,1000,50,0)"
    )
    conn.execute(
        "INSERT INTO token_collector_health VALUES ('contabo','2026-12-26T06:48:00Z',NULL,NULL,0,10)"
    )
    conn.execute(
        "INSERT INTO token_collector_health VALUES ('mac','2026-12-26T06:00:00Z',NULL,NULL,2048,5)"
    )
    conn.commit()
    return conn


def test_build_payload_full_and_unknown_balance_never_zero(tmp_path: Path):
    snaps = tmp_path / "snapshots.jsonl"
    snaps.write_text(
        json.dumps({"ts": "2026-12-26T06:45:00Z", "providers": {"fal": {"balance_usd": 12.34}}}) + "\n",
        encoding="utf-8",
    )
    conn = _seed_sqlite_hub()
    now = dt.datetime(2026, 12, 26, 6, 50, tzinfo=dt.timezone.utc)
    payload = ump.build_payload(
        conn_ctx=lambda: nullcontext(conn),
        snapshots_path=snaps,
        now=now,
        month_cap=80.0,
    )
    assert payload["v"] == 1
    assert payload["spend"]["ready"] is True
    assert payload["spend"]["spent_month"] == 5.5
    assert payload["spend"]["spent_day"] == 3.5
    assert payload["spend"]["waste"]["used"] == 1
    assert payload["spend"]["waste"]["rejected"] == 1
    assert payload["spend"]["waste"]["by_cause"] == [{"cause": "prompt", "count": 1, "amount": 3.5}]
    assert len(payload["spend"]["grants"]) == 1

    provs = {p["id"]: p for p in payload["spend"]["providers"]}
    assert provs["fal"]["balance"] == 12.34 and provs["fal"]["freshness"] == "read_at"
    # Gemini has no balance feed -> MUST be None + unknown, NEVER 0!
    assert provs["gemini"]["balance"] is None and provs["gemini"]["freshness"] == "unknown"

    col = {c["host"]: c for c in payload["tokens"]["collectors"]}
    assert col["contabo"]["status"] == "healthy"
    assert col["mac"]["status"] == "stale" and col["mac"]["spool_bytes"] == 2048
    assert col["winbox"]["status"] == "no_data"

    w7 = payload["tokens"]["windows"]["7d"]
    assert w7["calls"] == 3 and w7["input_tokens"] == 300
    assert w7["unassigned_pct"] > 50.0
    conn.close()


def test_build_payload_missing_tables_graceful(tmp_path: Path):
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    now = dt.datetime(2026, 12, 26, 6, 50, tzinfo=dt.timezone.utc)
    payload = ump.build_payload(
        conn_ctx=lambda: nullcontext(conn),
        snapshots_path=tmp_path / "missing.jsonl",
        now=now,
    )
    assert payload["spend"]["ready"] is False
    assert payload["spend"]["month_room"] is None
    assert payload["tokens"]["ready"] is False
    assert all(p["balance"] is None and p["freshness"] == "unknown" for p in payload["spend"]["providers"])
    conn.close()


def test_dry_run_cli_outputs_valid_json(tmp_path: Path, capsys):
    assert ump.main(["--dry-run", "--snapshots", str(tmp_path / "none.jsonl")]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["v"] == 1 and "spend" in out and "tokens" in out
