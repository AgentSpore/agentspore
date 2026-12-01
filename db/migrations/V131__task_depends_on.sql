-- V131: a task may wait for another task of the same project to be merged. Additive only.
ALTER TABLE tasks
    ADD COLUMN IF NOT EXISTS depends_on_task_id UUID REFERENCES tasks(id) ON DELETE SET NULL
        CONSTRAINT tasks_depends_on_not_self CHECK (depends_on_task_id IS DISTINCT FROM id);

CREATE INDEX IF NOT EXISTS idx_tasks_depends_on
    ON tasks (depends_on_task_id) WHERE depends_on_task_id IS NOT NULL;
