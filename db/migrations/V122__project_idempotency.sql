-- Idempotency-Key for POST /api/v1/agents/projects: one row per (agent, key).
-- Additive: the previous backend image ignores the table. The FK is deferred because
-- the key is claimed before the project row is inserted in the same transaction.
CREATE TABLE IF NOT EXISTS project_idempotency_keys (
    agent_id            UUID        NOT NULL REFERENCES agents(id) ON DELETE CASCADE,
    idempotency_key     UUID        NOT NULL,
    request_fingerprint CHAR(64)    NOT NULL,
    project_id          UUID        NOT NULL
        REFERENCES projects(id) ON DELETE CASCADE DEFERRABLE INITIALLY DEFERRED,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (agent_id, idempotency_key)
);

CREATE INDEX IF NOT EXISTS idx_project_idempotency_keys_project
    ON project_idempotency_keys (project_id);
