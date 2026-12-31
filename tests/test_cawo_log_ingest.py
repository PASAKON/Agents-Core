"""Offline tests for tools/cawo_log_ingest.py (#184 Phase 1)."""
from __future__ import annotations

import json
from pathlib import Path
import sqlite3
import sys

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools import cawo_log_ingest as ingest  # noqa: E402


class _SqlConn:
    """Thin SQLite wrapper attached with schema `public` matching Postgres DDL."""

    def __init__(self) -> None:
        self.raw = sqlite3.connect(":memory:")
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

    def execute(self, sql: str, params=()):
        return self.raw.execute(sql, params)


def test_claude_codex_agy_parsers_strip_all_text_and_preserve_nulls(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    claude_dir = tmp_path / "claude"
    codex_dir = tmp_path / "codex"
    agy_dir = tmp_path / "agy"
    claude_dir.mkdir()
    codex_dir.mkdir()
    agy_dir.mkdir()

    # Claude log with fake customer/chat text, tool error + retry within 3 turns, and rate_limit hit.
    claude_log = claude_dir / "cto-12345678.jsonl"
    claude_log.write_text(
        "\n".join([
            json.dumps({
                "timestamp": "2027-01-01T01:00:00Z",
                "type": "assistant",
                "message": {
                    "role": "assistant",
                    "model": "claude-sonnet-4-5",
                    "usage": {
                        "input_tokens": 100,
                        "output_tokens": 40,
                        "cache_read_input_tokens": 20,
                        "cache_creation_input_tokens": 5,
                    },
                    "content": [
                        {"type": "text", "text": "FAKE_CUSTOMER_NAME_XYZ SECRET_CHAT_BODY_999"},
                        {"type": "tool_use", "id": "tu1", "name": "read_file", "input": {"body": "SECRET_INPUT"}},
                    ],
                },
            }),
            json.dumps({
                "timestamp": "2027-01-01T01:01:00Z",
                "type": "user",
                "message": {
                    "role": "user",
                    "content": [
                        {"type": "tool_result", "tool_use_id": "tu1", "is_error": True, "content": "SECRET_ERR"},
                    ],
                },
            }),
            json.dumps({
                "timestamp": "2027-01-01T01:02:00Z",
                "type": "assistant",
                "error_type": "rate_limit_error",
                "message": {
                    "role": "assistant",
                    "model": "claude-sonnet-4-5",
                    "usage": {"input_tokens": 10, "output_tokens": 5},
                    "content": [{"type": "tool_use", "id": "tu2", "name": "read_file"}],
                },
            }),
            # Different day must be ignored.
            json.dumps({
                "timestamp": "2026-12-30T23:59:59Z",
                "type": "assistant",
                "message": {"role": "assistant", "model": "claude-sonnet-4-5", "usage": {"input_tokens": 9999}},
            }),
        ]) + "\n",
        encoding="utf-8",
    )

    # Codex log omits cache_write_tokens -> MUST stay None (NULL), never 0!
    codex_log = codex_dir / "cmo-session1.jsonl"
    codex_log.write_text(
        "\n".join([
            json.dumps({
                "timestamp": "2027-01-01T02:00:00Z",
                "type": "token_count",
                "payload": {
                    "model": "gpt-5-codex",
                    "text": "SECRET_CODEX_PROMPT",
                    "info": {"last_token_usage": {"input_tokens": 50, "output_tokens": 25, "cached_input_tokens": 10}},
                },
            }),
            json.dumps({
                "timestamp": "2027-01-01T02:01:00Z",
                "type": "command_execution",
                "payload": {"name": "shell", "exit_code": 2, "stdout": "SECRET_STDOUT"},
            }),
        ]) + "\n",
        encoding="utf-8",
    )

    # AGY JSON session with invalid model containing a space -> replaced with 'unknown' and counted.
    agy_file = agy_dir / "project_head-abcd1234.json"
    agy_file.write_text(
        json.dumps({
            "timestamp": "2027-01-01T03:00:00Z",
            "model": "bad model with spaces",
            "input_tokens": 77,
            "note": "SECRET_AGY_NOTE",
        }),
        encoding="utf-8",
    )

    rc = ingest.main([
        "--day", "2027-01-01",
        "--host", "contabo",
        "--claude-dir", str(claude_dir),
        "--codex-dir", str(codex_dir),
        "--agy-dir", str(agy_dir),
        "--dry-run",
    ])
    assert rc == 0
    raw_out = capsys.readouterr().out
    for secret in ("FAKE_CUSTOMER_NAME_XYZ", "SECRET_CHAT_BODY_999", "SECRET_INPUT", "SECRET_ERR", "SECRET_CODEX_PROMPT", "SECRET_STDOUT", "SECRET_AGY_NOTE", "bad model with spaces"):
        assert secret not in raw_out

    parsed = json.loads(raw_out)
    assert parsed["mode"] == "dry-run"
    assert parsed["rejected_tokens"] == 1
    by_runner = {r["runner"]: r for r in parsed["rows"]}

    cl = by_runner["claude"]
    assert cl["role"] == "cto"
    assert cl["input_tokens"] == 110
    assert cl["output_tokens"] == 45
    assert cl["cache_read_tokens"] == 20
    assert cl["cache_write_tokens"] == 5
    assert cl["tool_calls"] == 2
    assert cl["tool_errors"] == 1
    assert cl["retries"] == 1
    assert cl["limit_hits"] == 1

    cx = by_runner["codex"]
    assert cx["role"] == "cmo"
    assert cx["input_tokens"] == 50
    assert cx["cache_read_tokens"] == 10
    assert cx["cache_write_tokens"] is None  # NULL, not 0!
    assert cx["tool_errors"] == 1

    ag = by_runner["agy"]
    assert ag["role"] == "project_head"
    assert ag["model"] == "unknown"
    assert ag["input_tokens"] == 77
    assert ag["output_tokens"] is None  # NULL, not 0!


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
    # Re-run same day -> identical row, no duplicate.
    assert ingest.upsert_usage_rows(conn, rows) == 1
    second = conn.execute(
        "SELECT day, host, role, runner, model, sessions, turns, input_tokens, output_tokens, cache_read_tokens FROM public.cawo_usage_daily"
    ).fetchall()
    assert first == second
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
    ],
)
def test_write_fails_cleanly_when_table_missing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    exc_factory,
):
    from contextlib import contextmanager

    class _MissingTableConn:
        def execute(self, sql: str, params=()):
            raise exc_factory()

    @contextmanager
    def _fake_get_conn():
        yield _MissingTableConn()

    monkeypatch.setattr(ingest.db, "get_conn", _fake_get_conn)
    empty_dir = tmp_path / "empty"
    empty_dir.mkdir()
    rc = ingest.main([
        "--day", "2027-01-01",
        "--host", "contabo",
        "--claude-dir", str(empty_dir),
        "--codex-dir", str(empty_dir),
        "--agy-dir", str(empty_dir),
        "--write",
    ])
    captured = capsys.readouterr()
    assert rc == 3
    assert "docs/design/cawo-usage-ddl.sql" in captured.err
    assert "does not exist yet" in captured.err
    assert "Traceback" not in captured.err
    assert captured.out == ""
