-- Report catch-up ledger, shared by the CFO and COS report suites (`public.report_runs`).
-- Orders: O-20261231-1928-35e6 / QG-20261231-1229-9d0d (CFO), Q-20261231-1246-1302 (COS copies the CFO design).
-- Applied only through scripts/hub/apply-ddl.sh on a CEO Run card. Idempotent.
-- Privacy: scheduling state only. Never a money figure, total, bank detail, client name or LINE id.
-- Rollback: DROP TABLE public.report_runs;

BEGIN;

CREATE TABLE IF NOT EXISTS public.report_runs (
    id               BIGSERIAL PRIMARY KEY,
    -- 'coo' is the stored key of the COS (Q-20261227-0252-9ad7).
    lane             TEXT NOT NULL CHECK (lane IN ('cfo', 'coo')),
    cadence          TEXT NOT NULL,
    period_key       TEXT NOT NULL,
    status           TEXT NOT NULL DEFAULT 'pending'
                     CHECK (status IN ('pending', 'running', 'waiting', 'failed', 'done')),
    is_backfill      BOOLEAN NOT NULL DEFAULT FALSE,
    drive_file_id    TEXT,
    md5              TEXT CHECK (md5 ~ '^[0-9a-f]{32}$'),
    generated_at     TIMESTAMPTZ,
    attempts         INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    last_error       TEXT CHECK (length(last_error) <= 200),
    missing_inputs   JSONB NOT NULL DEFAULT '[]'::jsonb CHECK (jsonb_typeof(missing_inputs) = 'array'),
    claimed_by       TEXT,
    claimed_at       TIMESTAMPTZ,
    lease_expires_at TIMESTAMPTZ,
    card_id          TEXT,
    -- LINE summary to the CEO: claimed BEFORE the send, so a crash can never send it twice.
    line_status      TEXT NOT NULL DEFAULT 'none'
                     CHECK (line_status IN ('none', 'claimed', 'sent', 'unknown')),
    line_at          TIMESTAMPTZ,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT uq_report_runs_period UNIQUE (lane, cadence, period_key),
    -- CASE without ELSE is NULL, and a NULL CHECK passes: the ELSE FALSE is what refuses an unknown cadence.
    CONSTRAINT chk_report_runs_period_key CHECK (CASE cadence
        WHEN 'daily'     THEN period_key ~ '^[0-9]{4}-(0[1-9]|1[0-2])-(0[1-9]|[12][0-9]|3[01])$'
        WHEN 'weekly'    THEN period_key ~ '^[0-9]{4}-W(0[1-9]|[1-4][0-9]|5[0-3])$'
        WHEN 'monthly'   THEN period_key ~ '^[0-9]{4}-(0[1-9]|1[0-2])$'
        WHEN 'quarterly' THEN period_key ~ '^[0-9]{4}-Q[1-4]$'
        WHEN 'annual'    THEN period_key ~ '^[0-9]{4}$'
        ELSE FALSE END),
    CONSTRAINT chk_report_runs_done CHECK (status <> 'done'
        OR (drive_file_id IS NOT NULL AND md5 IS NOT NULL AND generated_at IS NOT NULL)),
    CONSTRAINT chk_report_runs_running CHECK (status <> 'running'
        OR (claimed_by IS NOT NULL AND claimed_at IS NOT NULL AND lease_expires_at IS NOT NULL)),
    CONSTRAINT chk_report_runs_line CHECK (line_status = 'none' OR cadence IN ('daily', 'weekly'))
);

CREATE INDEX IF NOT EXISTS idx_report_runs_open
    ON public.report_runs (lane, status, lease_expires_at) WHERE status <> 'done';

COMMIT;
