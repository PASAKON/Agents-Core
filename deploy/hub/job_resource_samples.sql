-- Job resource peak samples for host-fit learning (Postgres Hub)
-- Ref: Q-20261227-0111-438d
-- Do not auto-apply; CTO applies on the hub. Safe to re-run (idempotent).

CREATE TABLE IF NOT EXISTS job_resource_samples (
    id              BIGSERIAL PRIMARY KEY,
    task_id         TEXT,
    job_kind        TEXT NOT NULL CHECK (btrim(job_kind) <> ''),
    host            TEXT NOT NULL CHECK (btrim(host) <> ''),
    project         TEXT NOT NULL DEFAULT '',
    peak_ram_gb     DOUBLE PRECISION CHECK (peak_ram_gb IS NULL OR peak_ram_gb >= 0),
    peak_cpu_cores  DOUBLE PRECISION CHECK (peak_cpu_cores IS NULL OR peak_cpu_cores >= 0),
    peak_disk_gb    DOUBLE PRECISION CHECK (peak_disk_gb IS NULL OR peak_disk_gb >= 0),
    duration_s      DOUBLE PRECISION CHECK (duration_s IS NULL OR duration_s >= 0),
    status          TEXT NOT NULL CHECK (btrim(status) <> ''),
    sampled_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_job_resource_samples_kind_host_time
    ON job_resource_samples (job_kind, host, status, sampled_at DESC);

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'org') THEN
        GRANT SELECT, INSERT ON TABLE job_resource_samples TO org;
        GRANT USAGE, SELECT ON SEQUENCE job_resource_samples_id_seq TO org;
    END IF;
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'org_app') THEN
        GRANT SELECT, INSERT ON TABLE job_resource_samples TO org_app;
        GRANT USAGE, SELECT ON SEQUENCE job_resource_samples_id_seq TO org_app;
    END IF;
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'org_coo') THEN
        GRANT SELECT ON TABLE job_resource_samples TO org_coo;
    END IF;
END $$;
