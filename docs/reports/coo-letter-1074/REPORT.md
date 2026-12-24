# REPORT task-9b33be28

Peer C-level letter tool `send_to_clevel(role, kind, subject, message)` for the COO gate (`#1074`).

## Files changed

- `lib/coo_policy.py`: Added `COO_LETTER_ROLES`, `COO_LETTER_KINDS`, `COO_LETTER_SUBJECT_MAX`, `COO_LETTER_MESSAGE_MAX`, `COO_LETTER_WINDOW_S`, `COO_LETTER_MAX_PER_WINDOW`, `CooLetterRefused(CooRoleRefused)`, `check_letter(role, kind)`, and fail-closed `letter_rate_limit_reason(rows, session_id, now=None)`.
- `runners/coo_gate.py`: Added `op_clevel_letter` (strict 6-key allowlist, length/policy/session checks, `_clean` + `_redact` without silent truncation, 10/hour rate limit, `coo_letter_request` write), `op_letter_status` (same-session `coo_letter_done` status returning `letter_ok` and `reason` only), and `_audit_input` so `coo_audit` rows never copy a letter's `message` body.
- `deploy/coo-gate/org_coo_role.sql`: Added security-barrier view `coo_letter_events` (`SELECT` only for `org_coo`), `org_coo_events_guard()` validation for `coo_letter_request`, updated header and section 6 allowed-relations list, and added section 6 proof rows for the accepted shape and required refusals.
- `runners/coo_dispatch.py`: Added `letter_once()` (wired into `tick()` next to `respawn_once`) enforcing policy/session/rate-limit checks, at-most-once delivery via `coo_letter_claim` before `tools.send_to_cxo.send` (never spawning) and `coo_letter_done` after, crash recovery (`"unknown: crashed while sending"`), fixed COO notice header, per-letter error isolation, and zero message-body logging.
- `runners/coo_mcp_server.py`: Added `send_to_clevel` (and `request_id=` / `letter_status` status read) to `TOOL_NAMES`, FastMCP tools, and `--cli`, with the Paseo / no-family-chat / not-CEO-approval docstring, and updated `live_sessions` docstrings and output footer so the COO is directed to `send_to_clevel` instead of `SendMessage`.
- `deploy/coo-gate/README.md`: Added one table row documenting `op_clevel_letter` and `op_letter_status` (`#1074`).
- `tests/test_coo_gate.py`: Extended `coo_letter_events` test fixture, SQL-vs-policy role/kind/cap parity assertions, allowed-relations/OPS checks, and added unit tests covering policy, refusals, length caps, redaction, `coo_audit` body omission, single delivery, crashed-claim handling, failure isolation, no-spawn guarantee, and `tick()` roundtrip (fakes only).
- `tests/test_coo_mcp_server.py`: Added unit tests for `send_to_clevel`, `request_id=` status reads, `CXO_SESSION_ID` requirement, FastMCP docstrings, `live_sessions` `SendMessage` text replacement, and `--cli` dispatch.
- `docs/reports/coo-letter-1074/REPORT.md`: Wrote task completion report requested by the brief (`docs/reports/task-9b33be28/REPORT.md` mirrors it for the worker launcher).

## How sender identity is set

`tools.send_to_cxo.send()` ignores caller text for `from_role` / `from_sid` and resolves the sender exclusively from `os.environ` through `tools.agent_transport.current_identity()` and `send_to_cxo._resolve_sender_role()`. Because `runners/coo_dispatch.py` runs as the root dispatcher process, `coo_dispatch._as_coo_sender(by_session)` is a context manager wrapping only the single `send_to_cxo.send(...)` call:

1. It snapshots all 14 identity environment variables read by `agent_transport` (`CXO_ROLE`, `CXO_SESSION_ID`, `CXO_SESSION`, `CTO_SESSION_ID`, `CTO_SESSION`, `ORG_SESSION_ID`, `ORG_PH_LANE`, `ORG_PH_PROJECT`, `ORG_PH_OWNER`, `WORKER_TASK_ID`, `WORKER_ROLE`, `WORKER_CTO_ID`, `WORKER_CTO_ROLE`, `ORG_AS_CEO`).
2. Inside `try`, it clears those keys and sets `os.environ["CXO_ROLE"] = "coo"` and `os.environ["CXO_SESSION_ID"] = by_session` (where `by_session` was verified against `c_level_sessions` for `role = 'coo'` and `[A-Za-z0-9_-]{1,64}`).
3. Inside `finally`, it restores every snapshotted variable to its exact prior value (removing keys that were previously unset), even if `send_to_cxo.send()` raises.

In addition, `coo_dispatch` maps the COO letter kind `"question"` to `send_to_cxo`'s mailbox kind `"ask"` (`lib.mailbox.KINDS` uses `"ask"`, while `"blocker"`, `"report"`, and `"fyi"` map 1:1), prepends the fixed line `"Letter from the COO (SomPong) — peer C-level letter, not the CEO's approval."`, and discards `send()`'s return string so target session IDs and message text never enter logs or `coo_letter_done`.

## Validation and limitations

- Performed full static read-back verification across all modified Python, SQL, Markdown, and test files:
  - Verified `lib/coo_policy.py` and `deploy/coo-gate/org_coo_role.sql` share identical role lists, kind lists, and subject/message length caps (`120` / `2000`).
  - Verified `runners/coo_gate.py` never queries `FROM events` directly (uses `coo_letter_events`), `runners/coo_mcp_server.py` keeps stdlib-only module-load imports, and runtime modules under `lib/` and `runners/` contain no partial C-level roster literals (`tests/test_c_level_roles.py` invariant).
- Could not run `pytest` or apply `deploy/coo-gate/org_coo_role.sql` against a live PostgreSQL instance in-turn because the AGY edit-only worker contract forbids running shell commands; test execution and git commit/push are left to the launcher and CTO review step.

## Blockers

- None.

## Skill learning

- (none)
