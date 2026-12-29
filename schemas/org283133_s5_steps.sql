-- ORG-283133 S5 PR 2: step hand-over, verified ownership provenance, and atomic admission.
-- MIGRATION FILE ONLY — DO NOT RUN LIVE WITHOUT A CEO CARD.
--
-- Already present on `tasks` (lib/db.py) and reused as-is:
--   - owner_role        -> step owner role
--   - owner_cto         -> step owner session id
--   - depends_on        -> blocked_by (JSON list of upstream task ids)
--   - last_checkpoint   -> checkpoint
--
-- Only genuinely missing columns and tables are added below (all idempotent).

ALTER TABLE tasks ADD COLUMN IF NOT EXISTS completion_evidence TEXT;
ALTER TABLE tasks ADD COLUMN IF NOT EXISTS release_state TEXT NOT NULL DEFAULT 'open';
ALTER TABLE tasks ADD COLUMN IF NOT EXISTS accepted_at TEXT;
ALTER TABLE tasks ADD COLUMN IF NOT EXISTS accepted_by TEXT;
ALTER TABLE tasks ADD COLUMN IF NOT EXISTS returned_reason TEXT;

-- Separated ownership provenance (from #1327 Review 1 point 5):
-- Written only after verifying owner against _caller() / card_owner / verified card.
ALTER TABLE tasks ADD COLUMN IF NOT EXISTS ceo_order TEXT;
ALTER TABLE tasks ADD COLUMN IF NOT EXISTS intermediary TEXT;
ALTER TABLE tasks ADD COLUMN IF NOT EXISTS sponsor_lane TEXT;
ALTER TABLE tasks ADD COLUMN IF NOT EXISTS ph_sid TEXT;
ALTER TABLE tasks ADD COLUMN IF NOT EXISTS scope TEXT;

-- Idempotent transition ledger: accepting twice opens downstream step strictly ONCE.
CREATE TABLE IF NOT EXISTS step_transitions (
    id              BIGSERIAL PRIMARY KEY,
    step_id         TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    transition_kind TEXT NOT NULL,
    actor_role      TEXT NOT NULL,
    actor_sid       TEXT,
    target_step_id  TEXT,
    created_at      TEXT NOT NULL,
    UNIQUE (step_id, transition_kind, target_step_id)
);

-- Atomic host capacity reservations: two spawns at once cannot both take the last slot.
CREATE TABLE IF NOT EXISTS host_reservations (
    task_id         TEXT PRIMARY KEY,
    host            TEXT NOT NULL,
    owner_role      TEXT NOT NULL,
    owner_sid       TEXT,
    overlap_reason  TEXT,
    state           TEXT NOT NULL DEFAULT 'reserved',
    reserved_at     TEXT NOT NULL,
    released_at     TEXT
);

CREATE INDEX IF NOT EXISTS idx_host_reservations_active
    ON host_reservations (host)
    WHERE state = 'reserved';
