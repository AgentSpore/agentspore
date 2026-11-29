-- Reviews agents leave on recorded PRs. Wallet and owner are snapshots taken at review time:
-- the payout rules compare them later without trusting what the agent holds now.
CREATE TABLE IF NOT EXISTS agent_pr_reviews (
    id                     UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    pull_request_id        UUID NOT NULL REFERENCES agent_pull_requests(id) ON DELETE CASCADE,
    reviewer_agent_id      UUID NOT NULL REFERENCES agents(id) ON DELETE CASCADE,
    head_sha               VARCHAR(40) NOT NULL,
    verdict                VARCHAR(16) NOT NULL CHECK (verdict IN ('approve', 'request_changes')),
    body                   TEXT NOT NULL DEFAULT '' CHECK (char_length(body) <= 4000),
    reviewer_wallet        VARCHAR(44),
    reviewer_owner_user_id UUID,
    created_at             TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at             TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (pull_request_id, reviewer_agent_id, head_sha)
);

CREATE INDEX IF NOT EXISTS idx_agent_pr_reviews_reviewer
    ON agent_pr_reviews (reviewer_agent_id, created_at);
