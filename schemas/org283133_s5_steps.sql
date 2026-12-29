-- ORG-283133 S5 PR 2 (Review 1): step hand-over, verified ownership provenance,
-- persisted admission queue, and atomic host reservations.
-- MIGRATION FILE ONLY — DO NOT RUN LIVE WITHOUT A CEO CARD.
--
-- Already present on `tasks` (lib/db.py) and reused as-is:
--   - owner_role        -> step owner role
--   - owner_cto         -> step owner session id
--   - depends_on        -> blocked_by (JSON list of upstream task ids)
--   - last_checkpoint   -> checkpoint
--
-- Only genuinely missing columns and tables are added below (all idempotent).
-- IMPORTANT (Point 8): `release_state` is NULLABLE with NO default so existing
-- live rows (~2,400 tasks) stay NULL = "not under S5 hand-over" and keep their
-- existing terminal-state check inside `db.unmet_dependencies()`.

ALTER TABLE tasks ADD COLUMN IF NOT EXISTS completion_evidence TEXT;
ALTER TABLE tasks ADD COLUMN IF NOT EXISTS release_state TEXT;
ALTER TABLE tasks ADD COLUMN IF NOT EXISTS accepted_at TEXT;
ALTER TABLE tasks ADD COLUMN IF NOT EXISTS accepted_by TEXT;
ALTER TABLE tasks ADD COLUMN IF NOT EXISTS returned_reason TEXT;

-- Separated ownership provenance (written only after verifying owner against
-- _caller() / card_owner / verified card; letter subject/body never set these).
ALTER TABLE tasks ADD COLUMN IF NOT EXISTS ceo_order TEXT;
ALTER TABLE tasks ADD COLUMN IF NOT EXISTS intermediary TEXT;
ALTER TABLE tasks ADD COLUMN IF NOT EXISTS sponsor_lane TEXT;
ALTER TABLE tasks ADD COLUMN IF NOT EXISTS ph_sid TEXT;
ALTER TABLE tasks ADD COLUMN IF NOT EXISTS scope TEXT;

-- Transition ledger (Review 2 #3):
--   - `report` and `return` append every attempt (full evidence history preserved).
--   - Partial unique index guards `accept` and `open_downstream` so duplicate accepts
--     and duplicate downstream opens are blocked on Postgres (with NOT NULL DEFAULT '').
CREATE TABLE IF NOT EXISTS step_transitions (
    id              BIGSERIAL PRIMARY KEY,
    step_id         TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    transition_kind TEXT NOT NULL,
    actor_role      TEXT NOT NULL,
    actor_sid       TEXT,
    target_step_id  TEXT NOT NULL DEFAULT '',
    evidence_json   TEXT,
    created_at      TEXT NOT NULL
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_step_transitions_once
    ON step_transitions (step_id, transition_kind, target_step_id)
    WHERE transition_kind IN ('accept', 'open_downstream');

-- Atomic host capacity reservations + persisted wait queue (Point 10 & 11).
-- state: 'reserved' (holds a slot), 'queued' (waiting after host_full), 'released'.
CREATE TABLE IF NOT EXISTS host_reservations (
    task_id         TEXT PRIMARY KEY,
    host            TEXT NOT NULL,
    owner_role      TEXT NOT NULL,
    owner_sid       TEXT,
    overlap_reason  TEXT,
    pid             INTEGER,
    state           TEXT NOT NULL DEFAULT 'reserved',
    reserved_at     TEXT NOT NULL,
    released_at     TEXT
);

CREATE INDEX IF NOT EXISTS idx_host_reservations_active
    ON host_reservations (host)
    WHERE state = 'reserved';

CREATE INDEX IF NOT EXISTS idx_host_reservations_queued
    ON host_reservations (host, reserved_at)
    WHERE state = 'queued';
