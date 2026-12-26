-- Project Manager Worker Registry Schema (Postgres Hub)
-- CEO rulings: Q-20261226-1700-e065 + QG-20261226-1651-f189
-- Design: SomPong/docs/coo/project-manager-design-2026-12-26.md §3, §4, §5
-- Safe to re-run (idempotent).

CREATE TABLE IF NOT EXISTS pm_tasks (
    pm_id            TEXT PRIMARY KEY CHECK (pm_id ~ '^PM-[0-9]{8}-[0-9]{3,}$'),
    lane             TEXT NOT NULL CHECK (lane IN ('cto', 'cmo', 'coo', 'cfo', 'cgo')),
    owner_session    TEXT NOT NULL CHECK (btrim(owner_session) <> ''),
    title            TEXT NOT NULL CHECK (char_length(title) BETWEEN 1 AND 60),
    state            TEXT NOT NULL DEFAULT 'not_started' CHECK (
                         state IN (
                             'not_started',
                             'in_progress',
                             'waiting_ceo',
                             'blocked',
                             'done',
                             'parked',
                             'stale_escalated'
                         )
                     ),
    tags             TEXT[] NOT NULL DEFAULT '{}'::TEXT[],
    priority_rank    TEXT NOT NULL DEFAULT 'P3' CHECK (priority_rank IN ('P0', 'P1', 'P2', 'P3')),
    priority_score   INTEGER NOT NULL DEFAULT 0,
    due_at           TIMESTAMPTZ,
    order_example    TEXT NOT NULL CHECK (btrim(order_example) <> ''),
    done_example     TEXT NOT NULL DEFAULT '',
    source_ref       TEXT NOT NULL DEFAULT '',
    pct              INTEGER NOT NULL DEFAULT 0 CHECK (pct BETWEEN 0 AND 100),
    nudge_count      INTEGER NOT NULL DEFAULT 0 CHECK (nudge_count BETWEEN 0 AND 2),
    last_nudge_at    TIMESTAMPTZ,
    last_progress_at TIMESTAMPTZ,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at       TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_pm_tasks_lane_state
    ON pm_tasks (lane, state);

CREATE INDEX IF NOT EXISTS idx_pm_tasks_priority
    ON pm_tasks (priority_score DESC, due_at ASC NULLS LAST, created_at ASC);

CREATE INDEX IF NOT EXISTS idx_pm_tasks_tags_gin
    ON pm_tasks USING GIN (tags);

CREATE TABLE IF NOT EXISTS pm_events (
    event_id      BIGSERIAL PRIMARY KEY,
    pm_id         TEXT NOT NULL REFERENCES pm_tasks (pm_id) ON DELETE CASCADE,
    actor         TEXT NOT NULL,
    event_type    TEXT NOT NULL CHECK (
                      event_type IN ('add', 'update', 'done', 'nudge', 'stale_escalated')
                  ),
    payload_json  JSONB NOT NULL DEFAULT '{}'::JSONB,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_pm_events_pm_created
    ON pm_events (pm_id, created_at DESC);

CREATE TABLE IF NOT EXISTS pm_watch_state (
    id                  INTEGER PRIMARY KEY CHECK (id = 1),
    last_wake_at        TIMESTAMPTZ,
    next_wake_at        TIMESTAMPTZ,
    cadence_min         INTEGER NOT NULL DEFAULT 60 CHECK (cadence_min BETWEEN 15 AND 480),
    last_heartbeat_at   TIMESTAMPTZ,
    last_heartbeat_note TEXT NOT NULL DEFAULT '',
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

INSERT INTO pm_watch_state (id, cadence_min)
VALUES (1, 60)
ON CONFLICT (id) DO NOTHING;

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'org_coo') THEN
        GRANT SELECT, INSERT, UPDATE ON TABLE pm_tasks, pm_events, pm_watch_state TO org_coo;
        GRANT USAGE, SELECT ON SEQUENCE pm_events_event_id_seq TO org_coo;
    END IF;
END $$;
