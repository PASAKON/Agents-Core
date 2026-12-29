#!/usr/bin/env python3
"""Fail-closed read-only & CFO zero-write guard for `data_analyst` (AUDIT-283133-IMPL).

Co-authored by CGO (#a5da7403) per CFO Luca (#c88f28f3) read-only contract (2026-12-29).
Called by:
- `tools/agy_permit.py` (`refusal`) for AGY tool calls where role == "data_analyst"
- `scripts/hook-agy-guard-bridge.py` before `no_prompt` for Paseo AGY rooms
- `runners/worker_init.py` (`_write_dev_settings` PreToolUse hook `--claude-hook`)
  for Claude CLI workers with `role == "data_analyst"`
"""
from __future__ import annotations

import json
import posixpath
import re
import sys
from typing import Any, Mapping

FORBIDDEN_SQL_VERBS_RE = re.compile(
    r"\b(CREATE|ALTER|DROP|TRUNCATE|INSERT|UPDATE|DELETE|REPLACE|MERGE|GRANT|REVOKE)\b",
    re.IGNORECASE,
)
SQL_CONTEXT_RE = re.compile(
    r"\b(psql|sqlite3|duckdb|mysql|mariadb|psycopg|sqlalchemy|supabase|sqlcmd|bq|execute(?:many|script)?|cursor\.|read_sql)\b"
    r"|\.sql\b"
    r"|^\s*(?:SELECT|WITH|CREATE|ALTER|DROP|TRUNCATE|INSERT|UPDATE|DELETE|REPLACE|MERGE|GRANT|REVOKE)\b"
    r"|\b(?:INSERT\s+INTO|DELETE\s+FROM|ALTER\s+TABLE|DROP\s+(?:TABLE|INDEX|VIEW|SCHEMA)|"
    r"CREATE\s+(?:TABLE|INDEX|VIEW|SCHEMA|TRIGGER|FUNCTION)|TRUNCATE(?:\s+TABLE)?|"
    r"MERGE\s+INTO|REPLACE\s+INTO|UPDATE\s+[\w.\"'`]+\s+SET|GRANT\s+\w+\s+ON|REVOKE\s+\w+\s+ON)\b",
    re.IGNORECASE | re.MULTILINE,
)
SHELL_TOOL_NAMES: frozenset[str] = frozenset({"Bash", "run_command"})
FORBIDDEN_MIGRATION_CMD_RE = re.compile(
    r"\b(prisma\s+migrate|drizzle-kit\s+(?:push|generate|migrate)|supabase\s+(?:db\s+push|migration)|alembic\s+upgrade)\b",
    re.IGNORECASE,
)
FORBIDDEN_FINANCE_WRITE_TABLES_RE = re.compile(
    r"\b(INSERT\s+INTO|UPDATE|DELETE\s+FROM|TRUNCATE(?:\s+TABLE)?|ALTER\s+TABLE|DROP\s+TABLE)\s+"
    r"[\"`'\w.]*\b(spend_entries|spend_grants|token_usage|token_daily_rollups|webapp_cfo_[a-z0-9_]+)\b",
    re.IGNORECASE,
)
FORBIDDEN_SPEND_LEDGER_VERBS_RE = re.compile(
    r"(?:tools[./]spend_ledger(?:\.py)?)\s+(reserve|settle|release|grant-record)\b",
    re.IGNORECASE,
)
FORBIDDEN_WRITE_PATH_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?:^|[\s'\"=/])config/spend-budgets\.yaml(?=$|[\s'\";|&])"),
    re.compile(r"(?:^|[\s'\"=/])config/spend_guard\.yaml(?=$|[\s'\";|&])"),
    re.compile(r"(?:^|[\s'\"=/])state/spend_guard(?:/|(?=$|[\s'\";|&]))"),
    re.compile(r"(?:^|[\s'\"=/])docs/ops/credit-ledger\.jsonl(?=$|[\s'\";|&])"),
    re.compile(r"(?:^|[\s'\"=/])Work/cfo-[^\s'\";|&/]+"),
    re.compile(r"(?:^|[\s'\"=/])(?:supabase/)?migrations/"),
)
WRITE_TOOL_NAMES: frozenset[str] = frozenset({
    "Edit",
    "Write",
    "MultiEdit",
    "write_file",
    "edit_file",
    "write_to_file",
    "replace_file_content",
    "multi_replace_file_content",
})
_SQL_ARG_KEYS: tuple[str, ...] = ("command", "CommandLine", "sql", "query", "statement")
_PATH_ARG_KEYS: tuple[str, ...] = ("file_path", "target_path", "Path", "TargetFile", "path")


class DataAnalystReadOnlyViolation(PermissionError):
    """Raised fail-closed whenever `data_analyst` attempts DDL, code/migration writes, or CFO ledger mutations."""


def enforce_data_analyst_readonly(
    *,
    role: str,
    tool_name: str,
    target_path: str | None = None,
    command_or_sql: str | None = None,
    allowed_work_prefix: str = "Work/cgo-",
) -> None:
    """Fail-closed preflight check for `role == 'data_analyst'`."""
    if (role or "").strip().lower() != "data_analyst":
        return

    tname = (tool_name or "").strip()
    raw_path = (target_path or "").replace("\\", "/").strip()
    if command_or_sql is not None and not isinstance(command_or_sql, str):
        raise DataAnalystReadOnlyViolation(
            f"data_analyst guard failed closed: unreadable command_or_sql ({type(command_or_sql).__name__})"
        )
    text = (command_or_sql or "").strip()

    if raw_path and ".." in raw_path.split("/"):
        raise DataAnalystReadOnlyViolation(
            f"data_analyst path traversal ('..') refused fail-closed: {raw_path}"
        )
    norm_path = posixpath.normpath(raw_path) if raw_path else ""

    if norm_path:
        for pat in FORBIDDEN_WRITE_PATH_PATTERNS:
            if pat.search(norm_path):
                raise DataAnalystReadOnlyViolation(
                    f"data_analyst write refused (CFO protected finance/migration path): {norm_path}"
                )

    if tname in WRITE_TOOL_NAMES:
        if not norm_path or norm_path == ".":
            raise DataAnalystReadOnlyViolation("data_analyst write refused: empty target_path (fail-closed)")
        rel_ok = (
            norm_path.startswith(allowed_work_prefix)
            or norm_path.startswith(f"/opt/MoonieXHQ/{allowed_work_prefix}")
            or norm_path.startswith(f"/Users/gob/MoonieXHQ/{allowed_work_prefix}")
        )
        if not rel_ok:
            raise DataAnalystReadOnlyViolation(
                f"data_analyst is strictly read-only (can_edit_code=false); write refused outside {allowed_work_prefix}: {norm_path}"
            )

    if text:
        if FORBIDDEN_SPEND_LEDGER_VERBS_RE.search(text):
            raise DataAnalystReadOnlyViolation(
                "data_analyst refused: tools.spend_ledger write verb (reserve/settle/release/grant-record) is forbidden"
            )
        if FORBIDDEN_MIGRATION_CMD_RE.search(text):
            raise DataAnalystReadOnlyViolation(
                "data_analyst refused: schema/ORM migration command is forbidden (0-DDL contract)"
            )
        if FORBIDDEN_FINANCE_WRITE_TABLES_RE.search(text):
            raise DataAnalystReadOnlyViolation(
                "data_analyst refused: mutation against CFO finance/ledger table is forbidden"
            )
        is_sql_context = (tname not in SHELL_TOOL_NAMES) or bool(SQL_CONTEXT_RE.search(text))
        if is_sql_context and FORBIDDEN_SQL_VERBS_RE.search(text):
            raise DataAnalystReadOnlyViolation(
                "data_analyst refused: SQL DDL/DML statement is forbidden (read-only SELECT only)"
            )
        for pat in FORBIDDEN_WRITE_PATH_PATTERNS:
            if pat.search(text) and any(op in text for op in (">", "tee ", "rm ", "mv ", "cp ", "sed -i", "truncate")):
                raise DataAnalystReadOnlyViolation(
                    "data_analyst refused: shell redirection/mutation targeting CFO protected path"
                )


def validate_data_analyst_policy_entry(entry: Mapping[str, object]) -> None:
    """Assert `policies/agents.yaml` `roles.data_analyst` enforces `0`-spend and `0`-code-edit."""
    required_false = (
        "can_spend",
        "can_edit_code",
        "can_write_wiki",
        "can_create_task",
        "can_merge",
        "can_push",
    )
    for key in required_false:
        if entry.get(key) is not False:
            raise DataAnalystReadOnlyViolation(
                f"policies/agents.yaml data_analyst.{key} must be False, got {entry.get(key)!r}"
            )


def _extract_first(args: Mapping[str, Any], keys: tuple[str, ...]) -> str | None:
    for key in keys:
        val = args.get(key)
        if isinstance(val, str) and val.strip():
            return val
    return None


def check_tool_call(role: str, tool_name: str, tool_input: Mapping[str, Any] | None) -> str | None:
    """Return refusal message if blocked, else None."""
    if (role or "").strip().lower() != "data_analyst":
        return None
    if not isinstance(tool_input, Mapping):
        return "data_analyst guard failed closed: unreadable tool_input (must be a mapping)"
    args = tool_input
    tname = (tool_name or "").strip()
    target_path = _extract_first(args, _PATH_ARG_KEYS)
    command_or_sql = _extract_first(args, _SQL_ARG_KEYS)
    if tname in SHELL_TOOL_NAMES and command_or_sql is None:
        return f"data_analyst guard failed closed: unreadable or missing command for {tname}"
    try:
        enforce_data_analyst_readonly(
            role=role,
            tool_name=tool_name,
            target_path=target_path,
            command_or_sql=command_or_sql,
        )
    except DataAnalystReadOnlyViolation as exc:
        return str(exc)
    return None


def main(argv: list[str] | None = None) -> int:
    """Claude Code PreToolUse hook entrypoint (`--claude-hook`). Exit 0 allow, 2 block."""
    args = sys.argv[1:] if argv is None else argv
    if "--claude-hook" not in args:
        print("usage: data_analyst_guard.py --claude-hook", file=sys.stderr)
        return 2
    try:
        payload = json.load(sys.stdin)
        if not isinstance(payload, dict):
            raise ValueError("hook payload must be a JSON object")
        tool_name = str(payload.get("tool_name") or "").strip()
        tool_input = payload.get("tool_input")
        if not tool_name or not isinstance(tool_input, dict):
            raise ValueError("hook payload missing tool_name or tool_input")
    except Exception as exc:  # noqa: BLE001 -- fail closed
        print(f"data_analyst guard failed closed: unreadable hook payload ({type(exc).__name__})", file=sys.stderr)
        return 2

    reason = check_tool_call("data_analyst", tool_name, tool_input)
    if reason:
        print(reason, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
