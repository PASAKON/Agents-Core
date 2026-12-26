"""Acceptance tests (a)-(f) for Token Usage Back Office Collector v1 (O-20261226-0753-f840)."""
from __future__ import annotations

import datetime as dt
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from lib import token_bindings, token_parsers  # noqa: E402
from tools import token_collect as tc, token_profile  # noqa: E402

SECRET_SENTINEL = "SUPER_SECRET_PROMPT_TEXT_DO_NOT_STORE_987654"


def _write_jsonl(path: Path, rows: list[dict], *, trailing_partial: str = "") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows) + trailing_partial
    path.write_text(text, encoding="utf-8")


def _seed_transcripts(tmp_path: Path):
    # Claude: 2 blocks sharing message.id "msg_1" (must dedupe!) + 1 second message "msg_2"
    claude_dir = tmp_path / "claude"
    _write_jsonl(claude_dir / "proj" / "sess-claude-1.jsonl", [
        {
            "type": "user",
            "sessionId": "sess-claude-1",
            "message": {"content": SECRET_SENTINEL},
        },
        {
            "type": "assistant",
            "sessionId": "sess-claude-1",
            "timestamp": "2026-12-25T10:00:00Z",
            "message": {
                "id": "msg_1",
                "model": "claude-opus-5-6",
                "content": [{"type": "text", "text": SECRET_SENTINEL}],
                "usage": {
                    "input_tokens": 100,
                    "cache_creation_input_tokens": 50,
                    "cache_read_input_tokens": 400,
                    "output_tokens": 25,
                },
            },
        },
        {
            "type": "assistant",
            "sessionId": "sess-claude-1",
            "timestamp": "2026-12-25T10:00:01Z",
            "message": {
                "id": "msg_1",  # duplicate content block!
                "model": "claude-opus-5-6",
                "content": [{"type": "tool_use", "name": "Bash", "input": {"command": SECRET_SENTINEL}}],
                "usage": {
                    "input_tokens": 100,
                    "cache_creation_input_tokens": 50,
                    "cache_read_input_tokens": 400,
                    "output_tokens": 25,
                },
            },
        },
    ])

    # AGY CLI: 1 normal row + 1 historical row with NO model (must store "unknown", never drop!)
    agy_cli = tmp_path / "agy-cli"
    _write_jsonl(agy_cli / "conv-agy-1" / ".system_generated" / "logs" / "transcript.jsonl", [
        {
            "type": "PLANNER_RESPONSE",
            "step_index": 1,
            "created_at": "2026-12-25T10:05:00Z",
            "model": "gemini-helium",
            "input_tokens": 200,
            "cache_read_tokens": 1000,
            "output_tokens": 60,
            "text": SECRET_SENTINEL,
        },
        {
            "type": "PLANNER_RESPONSE",
            "step_index": 2,
            "created_at": "2026-12-25T10:06:00Z",
            "input_tokens": 30,
            "cache_read_tokens": 0,
            "output_tokens": 10,
            "text": SECRET_SENTINEL,
        },
    ])

    # AGY Desktop App (unregistered!)
    agy_desk = tmp_path / "agy-desktop"
    _write_jsonl(agy_desk / "conv-desk-99" / ".system_generated" / "logs" / "transcript.jsonl", [
        {
            "type": "PLANNER_RESPONSE",
            "step_index": 1,
            "created_at": "2026-12-25T11:00:00Z",
            "model": "gemini-pro",
            "input_tokens": 50,
            "cache_read_tokens": 100,
            "output_tokens": 20,
            "text": SECRET_SENTINEL,
        },
    ])

    # Codex: cumulative total_token_usage across 2 turns (delta math!)
    codex_dir = tmp_path / "codex"
    _write_jsonl(codex_dir / "2026" / "12" / "25" / "rollout-1.jsonl", [
        {"type": "session_meta", "payload": {"id": "thread-codex-1", "model": "gpt-5-codex"}},
        {
            "type": "event_msg",
            "timestamp": "2026-12-25T10:10:00Z",
            "payload": {
                "type": "token_count",
                "info": {
                    "total_token_usage": {
                        "input_tokens": 420,
                        "cached_input_tokens": 300,
                        "output_tokens": 40,
                        "reasoning_output_tokens": 10,
                    }
                },
            },
        },
        {
            "type": "event_msg",
            "timestamp": "2026-12-25T10:11:00Z",
            "payload": {
                "type": "token_count",
                "info": {
                    "total_token_usage": {
                        "input_tokens": 700,
                        "cached_input_tokens": 500,
                        "output_tokens": 90,
                        "reasoning_output_tokens": 25,
                    }
                },
            },
        },
    ])
    return claude_dir, agy_cli, agy_desk, codex_dir


def test_acceptance_a_b_c_e_f_collector_and_bindings(tmp_path: Path):
    claude_dir, agy_cli, agy_desk, codex_dir = _seed_transcripts(tmp_path)
    state_dir = tmp_path / "state"
    now = dt.datetime(2026, 12, 25, 12, 0, tzinfo=dt.timezone.utc)

    # (c) 3-provider switch binding for one room cto-c93d9ff5
    for prov, tid in (("claude", "sess-claude-1"), ("codex", "thread-codex-1"), ("agy", "conv-agy-1")):
        assert token_bindings.record_binding(
            prov, tid, role="cto", lane="cto", session_id="c93d9ff5", host="contabo", state_dir=state_dir
        )

    with tc.TokenStore(":memory:") as store:
        # First collect
        r1 = tc.collect_once(
            store, host="contabo", state_dir=state_dir,
            claude_dir=claude_dir, agy_cli_dir=agy_cli, agy_desktop_dir=agy_desk, codex_dir=codex_dir, now=now,
        )
        assert r1["ok"] is True and r1["inserted"] == 6

        # (a) Idempotency: second run adds 0 rows (both via offset cursor AND after resetting offsets.json)
        r2 = tc.collect_once(
            store, host="contabo", state_dir=state_dir,
            claude_dir=claude_dir, agy_cli_dir=agy_cli, agy_desktop_dir=agy_desk, codex_dir=codex_dir, now=now,
        )
        assert r2["inserted"] == 0
        (state_dir / "offsets.json").unlink()
        r3 = tc.collect_once(
            store, host="contabo", state_dir=state_dir,
            claude_dir=claude_dir, agy_cli_dir=agy_cli, agy_desktop_dir=agy_desk, codex_dir=codex_dir, now=now,
        )
        assert r3["inserted"] == 0

        # (b) Exact sum match per app, including no-model AGY row stored as "unknown"
        rows = [dict(r) for r in store.conn.execute("SELECT * FROM token_usage").fetchall()]
        by_app = {}
        for row in rows:
            by_app.setdefault(row["app"], []).append(row)

        assert sum(r["input_tokens"] for r in by_app["claude"]) == 100
        assert sum(r["cache_write_tokens"] for r in by_app["claude"]) == 50
        assert sum(r["cache_read_tokens"] for r in by_app["claude"]) == 400
        assert sum(r["output_tokens"] for r in by_app["claude"]) == 25

        assert any(r["model"] == "unknown" and r["input_tokens"] == 30 for r in by_app["agy"])
        assert sum(r["input_tokens"] for r in by_app["agy"]) == 280  # 200 + 30 + 50
        # OpenAI/Codex total_input minus cached_input -> uncached new input: (420-300) + (280-200) = 200
        assert sum(r["input_tokens"] for r in by_app["codex"]) == 200
        assert sum(r["cache_read_tokens"] for r in by_app["codex"]) == 500
        assert sum(r["output_tokens"] for r in by_app["codex"]) == 90  # 40 + (90-40)
        assert sum(r["thinking_tokens"] for r in by_app["codex"]) == 25  # 10 + (25-10)

        # (c) All 3 providers of cto-c93d9ff5 map to lane="cto", session_id="c93d9ff5"
        bound = [r for r in rows if r["session_id"] == "c93d9ff5"]
        assert {r["app"] for r in bound} == {"claude", "codex", "agy"}
        assert all(r["lane"] == "cto" for r in bound)

        # (e) Unregistered Desktop App session maps to lane="unassigned", surface="desktop_app"
        desk = [r for r in rows if r["surface"] == "desktop_app"]
        assert len(desk) == 1 and desk[0]["lane"] == "unassigned"

        # (f) ZERO message text anywhere in token_usage or rollups
        store.rebuild_rollup_for_day("2026-12-25")
        dump = json.dumps(rows) + json.dumps([dict(r) for r in store.conn.execute("SELECT * FROM token_daily_rollups").fetchall()])
        assert SECRET_SENTINEL not in dump


def test_acceptance_d_stale_collector_alert_when_probe_alive():
    now = dt.datetime(2026, 12, 26, 1, 0, tzinfo=dt.timezone.utc)
    fresh_probe = (now - dt.timedelta(seconds=30)).isoformat()
    stale_ok = now - dt.timedelta(minutes=20)
    with tc.TokenStore(":memory:") as store:
        store.record_health("contabo", success=True, now=stale_ok)
        store.record_health("contabo", success=False, now=now, error="db timeout")
        alerts = tc.check_stale_collectors(store, {"contabo": fresh_probe}, now=now, max_age_s=900)
        assert len(alerts) == 1
        assert alerts[0]["host"] == "contabo"
        assert alerts[0]["reason"] == "stale_collector"
        assert alerts[0]["last_error"] == "db timeout"


def test_acceptance_f_45d_prune_gate_and_20mb_spool_cap(tmp_path: Path):
    old_now = dt.datetime(2026, 11, 1, 10, 0, tzinfo=dt.timezone.utc)
    now = dt.datetime(2026, 12, 26, 10, 0, tzinfo=dt.timezone.utc)
    with tc.TokenStore(":memory:") as store:
        store.insert_rows([{
            "app": "claude", "call_id": "old-1", "ts": old_now.isoformat(), "date_bkk": "2026-11-01",
            "host": "contabo", "surface": "cli", "plan_or_api": "plan", "model": "opus-5-6",
            "role": "cto", "lane": "cto", "session_id": "c93d9ff5", "parent_session": "",
            "task_id": "", "project": "", "input_tokens": 100, "cache_write_tokens": 0,
            "cache_read_tokens": 0, "output_tokens": 10, "thinking_tokens": 0, "source_version": "v1",
        }])
        # Corrupt rollup -> MUST refuse deletion
        store.rebuild_rollup_for_day("2026-11-01")
        store.conn.execute("UPDATE token_daily_rollups SET input_tokens=999 WHERE date_bkk='2026-11-01'")
        store.conn.commit()
        res_bad = tc.prune_old_raw_rows(store, keep_days=45, now=now, rebuild_rollups=False)
        assert res_bad["pruned_days"] == [] and len(res_bad["refused_days"]) == 1
        assert store.conn.execute("SELECT COUNT(*) FROM token_usage").fetchone()[0] == 1

        # Matching rollup -> deletes raw rows
        res_ok = tc.prune_old_raw_rows(store, keep_days=45, now=now, rebuild_rollups=True)
        assert res_ok["pruned_days"] == ["2026-11-01"]
        assert store.conn.execute("SELECT COUNT(*) FROM token_usage").fetchone()[0] == 0

    # 20 MB spool cap preserves byte offsets and records spool_full alert
    claude_dir, agy_cli, agy_desk, codex_dir = _seed_transcripts(tmp_path)
    state_dir = tmp_path / "spool-state"
    with tc.TokenStore(":memory:") as store:
        r = tc.collect_once(
            store, host="contabo", state_dir=state_dir,
            claude_dir=claude_dir, agy_cli_dir=agy_cli, agy_desktop_dir=agy_desk, codex_dir=codex_dir,
            now=now, simulate_db_offline=True, max_spool_bytes=100,
        )
        assert r["ok"] is False and r["error"] == "spool_full"
        assert not (state_dir / "offsets.json").exists()
        health = store.get_health("contabo")
        assert health and health["last_error"] == "spool_full"


def test_token_profile_has_new_model_prices_and_uses_shared_parser():
    for model in ("opus-5-6", "sonnet-5-6", "haiku-5-5", "haiku-4-5"):
        assert model in token_profile.PRICES
    assert token_profile.token_parsers is token_parsers


def _make_fake_pg_get_conn(sqlite_conn, seen_sql: list[str] | None = None):
    """Context manager mimicking lib.db.get_conn() over an in-memory SQLite connection."""
    from contextlib import contextmanager

    class _FakeCur:
        def __init__(self, cur, rowcount: int):
            self._cur = cur
            self.rowcount = rowcount

        def fetchone(self):
            return self._cur.fetchone()

        def fetchall(self):
            return self._cur.fetchall()

    class _FakeConn:
        def executescript(self, script: str):
            # Rewrite Postgres types used in PG_DDL to SQLite-compatible syntax for the fake.
            sql = script.replace("TIMESTAMPTZ", "TEXT").replace("DATE", "TEXT").replace("BIGINT", "INTEGER")
            sqlite_conn.executescript(sql)

        def execute(self, sql: str, params=()):
            if seen_sql is not None:
                seen_sql.append(sql)
            cur = sqlite_conn.execute(sql, params)
            return _FakeCur(cur, cur.rowcount)

        def executemany(self, sql: str, seq_of_params):
            if seen_sql is not None:
                seen_sql.append(sql)
            before = sqlite_conn.total_changes
            cur = sqlite_conn.executemany(sql, seq_of_params)
            return _FakeCur(cur, sqlite_conn.total_changes - before)

    @contextmanager
    def _get_conn(*, timeout=None, readonly=False, path=None):
        yield _FakeConn()
        if not readonly:
            sqlite_conn.commit()

    return _get_conn


def test_portable_on_conflict_sql_and_postgres_store(monkeypatch, tmp_path: Path):
    import sqlite3
    from lib import db as db_mod

    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        CREATE TABLE tasks (
            id TEXT PRIMARY KEY,
            project TEXT NOT NULL,
            role TEXT NOT NULL,
            session_id TEXT
        );
        CREATE TABLE c_level_sessions (
            role TEXT NOT NULL,
            session_id TEXT NOT NULL,
            active_task_id TEXT,
            resume_uuid TEXT,
            PRIMARY KEY (role, session_id)
        );
        """
    )
    conn.execute("INSERT INTO tasks (id, project, role, session_id) VALUES (?, ?, ?, ?)",
                 ("task-1", "CtoTools", "project_head", "sess-hub-task"))
    conn.execute("INSERT INTO c_level_sessions (role, session_id, active_task_id, resume_uuid) VALUES (?, ?, ?, ?)",
                 ("cto", "c93d9ff5", "task-1", "sess-claude-1"))
    conn.commit()

    seen_sql: list[str] = []
    monkeypatch.setattr(db_mod, "get_conn", _make_fake_pg_get_conn(conn, seen_sql))

    store = tc.PostgresTokenStore()
    claude_dir, agy_cli, agy_desk, codex_dir = _seed_transcripts(tmp_path)
    state_dir = tmp_path / "pg-state"
    now = dt.datetime(2026, 12, 25, 12, 0, tzinfo=dt.timezone.utc)

    # No bindings.jsonl -> sess-claude-1 must resolve via hub c_level_sessions fallback (step 3)!
    r1 = tc.collect_once(
        store, host="mac", state_dir=state_dir,
        claude_dir=claude_dir, agy_cli_dir=agy_cli, agy_desktop_dir=agy_desk, codex_dir=codex_dir, now=now,
    )
    assert r1["ok"] is True and r1["inserted"] == 6
    assert any("ON CONFLICT (app, call_id) DO NOTHING" in s for s in seen_sql)
    assert not any("INSERT OR IGNORE" in s for s in seen_sql)

    claude_row = dict(conn.execute("SELECT * FROM token_usage WHERE app='claude'").fetchone())
    assert claude_row["role"] == "cto"
    assert claude_row["lane"] == "cto"
    assert claude_row["session_id"] == "c93d9ff5"
    assert claude_row["project"] == "CtoTools"

    # Re-run with cleared offsets -> ON CONFLICT DO NOTHING inserts 0
    (state_dir / "offsets.json").unlink()
    r2 = tc.collect_once(
        store, host="mac", state_dir=state_dir,
        claude_dir=claude_dir, agy_cli_dir=agy_cli, agy_desktop_dir=agy_desk, codex_dir=codex_dir, now=now,
    )
    assert r2["ok"] is True and r2["inserted"] == 0

    # Empty ts becomes NULL (safe for Postgres TIMESTAMPTZ)
    assert store.insert_rows([{
        "app": "codex", "call_id": "empty-ts-1", "ts": "", "date_bkk": "2026-12-25",
        "host": "mac", "surface": "cli", "plan_or_api": "plan", "model": "gpt-5-codex",
        "role": "cto", "lane": "cto", "session_id": "c93d9ff5", "parent_session": "",
        "task_id": "", "project": "", "input_tokens": 10, "cache_write_tokens": 0,
        "cache_read_tokens": 0, "output_tokens": 5, "thinking_tokens": 0, "source_version": "v1",
    }]) == 1
    ts_val = conn.execute("SELECT ts FROM token_usage WHERE call_id='empty-ts-1'").fetchone()[0]
    assert ts_val is None

    # Health persisted in hub table
    h = store.get_health("mac")
    assert h is not None and h["rows_written_total"] == 6

    # Prune works via store methods without store.conn
    prune_res = tc.prune_old_raw_rows(store, keep_days=1, now=dt.datetime(2026, 12, 28, 12, 0, tzinfo=dt.timezone.utc))
    assert prune_res["pruned_days"] == ["2026-12-25"]
    conn.close()


def test_real_hub_write_failure_spools_and_keeps_offsets_on_full(tmp_path: Path):
    class _FailingStore:
        def insert_rows(self, _rows):
            raise RuntimeError("hub down")

        def record_health(self, *_a, **_kw):
            raise RuntimeError("hub still down")

        def load_hub_sessions(self):
            return {}

    claude_dir, agy_cli, agy_desk, codex_dir = _seed_transcripts(tmp_path)
    state_dir = tmp_path / "fail-state"
    now = dt.datetime(2026, 12, 25, 12, 0, tzinfo=dt.timezone.utc)

    # First: spool_full leaves offsets.json absent and does not crash on record_health failure
    r_full = tc.collect_once(
        _FailingStore(), host="winbox", state_dir=state_dir,
        claude_dir=claude_dir, agy_cli_dir=agy_cli, agy_desktop_dir=agy_desk, codex_dir=codex_dir,
        now=now, max_spool_bytes=50,
    )
    assert r_full["ok"] is False and r_full["error"] == "spool_full"
    assert not (state_dir / "offsets.json").exists()

    # Second: normal outage spools rows and advances offsets
    r_sp = tc.collect_once(
        _FailingStore(), host="winbox", state_dir=state_dir,
        claude_dir=claude_dir, agy_cli_dir=agy_cli, agy_desktop_dir=agy_desk, codex_dir=codex_dir,
        now=now,
    )
    assert r_sp["ok"] is False and "db_offline_spooled" in r_sp["error"]
    spool_path = state_dir / "spool.jsonl"
    assert spool_path.is_file() and len(spool_path.read_text(encoding="utf-8").splitlines()) == 6

    # Third: draining still failing retains spool.jsonl intact
    r_keep = tc.collect_once(
        _FailingStore(), host="winbox", state_dir=state_dir,
        claude_dir=claude_dir, agy_cli_dir=agy_cli, agy_desktop_dir=agy_desk, codex_dir=codex_dir,
        now=now,
    )
    assert r_keep["ok"] is False
    assert spool_path.is_file() and len(spool_path.read_text(encoding="utf-8").splitlines()) == 6

    # Fourth: hub recovers -> drains spool into TokenStore and clears spool.jsonl
    with tc.TokenStore(":memory:") as ok_store:
        r_ok = tc.collect_once(
            ok_store, host="winbox", state_dir=state_dir,
            claude_dir=claude_dir, agy_cli_dir=agy_cli, agy_desktop_dir=agy_desk, codex_dir=codex_dir,
            now=now,
        )
        assert r_ok["ok"] is True and r_ok["inserted"] == 6
        assert not spool_path.exists()


def test_open_store_prefers_postgres_when_org_db_url_set(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("ORG_DB_URL", "postgresql://example/hub")
    assert isinstance(tc._open_store(state_dir=tmp_path), tc.PostgresTokenStore)
    explicit = tmp_path / "local.sqlite3"
    store = tc._open_store(state_dir=tmp_path, db_path=explicit)
    assert isinstance(store, tc.TokenStore)
    store.close()
    monkeypatch.delenv("ORG_DB_URL", raising=False)
    store2 = tc._open_store(state_dir=tmp_path)
    assert isinstance(store2, tc.TokenStore)
    store2.close()


def test_codex_guard_bridge_records_token_binding(tmp_path: Path):
    import os
    import subprocess

    bridge = ROOT / "scripts" / "hook-codex-guard-bridge.py"
    env = {
        **os.environ,
        "ORG_PASEO": "1",
        "CXO_ROLE": "project_head",
        "CXO_SESSION_ID": "testcodex1",
        "ORG_PH_LANE": "cto",
        "ORG_HOST": "contabo",
        "ORG_PH_PROJECT": "CtoTools",
    }
    bindings_file = ROOT / "state" / "token_collect" / "bindings.jsonl"
    existed = bindings_file.exists()
    before = bindings_file.read_text(encoding="utf-8") if existed else ""
    try:
        payload = {"conversationId": "thread-test-bind-1", "tool_name": "update_plan", "tool_input": {"plan": []}}
        cp = subprocess.run(
            [sys.executable, str(bridge), "PreToolUse"],
            input=json.dumps(payload),
            capture_output=True,
            text=True,
            env=env,
            timeout=15,
        )
        assert cp.returncode == 0, cp.stderr
        after_lines = bindings_file.read_text(encoding="utf-8").splitlines()
        matches = [json.loads(ln) for ln in after_lines if "thread-test-bind-1" in ln]
        assert len(matches) == 1
        assert matches[0]["provider"] == "codex"
        assert matches[0]["lane"] == "cto"
        assert matches[0]["session_id"] == "testcodex1"
        assert matches[0]["project"] == "CtoTools"
    finally:
        if existed:
            bindings_file.write_text(before, encoding="utf-8")
        elif bindings_file.exists():
            bindings_file.unlink()


def test_postgres_read_methods_do_no_ddl_and_partial_conflict_rowcount(monkeypatch):
    import sqlite3
    from lib import db as db_mod

    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        CREATE TABLE ph_state (
            session_id TEXT NOT NULL,
            project TEXT NOT NULL,
            owner TEXT NOT NULL,
            lane TEXT NOT NULL
        );
        """
    )
    conn.execute("INSERT INTO ph_state (session_id, project, owner, lane) VALUES (?, ?, ?, ?)",
                 ("42d94121", "CtoTools", "cto-c93d9ff5", "cto"))
    conn.commit()

    seen_sql: list[str] = []
    monkeypatch.setattr(db_mod, "get_conn", _make_fake_pg_get_conn(conn, seen_sql))
    store = tc.PostgresTokenStore()

    # Read methods before any write MUST NOT issue CREATE TABLE DDL and handle missing tables cleanly.
    assert store.get_health("contabo") is None
    assert store.day_raw_sums("2026-12-26") == (0, 0, 0, 0, 0)
    assert store.day_rollup_sums("2026-12-26") == (0, 0, 0, 0, 0)
    assert store.list_old_raw_days("2026-12-26") == []
    assert not any("CREATE TABLE" in s for s in seen_sql)

    # ph_state included in load_hub_sessions()
    hub = store.load_hub_sessions()
    assert hub["42d94121"]["lane"] == "cto"
    assert hub["42d94121"]["project"] == "CtoTools"
    assert hub["project_head-42d94121"]["role"] == "project_head"

    # Multi-row INSERT ... ON CONFLICT DO NOTHING returns exact inserted count on partial conflict
    def _row(cid: str):
        return {
            "app": "claude", "call_id": cid, "ts": "2026-12-26T00:00:00Z", "date_bkk": "2026-12-26",
            "host": "contabo", "surface": "cli", "plan_or_api": "plan", "model": "opus-5-6",
            "role": "cto", "lane": "cto", "session_id": "c93d9ff5", "parent_session": "",
            "task_id": "", "project": "", "input_tokens": 10, "cache_write_tokens": 0,
            "cache_read_tokens": 0, "output_tokens": 5, "thinking_tokens": 0, "source_version": "v1",
        }

    assert store.insert_rows([_row("m1"), _row("m2"), _row("m3")]) == 3
    assert store.insert_rows([_row("m2"), _row("m3"), _row("m4")]) == 1
    conn.close()


def test_collect_once_empty_collected_surfaces_health_failure(tmp_path: Path):
    class _HealthFailStore:
        def insert_rows(self, _rows):
            return 0

        def record_health(self, *_a, **_kw):
            raise RuntimeError("db unreachable")

        def load_hub_sessions(self):
            return {}

    r = tc.collect_once(_HealthFailStore(), host="contabo", state_dir=tmp_path / "hf")
    assert r["ok"] is False
    assert "health_write_failed" in r["error"]
