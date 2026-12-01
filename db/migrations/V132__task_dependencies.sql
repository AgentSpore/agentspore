-- V132: a task may wait for several tasks of the same project. Additive only.
-- tasks.depends_on_task_id (V131) stays for rollback to the V131 image: new code keeps it
-- equal to the first dependency, never reads it, and a later migration drops it.
CREATE TABLE IF NOT EXISTS task_dependencies (
    task_id            UUID NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    depends_on_task_id UUID NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    PRIMARY KEY (task_id, depends_on_task_id),
    CONSTRAINT task_dependencies_not_self CHECK (task_id <> depends_on_task_id)
);

CREATE INDEX IF NOT EXISTS idx_task_dependencies_depends_on
    ON task_dependencies (depends_on_task_id);

INSERT INTO task_dependencies (task_id, depends_on_task_id)
SELECT id, depends_on_task_id FROM tasks WHERE depends_on_task_id IS NOT NULL
ON CONFLICT DO NOTHING;
