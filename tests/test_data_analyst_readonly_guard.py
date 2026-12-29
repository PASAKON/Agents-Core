"""Tests for data_analyst read-only guard and AUDIT-283133-IMPL roles/policies PR."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from lib.data_analyst_guard import (  # noqa: E402
    DataAnalystReadOnlyViolation,
    enforce_data_analyst_readonly,
    validate_data_analyst_policy_entry,
)
from runners import worker_init  # noqa: E402
from tools import agy_permit  # noqa: E402


# --- CGO 5 core tests (moved from cgo_data_analyst_readonly_guard.py) ---


def test_negative_ddl_and_cfo_table_mutations_refused() -> None:
    bad_commands = [
        "ALTER TABLE spend_entries ADD COLUMN foo TEXT;",
        "DROP TABLE webapp_cfo_subscriptions;",
        "TRUNCATE TABLE token_usage;",
        "INSERT INTO spend_entries (id, amount_usd) VALUES ('x', 1.0);",
        "UPDATE spend_grants SET remaining_usd = 999 WHERE id = 'g1';",
        "DELETE FROM webapp_cfo_api_events WHERE cost = 0;",
        "CREATE INDEX idx_tasks_foo ON tasks(status);",
        "npx prisma migrate dev --name init",
        "python -m tools.spend_ledger reserve --pool fal --usd 0.50",
        "bash scripts/hub/org-python.sh tools/spend_ledger.py settle --id sp-123 --usd 0.10",
        "python tools/spend_ledger.py grant-record --provider fal --usd 10",
        "echo 'month_cap: 9999' > config/spend-budgets.yaml",
    ]
    for cmd in bad_commands:
        with pytest.raises(DataAnalystReadOnlyViolation, match="data_analyst"):
            enforce_data_analyst_readonly(role="data_analyst", tool_name="Bash", command_or_sql=cmd)


def test_negative_protected_file_writes_refused() -> None:
    bad_paths = [
        "config/spend-budgets.yaml",
        "/opt/MoonieXHQ/Agents/Core/config/spend-budgets.yaml",
        "config/spend_guard.yaml",
        "state/spend_guard/snapshots.jsonl",
        "docs/ops/credit-ledger.jsonl",
        "/opt/MoonieXHQ/Work/cfo-2026-12-close-template.md",
        "supabase/migrations/20261229_add_col.sql",
        "tools/cgo_daily.py",
        "policies/agents.yaml",
        "/opt/MoonieXHQ/Work/cgo-foo/../../policies/agents.yaml",
        "Work/cgo-foo/../../config/spend-budgets.yaml",
        "",
    ]
    for path in bad_paths:
        with pytest.raises(DataAnalystReadOnlyViolation, match="data_analyst"):
            enforce_data_analyst_readonly(role="data_analyst", tool_name="Write", target_path=path)


def test_positive_readonly_queries_and_cgo_work_report_allowed() -> None:
    enforce_data_analyst_readonly(
        role="data_analyst",
        tool_name="Bash",
        command_or_sql="SELECT status, COUNT(*) FROM tasks GROUP BY status;",
    )
    enforce_data_analyst_readonly(
        role="data_analyst",
        tool_name="Bash",
        command_or_sql="python -m tools.spend_ledger summary --json",
    )
    enforce_data_analyst_readonly(
        role="data_analyst",
        tool_name="Write",
        target_path="/opt/MoonieXHQ/Work/cgo-trial-report/scorecard.md",
    )


def test_positive_pandas_python_git_false_positives_allowed() -> None:
    # Benign Python/pandas/git commands containing merge/replace/update must NOT trip SQL guard.
    benign_commands = [
        "python -c 'import pandas as pd; out = df1.merge(df2, on=\"video_id\")'",
        "python -c 'clean = raw.replace(\",\", \"\")'",
        "git log --grep update -n 10 --oneline",
    ]
    for cmd in benign_commands:
        enforce_data_analyst_readonly(role="data_analyst", tool_name="Bash", command_or_sql=cmd)


def test_negative_sql_contexts_and_unreadable_inputs_fail_closed() -> None:
    sql_commands = [
        "psql -c 'DROP TABLE foo;'",
        "sqlite3 data.db 'UPDATE metrics SET views = 0;'",
        "duckdb :memory: -c 'CREATE TABLE tmp AS SELECT 1;'",
        "python -c 'conn.execute(\"DELETE FROM tasks\")'",
        "psql -f migrate.sql -c 'REPLACE INTO a VALUES (1)'",
    ]
    for cmd in sql_commands:
        with pytest.raises(DataAnalystReadOnlyViolation, match="data_analyst"):
            enforce_data_analyst_readonly(role="data_analyst", tool_name="Bash", command_or_sql=cmd)

    # Unreadable non-string command fails closed.
    with pytest.raises(DataAnalystReadOnlyViolation, match="unreadable"):
        enforce_data_analyst_readonly(role="data_analyst", tool_name="Bash", command_or_sql=["DROP"])  # type: ignore[arg-type]

    # Claude hook missing command for Bash fails closed.
    script = str(ROOT / "lib" / "data_analyst_guard.py")
    missing_cmd = subprocess.run(
        [sys.executable, script, "--claude-hook"],
        input=json.dumps({"tool_name": "Bash", "tool_input": {}}),
        text=True,
        capture_output=True,
        check=False,
    )
    assert missing_cmd.returncode == 2
    assert "failed closed" in missing_cmd.stderr


def test_rewritten_role_doc_contract() -> None:
    doc = (ROOT / "roles" / "data_analyst.md").read_text(encoding="utf-8")
    assert "can_spend: false" in doc
    assert "can_edit_code: false" in doc
    assert "CGO_Workflow_Experiment" in doc
    assert "CFO_Rules_Finance" in doc
    assert "null != 0" in doc
    assert "prisma migrate dev" not in doc
    assert "spend_entries" in doc and "spend-budgets.yaml" in doc
    assert "## SKILL LEARNING LOOP" in doc


def test_policy_entry_validation() -> None:
    good = {
        "display": "Data Analyst",
        "level": "w",
        "type": "worker",
        "model": "sonnet",
        "effort": "medium",
        "can_write_wiki": False,
        "can_create_task": False,
        "can_merge": False,
        "can_push": False,
        "can_spend": False,
        "can_edit_code": False,
        "workspace_only": True,
        "skills_profile": "worker-baseline",
    }
    validate_data_analyst_policy_entry(good)
    with pytest.raises(DataAnalystReadOnlyViolation):
        validate_data_analyst_policy_entry(dict(good, can_spend=None))


# --- Wiring & AUDIT-283133-IMPL roles/policies assertions ---


def test_real_agents_yaml_data_analyst_and_no_opus_xhigh_traps() -> None:
    data = yaml.safe_load((ROOT / "policies" / "agents.yaml").read_text(encoding="utf-8"))
    roles = data["roles"]

    da = roles["data_analyst"]
    assert da["display"] == "Data Analyst"
    validate_data_analyst_policy_entry(da)

    opus_xhigh = [
        name for name, entry in roles.items()
        if entry.get("model") == "opus" and entry.get("effort") == "xhigh"
    ]
    assert opus_xhigh == [], f"Unexpected opus @ xhigh defaults left in agents.yaml: {opus_xhigh}"
    assert roles["security_engineer"]["model"] == "gemini-4-carbon-high"
    assert roles["devops_engineer"]["model"] == "gemini-helium"
    assert roles["devops_engineer"]["effort"] == "high"
    assert roles["tester"]["type"] == "worker"


def test_worker_init_knowledge_map_and_data_analyst_hook(tmp_path: Path) -> None:
    assert worker_init.KNOWLEDGE_MAP["script_writer"] == [
        "knowledge/content-knowledge",
        "knowledge/brand-knowledge",
    ]
    assert worker_init.KNOWLEDGE_MAP["data_analyst"] == ["knowledge/data-knowledge"]

    worker_init._write_dev_settings(str(tmp_path), "data_analyst")
    settings = json.loads((tmp_path / ".claude" / "settings.local.json").read_text(encoding="utf-8"))
    pre_hooks = settings["hooks"]["PreToolUse"][0]["hooks"]
    assert any("data_analyst_guard.py --claude-hook" in h["command"] for h in pre_hooks)


def test_agy_permit_calls_data_analyst_guard() -> None:
    bad_sql = agy_permit.refusal(
        "run_command",
        {"CommandLine": "DROP TABLE spend_entries;"},
        str(ROOT),
        role="data_analyst",
    )
    assert bad_sql is not None and "data_analyst" in bad_sql

    bad_write = agy_permit.refusal(
        "write_file",
        {"Path": str(ROOT / "policies" / "agents.yaml"), "Content": "x"},
        str(ROOT),
        role="data_analyst",
    )
    assert bad_write is not None and "data_analyst" in bad_write

    bad_mcp = agy_permit.refusal(
        "call_mcp_tool",
        {"ServerName": "supabase", "ToolName": "execute_sql", "Arguments": {"query": "DELETE FROM spend_grants;"}},
        str(ROOT),
        role="data_analyst",
    )
    assert bad_mcp is not None and "data_analyst" in bad_mcp

    # Non-data_analyst is unaffected by data_analyst guard (other agy_permit rules still apply).
    enforce_data_analyst_readonly(
        role="developer",
        tool_name="Write",
        target_path="policies/agents.yaml",
        command_or_sql="DROP TABLE foo;",
    )


def test_claude_hook_cli_exit_codes() -> None:
    script = str(ROOT / "lib" / "data_analyst_guard.py")
    denied = subprocess.run(
        [sys.executable, script, "--claude-hook"],
        input=json.dumps({"tool_name": "Bash", "tool_input": {"command": "INSERT INTO spend_entries VALUES (1);"}}),
        text=True,
        capture_output=True,
        check=False,
    )
    assert denied.returncode == 2
    assert "data_analyst" in denied.stderr

    allowed = subprocess.run(
        [sys.executable, script, "--claude-hook"],
        input=json.dumps({"tool_name": "Write", "tool_input": {"file_path": "/opt/MoonieXHQ/Work/cgo-test/out.md"}}),
        text=True,
        capture_output=True,
        check=False,
    )
    assert allowed.returncode == 0

    malformed = subprocess.run(
        [sys.executable, script, "--claude-hook"],
        input="{not-json",
        text=True,
        capture_output=True,
        check=False,
    )
    assert malformed.returncode == 2


def test_audit_283133_role_docs() -> None:
    browser_doc = (ROOT / "roles" / "browser_operator.md").read_text(encoding="utf-8")
    assert "IRON-RULES §51" not in browser_doc
    assert "CMO_Gate_Story_SceneEngine" not in browser_doc
    assert "syntax/dry-run check" in browser_doc

    tester_doc = (ROOT / "roles" / "tester.md").read_text(encoding="utf-8")
    assert "Author != reviewer session" in tester_doc
    assert "bound_sha_or_hash" in tester_doc
    assert "CTO merge gate unchanged" in tester_doc

    dev_doc = (ROOT / "roles" / "developer.md").read_text(encoding="utf-8")
    assert "devops_engineer" in dev_doc and "prompt_engineer" in dev_doc
    assert "4-step gate" in dev_doc

    for name in ("prompt_engineer.md", "web_designer.md"):
        text = (ROOT / "roles" / name).read_text(encoding="utf-8")
        assert "CONSOLIDATING — 4-step gate step (i)" in text
        assert "PARKED" not in text
        assert "## SKILL LEARNING LOOP" in text
