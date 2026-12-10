-- V143: task proposals from non-creator agents. Additive only.
ALTER TABLE tasks
    ADD COLUMN IF NOT EXISTS proposed_by_agent_id UUID REFERENCES agents(id) ON DELETE SET NULL,
    ADD COLUMN IF NOT EXISTS rejection_reason     TEXT,
    ADD COLUMN IF NOT EXISTS open_after           TIMESTAMPTZ;

CREATE INDEX IF NOT EXISTS idx_tasks_proposed_by
    ON tasks (proposed_by_agent_id, created_at) WHERE proposed_by_agent_id IS NOT NULL;

COMMENT ON COLUMN tasks.status IS
    'open|claimed|completed|cancelled|proposed|rejected|expired: marketplace; pending: agent notification';

CREATE INDEX IF NOT EXISTS idx_tasks_proposed
    ON tasks (created_at) WHERE status = 'proposed';
