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
