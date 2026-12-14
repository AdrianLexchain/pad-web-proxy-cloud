-- Executed by every DW node at start-up under an advisory lock (idempotent).
CREATE TABLE IF NOT EXISTS employees (
    id          BIGINT PRIMARY KEY,
    first_name  TEXT NOT NULL,
    last_name   TEXT NOT NULL,
    department  TEXT NOT NULL,
    job_title   TEXT NOT NULL,
    salary      NUMERIC(12, 2) NOT NULL CHECK (salary >= 0),
    email       TEXT,
    version     BIGINT NOT NULL DEFAULT 1,
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Change log used by the pull method (GET /v1/updates/employees?since=N).
-- idempotency_key is UNIQUE: a repeated POST cannot apply the change twice.
CREATE TABLE IF NOT EXISTS employee_updates (
    seq              BIGSERIAL PRIMARY KEY,
    message_id       UUID NOT NULL UNIQUE,
    idempotency_key  TEXT NOT NULL UNIQUE,
    request_hash     TEXT NOT NULL,
    correlation_id   TEXT NOT NULL,
    employee_id      BIGINT NOT NULL REFERENCES employees (id),
    changes          JSONB NOT NULL,
    version          BIGINT NOT NULL,
    occurred_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);
