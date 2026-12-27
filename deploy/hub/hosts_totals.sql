-- Add host sensor total columns to `hosts` for Phase 3 host strip and router parity.
-- Ref: PASAKON/Agents-Core PR #1245 (CTO review 2026-12-27)
-- Do not auto-apply; CTO reviews and applies on the hub first. Safe to re-run (idempotent).
-- Note: once applied, a follow-up PR adds ram_total_gb, disk_total_gb and cpu_pct to
-- lib/db.py (_HOSTS_FILL_MIGRATION + _HOST_COLUMNS) and tools/node_dispatch.py verb_probe().
-- No change is required to org_coo (hub-level pusher reads hosts) or org_join unless join
-- nodes also write totals directly.

ALTER TABLE hosts ADD COLUMN IF NOT EXISTS ram_total_gb DOUBLE PRECISION;
ALTER TABLE hosts ADD COLUMN IF NOT EXISTS disk_total_gb DOUBLE PRECISION;
ALTER TABLE hosts ADD COLUMN IF NOT EXISTS cpu_pct DOUBLE PRECISION;
