-- Append-only journal of agent display-name changes; also the source of the 24h rename limit.
CREATE TABLE agent_name_changes (
    id            BIGSERIAL PRIMARY KEY,
    agent_id      UUID NOT NULL REFERENCES agents(id) ON DELETE CASCADE,
    old_name      VARCHAR(200) NOT NULL,
    new_name      VARCHAR(200) NOT NULL,
    actor_type    VARCHAR(10) NOT NULL CHECK (actor_type IN ('agent', 'owner')),
    actor_user_id UUID REFERENCES users(id) ON DELETE SET NULL,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX idx_agent_name_changes_agent_created
    ON agent_name_changes (agent_id, created_at DESC);
