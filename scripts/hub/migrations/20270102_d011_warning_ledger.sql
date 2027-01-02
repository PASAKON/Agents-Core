-- D011 Phase 1 — Blameless C-Level Warning & Recurrence-Prevention Ledger (Postgres 16 Hub)
-- CEO Authorization: Q-20270102-1021-c623 (5/5, 2027-01-02T11:21:33Z)
-- Phase 1 ONLY: DDL definition for org_test and future CEO-approved Hub DDL RunCard.
-- Zero real warnings issued; zero destructive mutations.

BEGIN;

CREATE TABLE IF NOT EXISTS c_level_warnings (
    case_id TEXT PRIMARY KEY,
    role_key TEXT NOT NULL,
    root_cause_id TEXT NOT NULL,
    rule_ref TEXT NOT NULL,
    incident_summary TEXT NOT NULL,
    severity TEXT CHECK (severity IS NULL OR severity IN ('minor', 'standard', 'critical')),
    window_days INT CHECK (window_days IS NULL OR window_days IN (30, 60, 90)),
    state TEXT NOT NULL CHECK (
        state IN (
            'observation',
            'under_review',
            'pending_ceo',
            'active',
            'reclassified_system_capa',
            'archived',
            'withdrawn'
        )
    ),
    occurrence_count INT NOT NULL DEFAULT 0 CHECK (occurrence_count >= 0),
    red_card_eligible BOOLEAN NOT NULL DEFAULT FALSE,
    window_started_at TIMESTAMPTZ,
    capa_owner TEXT NOT NULL,
    capa_due_at TIMESTAMPTZ,
    capa_done_at TIMESTAMPTZ,
    detector_id TEXT NOT NULL,
    issued_q_id TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT chk_c_level_warnings_active_q_id CHECK (
        state != 'active' OR (issued_q_id IS NOT NULL AND issued_q_id LIKE 'Q-%')
    ),
    CONSTRAINT chk_c_level_warnings_active_window CHECK (
        state != 'active' OR (
            severity IS NOT NULL
            AND window_days IS NOT NULL
            AND window_started_at IS NOT NULL
        )
    )
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_c_level_warnings_active_dedupe
    ON c_level_warnings (role_key, root_cause_id)
    WHERE state = 'active';

CREATE INDEX IF NOT EXISTS idx_c_level_warnings_role_state
    ON c_level_warnings (role_key, state);

CREATE TABLE IF NOT EXISTS c_level_warning_events (
    event_id BIGSERIAL PRIMARY KEY,
    case_id TEXT NOT NULL REFERENCES c_level_warnings(case_id),
    role_key TEXT NOT NULL,
    root_cause_id TEXT NOT NULL,
    event_kind TEXT NOT NULL CHECK (
        event_kind IN (
            'observation_opened',
            'lane_statement_recorded',
            'cawo_screened',
            'reclassified_system_capa',
            'ceo_issued',
            'capa_completed',
            'recurrence_confirmed',
            'window_evaluated',
            'archived',
            'reopened',
            'amended',
            'withdrawn',
            'red_card_proposed'
        )
    ),
    fault_class TEXT NOT NULL CHECK (
        fault_class IN ('approval_wait', 'quota_or_dep', 'system_gap', 'behavior', 'unknown')
    ),
    severity TEXT CHECK (severity IS NULL OR severity IN ('minor', 'standard', 'critical')),
    evidence_json JSONB NOT NULL,
    actor_role TEXT NOT NULL,
    ceo_card_id TEXT,
    prev_sha256 TEXT NOT NULL,
    row_sha256 TEXT NOT NULL UNIQUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_c_level_warning_events_case_id
    ON c_level_warning_events (case_id, event_id);

CREATE OR REPLACE FUNCTION forbid_c_level_warning_events_mutation()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
    RAISE EXCEPTION 'immutable_warning_audit_row';
END;
$$;

DROP TRIGGER IF EXISTS trg_c_level_warning_events_immutable ON c_level_warning_events;

CREATE TRIGGER trg_c_level_warning_events_immutable
    BEFORE UPDATE OR DELETE ON c_level_warning_events
    FOR EACH ROW
    EXECUTE FUNCTION forbid_c_level_warning_events_mutation();

CREATE TABLE IF NOT EXISTS c_level_detector_runs (
    detector_id TEXT NOT NULL,
    run_date_bkk DATE NOT NULL,
    coverage_status TEXT NOT NULL CHECK (coverage_status IN ('measured', 'missing_log', 'error')),
    hits_count INT NOT NULL DEFAULT 0 CHECK (hits_count >= 0),
    evidence_ids_json JSONB NOT NULL DEFAULT '[]'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (detector_id, run_date_bkk)
);

COMMIT;
