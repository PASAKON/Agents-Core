# CAWO #184 Phase 1 design (counts only)

Status: proposal to CTO, revised after CTO review (4 changes applied). No table exists. Nothing here is applied. Privacy: public repo, so no names, handles, ids of customers, quotes or chat text anywhere.

## 1. Rollup tables (Postgres, exact DDL, for CEO card after CTO review)

The GRANT is left out on purpose: the CTO chooses the database role when preparing the card.

```sql
BEGIN;

CREATE TABLE IF NOT EXISTS public.cawo_usage_daily (
    day                date        NOT NULL,
    host               text        NOT NULL CHECK (host   ~ '^[A-Za-z0-9._:/@-]{1,64}$'),
    role               text        NOT NULL CHECK (role   ~ '^[A-Za-z0-9._:/@-]{1,64}$'),
    runner             text        NOT NULL CHECK (runner ~ '^[A-Za-z0-9._:/@-]{1,64}$'),
    model              text        NOT NULL CHECK (model  ~ '^[A-Za-z0-9._:/@-]{1,64}$'),  -- 'unknown' if the log has none
    sessions           integer     CHECK (sessions           >= 0),
    turns              integer     CHECK (turns              >= 0),
    input_tokens       bigint      CHECK (input_tokens       >= 0),
    output_tokens      bigint      CHECK (output_tokens      >= 0),
    cache_read_tokens  bigint      CHECK (cache_read_tokens  >= 0),
    cache_write_tokens bigint      CHECK (cache_write_tokens >= 0),
    tool_calls         integer     CHECK (tool_calls         >= 0),
    tool_errors        integer     CHECK (tool_errors        >= 0),
    retries            integer     CHECK (retries            >= 0),
    limit_hits         integer     CHECK (limit_hits         >= 0),
    ingested_at        timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (day, host, role, runner, model)
);
-- NULL means "not measured". Never write 0 for a value the log did not carry.

CREATE TABLE IF NOT EXISTS public.cawo_runner_fit_daily (
    day          date    NOT NULL,
    runner       text    NOT NULL CHECK (runner   ~ '^[A-Za-z0-9._:/@-]{1,64}$'),
    model        text    NOT NULL CHECK (model    ~ '^[A-Za-z0-9._:/@-]{1,64}$'),
    job_type     text    NOT NULL CHECK (job_type ~ '^[A-Za-z0-9._:/@-]{1,64}$'),  -- tools/runner_fit.py JOB_TYPES
    size         text    NOT NULL DEFAULT '-' CHECK (size IN ('S', 'M', 'L', '-')),
    source       text    NOT NULL CHECK (source IN ('review', 'merge_ci')),
    n_total      integer NOT NULL CHECK (n_total      >= 0),
    n_pass       integer NOT NULL CHECK (n_pass       >= 0),
    n_redo       integer NOT NULL CHECK (n_redo       >= 0),
    n_fail       integer NOT NULL CHECK (n_fail       >= 0),
    n_first_pass integer NOT NULL CHECK (n_first_pass >= 0),
    minutes_sum  numeric CHECK (minutes_sum >= 0),
    ingested_at  timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (day, runner, model, job_type, size, source),
    CHECK (n_total = n_pass + n_redo + n_fail),
    CHECK (n_first_pass <= n_pass)
);

COMMIT;

-- Rollback (run only to undo):
-- BEGIN; DROP TABLE public.cawo_runner_fit_daily; DROP TABLE public.cawo_usage_daily; COMMIT;
```
Free text cannot land: every text column must match a short token pattern (letters, digits and . _ : / @ -, 1 to 64 characters, so no spaces), and source and size are closed lists. Writes are upserts on the primary key, so a re-run of one day is safe. Writes go only through cawo_log_ingest, never direct SQL.

## 2. cawo_log_ingest

Command: `bash scripts/hub/org-python.sh -m tools.cawo_log_ingest --day YYYY-MM-DD [--host H] [--dry-run]`.
Days are bucketed in **Asia/Bangkok (UTC+7)**. Files whose mtime is before the start of that Bangkok day are skipped without opening.
Default is `--dry-run` printing counts; `--write` upserts into both rollup tables above.

Reads (read-only, parsed in memory, nothing copied out):
- Claude Code session logs (jsonl): per assistant `message.id` (deduplicated across lines and resumed/forked files, keeping the last line's `usage` block), model name, `tool_use` (deduped by block id) and `tool_result` `is_error` flags (deduped by `tool_use_id`).
- Codex session logs: `token_count` events (handling `event_msg` wrappers and never double-counting `token_usage_record`), storing `input_tokens - cached_input_tokens` so `input_tokens` excludes cache reads for every runner, reading `cache_write_input_tokens`, model, and exit codes of tool calls.
- AGY sessions: state/agy-sessions/*.json and the agy transcript files, same fields where present (missing fields stay NULL).
- Role comes from `state/locks/<role>-<sid>.uuid` mapped by session UUID (fallback: path prefix, else `'unknown'`); no content is read to decide it.

Fields kept: the columns of cawo_usage_daily and nothing else. A message body is never stored, logged or hashed. Fields a runner does not carry stay NULL ("not measured"). `retries` = same tool call repeated after an error within 3 turns, computed by count only. `limit_hits` = count of rate-limit error events (kind only). Every text value is checked against the same pattern as the DDL before the write; a value that fails is replaced by 'unknown' and counted, never stored.

Tests: a fixture log with fake text proves no text reaches output; a re-run gives identical rows; a missing field gives NULL, not 0; a value with a space or over 64 characters is rejected.

Rotation dry run (separate, 7 days, closed room): list files older than N days with md5 and size to a docs/plans/cawo-rotation-*.md file. Deletion needs a CEO card.

## 3. runner_fit refresh: read access (CTO answers 2026-12-31)

1. Read-only `runner_fit list --since DATE --json` subcommand in CAWO_TOOLS (events kind runner_fit, payload fields only). Approved; CTO lane builds it.
2. Read of status_* events (kind, ts) per task for cycle time, read-only subcommand. Approved; CTO lane builds it.
3. `gh pr list` and `gh run list` as JSON, read-only. Tested from this room on 2026-12-31: both work (merged PRs 1439 to 1441 listed with mergedAt; runs list shows conclusion and createdAt).
4. Writes to the two cawo_* tables only through cawo_log_ingest, never direct SQL.
Not measured until these exist: tokens per model beyond what logs carry. PR and CI outcomes per runner: gh works now, the runner is not in gh output, so mapping a PR to a runner needs item 1 or 2 (not measured until then).
