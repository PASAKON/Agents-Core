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
                        "input_tokens": 120,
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
                        "input_tokens": 200,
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
        assert sum(r["input_tokens"] for r in by_app["codex"]) == 200  # 120 + (200-120)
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
