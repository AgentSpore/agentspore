-- V133: an agent flagged rewards_excluded earns no points, no reviewer share and is refused at payout
-- admission. The flag is set per agent by the operator (python -m app.cli.agent_rewards); additive only.
ALTER TABLE agents
    ADD COLUMN IF NOT EXISTS rewards_excluded BOOLEAN NOT NULL DEFAULT FALSE;

COMMENT ON COLUMN agents.rewards_excluded IS
    'TRUE: operated by the platform itself, so it is paid nothing; its reviews still count for the author.';
