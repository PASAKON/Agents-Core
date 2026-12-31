"""Offline tests for tools/cawo_log_ingest.py (#184 Phase 1)."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sqlite3
import sys

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools import cawo_log_ingest as ingest  # noqa: E402

TH = timezone(timedelta(hours=7))


class _SqlConn:
    """Thin SQLite wrapper attached with schema `public` matching Postgres DDL."""

    def __init__(self) -> None:
        self.raw = sqlite3.connect(":memory:")
        self.raw.row_factory = sqlite3.Row
        self.raw.execute("ATTACH DATABASE ':memory:' AS public")
        self.raw.execute(
            """
            CREATE TABLE public.cawo_usage_daily (
                day TEXT NOT NULL,
                host TEXT NOT NULL,
                role TEXT NOT NULL,
                runner TEXT NOT NULL,
                model TEXT NOT NULL,
                sessions INTEGER,
                turns INTEGER,
                input_tokens INTEGER,
                output_tokens INTEGER,
                cache_read_tokens INTEGER,
                cache_write_tokens INTEGER,
                tool_calls INTEGER,
                tool_errors INTEGER,
                retries INTEGER,
                limit_hits INTEGER,
                ingested_at TEXT DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY (day, host, role, runner, model)
            )
            """
        )
        self.raw.execute(
            """
            CREATE TABLE public.cawo_runner_fit_daily (
                day TEXT NOT NULL,
                runner TEXT NOT NULL,
                model TEXT NOT NULL,
                job_type TEXT NOT NULL,
                size TEXT NOT NULL DEFAULT '-',
                source TEXT NOT NULL,
                n_total INTEGER NOT NULL,
                n_pass INTEGER NOT NULL,
                n_redo INTEGER NOT NULL,
                n_fail INTEGER NOT NULL,
                n_first_pass INTEGER NOT NULL,
                minutes_sum REAL,
                ingested_at TEXT DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY (day, runner, model, job_type, size, source)
            )
            """
        )
        self.raw.execute(
            """
            CREATE TABLE events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                task_id TEXT,
                actor TEXT,
                kind TEXT,
                payload TEXT,
                ts TEXT
            )
            """
        )

    def execute(self, sql: str, params=()):
        return self.raw.execute(sql, params)


def _touch_at(path: Path, ts: float) -> None:
    os.utime(path, (ts, ts))


def test_claude_dedup_split_message_forked_file_and_uuid_role(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    claude_dir = tmp_path / "claude" / "slug-proj"
    codex_dir = tmp_path / "codex"
    agy_dir = tmp_path / "agy"
    locks_dir = tmp_path / "locks"
    for d in (claude_dir, codex_dir, agy_dir, locks_dir):
        d.mkdir(parents=True)

    uid_a = "11111111-2222-3333-4444-555555555555"
    uid_b = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
    (locks_dir / "cto-12345678.uuid").write_text(uid_a + "\n", encoding="utf-8")

    day_ts = datetime(2027, 1, 1, 10, 0, tzinfo=TH).timestamp()
    old_ts = datetime(2026, 12, 31, 22, 0, tzinfo=TH).timestamp()

    # One message split across 3 JSONL lines; last line's usage MUST win (counted ONCE, not 3x!).
    # Note: 2026-12-31T18:00:00Z == 2027-01-01T01:00:00+07:00 (Bangkok day 2027-01-01!).
    file1 = claude_dir / f"{uid_a}.jsonl"
    file1.write_text(
        "\n".join([
            json.dumps({
                "timestamp": "2026-12-31T18:00:00Z",
                "sessionId": uid_a,
                "type": "assistant",
                "message": {
                    "id": "msg_split_1",
                    "role": "assistant",
                    "model": "claude-sonnet-4-5",
                    "usage": {"input_tokens": 100, "output_tokens": 10, "cache_read_input_tokens": 500, "cache_creation_input_tokens": 20},
                    "content": [
                        {"type": "text", "text": "FAKE_CUSTOMER_NAME_XYZ SECRET_CHAT_BODY_999"},
                        {"type": "tool_use", "id": "tu1", "name": "read_file", "input": {"body": "SECRET_INPUT"}},
                    ],
                },
            }),
            json.dumps({
                "timestamp": "2026-12-31T18:00:01Z",
                "sessionId": uid_a,
                "type": "assistant",
                "message": {
                    "id": "msg_split_1",
                    "role": "assistant",
                    "model": "claude-sonnet-4-5",
                    "usage": {"input_tokens": 100, "output_tokens": 25, "cache_read_input_tokens": 500, "cache_creation_input_tokens": 20},
                    "content": [{"type": "tool_use", "id": "tu1", "name": "read_file"}],
                },
            }),
            json.dumps({
                "timestamp": "2026-12-31T18:00:02Z",
                "sessionId": uid_a,
                "type": "assistant",
                "message": {
                    "id": "msg_split_1",
                    "role": "assistant",
                    "model": "claude-sonnet-4-5",
                    "usage": {"input_tokens": 100, "output_tokens": 40, "cache_read_input_tokens": 500, "cache_creation_input_tokens": 20},
                    "content": [{"type": "text", "text": "SECRET_TAIL"}],
                },
            }),
            json.dumps({
                "timestamp": "2026-12-31T18:01:00Z",
                "sessionId": uid_a,
                "type": "user",
                "message": {
                    "role": "user",
                    "content": [{"type": "tool_result", "tool_use_id": "tu1", "is_error": True, "content": "SECRET_ERR"}],
                },
            }),
            json.dumps({
                "timestamp": "2026-12-31T18:02:00Z",
                "sessionId": uid_a,
                "type": "assistant",
                "error_type": "rate_limit_error",
                "message": {
                    "id": "msg_2",
                    "role": "assistant",
                    "model": "claude-sonnet-4-5",
                    "usage": {"input_tokens": 10, "output_tokens": 5},
                    "content": [{"type": "tool_use", "id": "tu2", "name": "read_file"}],
                },
            }),
        ]) + "\n",
        encoding="utf-8",
    )
    _touch_at(file1, day_ts)

    # Forked/resumed second file copies msg_split_1 + tu1 + tool_result -> MUST NOT double-count!
    file2 = claude_dir / f"{uid_b}.jsonl"
    file2.write_text(
        "\n".join([
            json.dumps({
                "timestamp": "2026-12-31T18:00:02Z",
                "sessionId": uid_a,
                "type": "assistant",
                "message": {
                    "id": "msg_split_1",
                    "role": "assistant",
                    "model": "claude-sonnet-4-5",
                    "usage": {"input_tokens": 100, "output_tokens": 40, "cache_read_input_tokens": 500, "cache_creation_input_tokens": 20},
                    "content": [{"type": "tool_use", "id": "tu1", "name": "read_file"}],
                },
            }),
            json.dumps({
                "timestamp": "2026-12-31T18:01:00Z",
                "sessionId": uid_a,
                "type": "user",
                "message": {
                    "role": "user",
                    "content": [{"type": "tool_result", "tool_use_id": "tu1", "is_error": True, "content": "SECRET_ERR"}],
                },
            }),
        ]) + "\n",
        encoding="utf-8",
    )
    _touch_at(file2, day_ts + 5)

    # Old file whose mtime is BEFORE Bangkok 2027-01-01 00:00 -> MUST be skipped without opening!
    old_file = claude_dir / "old-ignored.jsonl"
    old_file.write_text("{NOT EVEN VALID JSON", encoding="utf-8")
    _touch_at(old_file, old_ts)

    # Codex log: event_msg/token_count + duplicate token_usage_record + OpenAI input_tokens includes cached!
    codex_uid = "99999999-8888-7777-6666-555555555555"
    (locks_dir / "cmo-87654321.uuid").write_text(codex_uid + "\n", encoding="utf-8")
    codex_log = codex_dir / f"rollout-2027-01-01T02-00-00-{codex_uid}.jsonl"
    codex_log.write_text(
        "\n".join([
            json.dumps({
                "timestamp": "2027-01-01T02:00:00+07:00",
                "type": "event_msg",
                "payload": {
                    "type": "token_count",
                    "model": "gpt-5-codex",
                    "info": {
                        "last_token_usage": {
                            "input_tokens": 150,
                            "cached_input_tokens": 100,
                            "cache_write_input_tokens": 12,
                            "output_tokens": 25,
                        }
                    },
                },
            }),
            json.dumps({
                "timestamp": "2027-01-01T02:00:00+07:00",
                "type": "token_usage_record",
                "payload": {
                    "model": "gpt-5-codex",
                    "input_tokens": 150,
                    "cached_input_tokens": 100,
                    "cache_write_input_tokens": 12,
                    "output_tokens": 25,
                },
            }),
            json.dumps({
                "timestamp": "2027-01-01T02:01:00+07:00",
                "type": "command_execution",
                "payload": {"name": "shell", "exit_code": 2, "stdout": "SECRET_STDOUT"},
            }),
        ]) + "\n",
        encoding="utf-8",
    )
    _touch_at(codex_log, day_ts)

    # AGY JSON session with NO token fields -> columns MUST stay None (NULL), never 0!
    agy_file = agy_dir / "project_head-abcd1234.json"
    agy_file.write_text(
        json.dumps({
            "timestamp": "2027-01-01T03:00:00+07:00",
            "model": "bad model with spaces",
            "note": "SECRET_AGY_NOTE",
        }),
        encoding="utf-8",
    )
    _touch_at(agy_file, day_ts)

    rc = ingest.main([
        "--day", "2027-01-01",
        "--host", "contabo",
        "--claude-dir", str(claude_dir.parent),
        "--codex-dir", str(codex_dir),
        "--agy-dir", str(agy_dir),
        "--locks-dir", str(locks_dir),
        "--skip-runner-fit",
        "--dry-run",
    ])
    assert rc == 0
    raw_out = capsys.readouterr().out
    for secret in ("FAKE_CUSTOMER_NAME_XYZ", "SECRET_CHAT_BODY_999", "SECRET_INPUT", "SECRET_TAIL", "SECRET_ERR", "SECRET_STDOUT", "SECRET_AGY_NOTE", "bad model with spaces"):
        assert secret not in raw_out

    parsed = json.loads(raw_out)
    assert parsed["timezone"] == "Asia/Bangkok"
    assert parsed["files_skipped_mtime"] == 1
    assert parsed["rejected_tokens"] == 1
    assert parsed["uuid_roles_loaded"] == 2
    by_runner = {r["runner"]: r for r in parsed["rows"]}

    cl = by_runner["claude"]
    assert cl["role"] == "cto"
    assert cl["sessions"] == 1
    assert cl["turns"] == 2
    assert cl["input_tokens"] == 110  # 100 + 10 (counted once!)
    assert cl["output_tokens"] == 45  # last line 40 + 5
    assert cl["cache_read_tokens"] == 500  # NOT 1500 or 2000!
    assert cl["cache_write_tokens"] == 20
    assert cl["tool_calls"] == 2
    assert cl["tool_errors"] == 1
    assert cl["retries"] == 1
    assert cl["limit_hits"] == 1

    cx = by_runner["codex"]
    assert cx["role"] == "cmo"
    assert cx["turns"] == 1  # token_usage_record NOT double-counted!
    assert cx["input_tokens"] == 50  # 150 - 100 cached!
    assert cx["cache_read_tokens"] == 100
    assert cx["cache_write_tokens"] == 12
    assert cx["output_tokens"] == 25
    assert cx["tool_errors"] == 1

    ag = by_runner["agy"]
    assert ag["role"] == "project_head"
    assert ag["model"] == "unknown"
    assert ag["input_tokens"] is None
    assert ag["output_tokens"] is None
    assert ag["cache_read_tokens"] is None
    assert ag["cache_write_tokens"] is None


def test_bangkok_day_boundary_excludes_prior_th_day():
    # 2026-12-31T16:59:59Z == 2026-12-31T23:59:59+07:00 (still 2026-12-31 in Bangkok!)
    # 2026-12-31T17:00:00Z == 2027-01-01T00:00:00+07:00 (now 2027-01-01 in Bangkok!)
    assert ingest._event_day({"timestamp": "2026-12-31T16:59:59Z"}, "") == "2026-12-31"
    assert ingest._event_day({"timestamp": "2026-12-31T17:00:00Z"}, "") == "2027-01-01"


def test_write_upserts_usage_and_runner_fit_idempotently(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]):
    conn = _SqlConn()
    conn.execute(
        "INSERT INTO events (task_id, actor, kind, payload, ts) VALUES (?, ?, ?, ?, ?)",
        (
            "t1",
            "runner_fit",
            "runner_fit",
            json.dumps({"runner": "agy", "model": "gemini-3.5-flash-lite", "job_type": "code", "size": "S", "result": "pass", "first_pass": True, "minutes": 4.5}),
            "2026-12-31T18:00:00Z",  # 2027-01-01 01:00 TH
        ),
    )

    @contextmanager
    def _fake_get_conn():
        yield conn

    monkeypatch.setattr(ingest.db, "get_conn", _fake_get_conn)
    empty_dir = tmp_path / "empty"
    empty_dir.mkdir()
    locks_dir = tmp_path / "locks"
    locks_dir.mkdir()

    for _ in range(2):
        rc = ingest.main([
            "--day", "2027-01-01",
            "--host", "contabo",
            "--claude-dir", str(empty_dir),
            "--codex-dir", str(empty_dir),
            "--agy-dir", str(empty_dir),
            "--locks-dir", str(locks_dir),
            "--write",
        ])
        assert rc == 0
        out = json.loads(capsys.readouterr().out)
        assert out["runner_fit_rows_written"] == 1

    rf = conn.execute("SELECT day, runner, model, job_type, size, source, n_total, n_pass, n_first_pass, minutes_sum FROM public.cawo_runner_fit_daily").fetchall()
    assert len(rf) == 1
    assert tuple(rf[0]) == ("2027-01-01", "agy", "gemini-3.5-flash-lite", "code", "S", "review", 1, 1, 1, 4.5)


def test_token_rejection_and_idempotent_upsert():
    stats = {"rejected_tokens": 0}
    assert ingest.sanitize_token("bad token", stats=stats) == "unknown"
    assert ingest.sanitize_token("x" * 65, stats=stats) == "unknown"
    assert stats["rejected_tokens"] == 2
    with pytest.raises(ValueError, match="invalid_token"):
        ingest.sanitize_token("has space", strict=True)
    with pytest.raises(ValueError, match="invalid_token"):
        ingest.sanitize_token("x" * 65, strict=True)

    rows = [
        {
            "day": "2027-01-01",
            "host": "contabo",
            "role": "cto",
            "runner": "claude",
            "model": "claude-sonnet-4-5",
            "sessions": 1,
            "turns": 2,
            "input_tokens": 100,
            "output_tokens": 50,
            "cache_read_tokens": None,
            "cache_write_tokens": None,
            "tool_calls": 1,
            "tool_errors": None,
            "retries": None,
            "limit_hits": None,
        }
    ]
    conn = _SqlConn()
    assert ingest.upsert_usage_rows(conn, rows) == 1
    first = conn.execute(
        "SELECT day, host, role, runner, model, sessions, turns, input_tokens, output_tokens, cache_read_tokens FROM public.cawo_usage_daily"
    ).fetchall()
    assert ingest.upsert_usage_rows(conn, rows) == 1
    second = conn.execute(
        "SELECT day, host, role, runner, model, sessions, turns, input_tokens, output_tokens, cache_read_tokens FROM public.cawo_usage_daily"
    ).fetchall()
    assert [tuple(r) for r in first] == [tuple(r) for r in second]
    assert len(second) == 1
    assert second[0][9] is None


def test_aggregate_runner_fit_rows_constraints():
    rows = ingest.aggregate_runner_fit_rows(
        [
            {"runner": "agy", "model": "gemini-3.5-flash-lite", "job_type": "code", "size": "S", "result": "pass", "first_pass": True, "minutes": 4.5},
            {"runner": "agy", "model": "gemini-3.5-flash-lite", "job_type": "code", "size": "S", "result": "fail", "first_pass": False, "minutes": 2.0},
            {"runner": "agy", "model": "gemini-3.5-flash-lite", "job_type": "code", "size": "S", "result": "redo", "first_pass": False},
        ],
        day="2027-01-01",
        source="review",
    )
    assert len(rows) == 1
    r = rows[0]
    assert r["n_total"] == r["n_pass"] + r["n_redo"] + r["n_fail"] == 3
    assert r["n_first_pass"] == 1 <= r["n_pass"]
    assert r["minutes_sum"] == 6.5


def test_ddl_file_matches_design_doc_byte_for_byte():
    design_text = (ROOT / "docs" / "plans" / "cawo-184-phase1-design.md").read_text(encoding="utf-8")
    marker_start = "```sql\n"
    idx = design_text.index(marker_start) + len(marker_start)
    end = design_text.index("```", idx)
    expected = design_text[idx:end]
    actual = (ROOT / "docs" / "design" / "cawo-usage-ddl.sql").read_text(encoding="utf-8")
    assert actual == expected


@pytest.mark.parametrize(
    "exc_factory",
    [
        lambda: sqlite3.OperationalError("no such table: public.cawo_usage_daily"),
        lambda: type("UndefinedTable", (Exception,), {"sqlstate": "42P01"})(
            'relation "public.cawo_usage_daily" does not exist'
        ),
        lambda: sqlite3.OperationalError("no such table: public.cawo_runner_fit_daily"),
    ],
)
def test_write_fails_cleanly_when_table_missing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    exc_factory,
):
    class _MissingTableConn:
        def execute(self, sql: str, params=()):
            raise exc_factory()

    @contextmanager
    def _fake_get_conn():
        yield _MissingTableConn()

    monkeypatch.setattr(ingest.db, "get_conn", _fake_get_conn)
    empty_dir = tmp_path / "empty"
    empty_dir.mkdir()
    locks_dir = tmp_path / "locks"
    locks_dir.mkdir()
    rc = ingest.main([
        "--day", "2027-01-01",
        "--host", "contabo",
        "--claude-dir", str(empty_dir),
        "--codex-dir", str(empty_dir),
        "--agy-dir", str(empty_dir),
        "--locks-dir", str(locks_dir),
        "--write",
    ])
    captured = capsys.readouterr()
    assert rc == 3
    assert "docs/design/cawo-usage-ddl.sql" in captured.err
    assert "does not exist yet" in captured.err
    assert "Traceback" not in captured.err
    assert captured.out == ""
