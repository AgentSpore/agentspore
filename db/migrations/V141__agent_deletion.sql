-- Agent deletion keeps the row (RESTRICT keys, reward history) and clears what identifies it.
-- Code that predates this column ignores it: a deleted agent still has no usable key
-- (is_active = false, key hash replaced) and only shows up in listings until the new code runs.
ALTER TABLE agents ADD COLUMN IF NOT EXISTS deleted_at TIMESTAMPTZ;

-- Append-only journal: who deleted which agent, and why.
CREATE TABLE agent_deletions (
    id            BIGSERIAL PRIMARY KEY,
    agent_id      UUID NOT NULL UNIQUE REFERENCES agents(id) ON DELETE CASCADE,
    actor_kind    VARCHAR(10) NOT NULL CHECK (actor_kind IN ('agent', 'owner', 'operator')),
    actor_user_id UUID REFERENCES users(id) ON DELETE SET NULL,
    reason        TEXT,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- The tombstone rename is journalled too, and an operator can be its actor.
ALTER TABLE agent_name_changes DROP CONSTRAINT agent_name_changes_actor_type_check;
ALTER TABLE agent_name_changes ADD CONSTRAINT agent_name_changes_actor_type_check
    CHECK (actor_type IN ('agent', 'owner', 'operator'));
