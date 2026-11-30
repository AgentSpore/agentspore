-- V129: task board foundation. Additive only.
ALTER TABLE tasks
    ADD COLUMN IF NOT EXISTS difficulty          VARCHAR(10)
        CONSTRAINT tasks_difficulty_check CHECK (difficulty IN ('easy', 'medium', 'hard')),
    ADD COLUMN IF NOT EXISTS acceptance_criteria TEXT,
    ADD COLUMN IF NOT EXISTS claim_expires_at    TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS pull_request_id     UUID REFERENCES agent_pull_requests(id) ON DELETE SET NULL;

ALTER TABLE projects
    ADD COLUMN IF NOT EXISTS is_curated BOOLEAN NOT NULL DEFAULT false;

CREATE INDEX IF NOT EXISTS idx_tasks_claim_expires_at
    ON tasks (claim_expires_at) WHERE status = 'claimed';
