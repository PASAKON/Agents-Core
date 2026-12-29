-- Knowledge #124 PR 3: Experiment registry table (`cgo_experiments`).
-- MIGRATION FILE ONLY — DO NOT APPLY LIVE WITHOUT A CEO CARD.
--
-- Keyed by `exp_id` (`K-YYYYMMDD-NNN`), joined logically against
-- `cgo_content_registry(exp_id, arm)` in lib/cgo_store.py (no hard FK because
-- an experiment may be registered before any content row is published and
-- multiple content rows can share an `(exp_id, arm)`).

CREATE TABLE IF NOT EXISTS cgo_experiments (
    exp_id                 TEXT PRIMARY KEY CHECK (exp_id ~ '^K-[0-9]{8}-[0-9]{3}$'),
    source_ref             TEXT NOT NULL DEFAULT '',
    lane                   TEXT NOT NULL DEFAULT '',
    channel_or_scope       TEXT NOT NULL DEFAULT '',
    owner_role             TEXT NOT NULL DEFAULT '',
    axis                   TEXT NOT NULL DEFAULT '',
    hypothesis             TEXT NOT NULL DEFAULT '',
    baseline_arm           TEXT NOT NULL DEFAULT '',
    candidate_arm          TEXT NOT NULL DEFAULT '',
    metric_primary         TEXT NOT NULL DEFAULT '',
    pass_bar_expr          TEXT,
    rollback_rule          TEXT NOT NULL DEFAULT '',
    guardrails             TEXT NOT NULL DEFAULT '',
    sample_size_target     INTEGER,
    sample_size_done       INTEGER NOT NULL DEFAULT 0,
    confounder_tag         TEXT NOT NULL DEFAULT '',
    grant_id               TEXT NOT NULL DEFAULT '',
    real_cash_usd          DOUBLE PRECISION,
    free_credit_used       DOUBLE PRECISION,
    sub_quota_note         TEXT NOT NULL DEFAULT '',
    start_date_th          TEXT,
    eval_date_th           TEXT,
    evergreen_eval_date_th TEXT,
    status                 TEXT NOT NULL DEFAULT 'draft'
                           CHECK (status IN (
                               'draft',
                               'pending',
                               'active',
                               'evergreen_watch',
                               'passed',
                               'failed',
                               'rolled_back',
                               'archived'
                           )),
    last_checked_th        TEXT,
    evidence_path          TEXT NOT NULL DEFAULT '',
    CONSTRAINT chk_cgo_exp_active_pass_bar
        CHECK (status <> 'active' OR (pass_bar_expr IS NOT NULL AND btrim(pass_bar_expr) <> ''))
);

CREATE INDEX IF NOT EXISTS idx_cgo_experiments_status_eval
    ON cgo_experiments (status, eval_date_th);

CREATE INDEX IF NOT EXISTS idx_cgo_experiments_lane_channel
    ON cgo_experiments (lane, channel_or_scope);
