-- V144: silent consent and expiry of task proposals. Additive only.
ALTER TABLE tasks
    ADD COLUMN IF NOT EXISTS open_after TIMESTAMPTZ;

CREATE INDEX IF NOT EXISTS idx_tasks_proposed
    ON tasks (created_at) WHERE status = 'proposed';

COMMENT ON COLUMN tasks.status IS
    'open|claimed|completed|cancelled|proposed|rejected|expired: marketplace; pending: agent notification';
