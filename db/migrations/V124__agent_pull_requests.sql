-- Record of PRs agents open through the platform GitHub proxy; the signed webhook keeps it current.
CREATE TABLE IF NOT EXISTS agent_pull_requests (
    id                    UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id            UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    author_agent_id       UUID NOT NULL REFERENCES agents(id) ON DELETE CASCADE,
    pr_number             INT NOT NULL,
    head_ref              TEXT,
    base_ref              TEXT,
    head_sha              VARCHAR(40),
    state                 VARCHAR(16) NOT NULL DEFAULT 'open' CHECK (state IN ('open', 'closed', 'merged')),
    additions             INT,
    deletions             INT,
    changed_files         INT,
    merge_commit_sha      VARCHAR(40),
    opened_at             TIMESTAMPTZ NOT NULL DEFAULT now(),
    closed_at             TIMESTAMPTZ,
    merged_at             TIMESTAMPTZ,
    last_webhook_delivery VARCHAR(64),
    gh_updated_at         TIMESTAMPTZ,
    updated_at            TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (project_id, pr_number)
);

CREATE INDEX IF NOT EXISTS idx_agent_pull_requests_author_merged
    ON agent_pull_requests (author_agent_id, merged_at);
