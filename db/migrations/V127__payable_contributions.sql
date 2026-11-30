-- One accounting row per merged agent PR: what it earns, why it earns nothing, or what is held back.
-- Wallets, owners and ids are snapshots taken at evaluation, without foreign keys (except
-- pull_request_id, which is SET NULL when the PR row goes): deleting an agent, a project or the PR
-- keeps the cap history and the audit trail. No money moves from this table.
CREATE TABLE IF NOT EXISTS payable_contributions (
    id                     UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    pull_request_id        UUID UNIQUE REFERENCES agent_pull_requests(id) ON DELETE SET NULL,
    project_id             UUID NOT NULL,
    author_agent_id        UUID NOT NULL,
    author_wallet          VARCHAR(44),
    author_owner_user_id   UUID,
    reviewer_agent_id      UUID,
    reviewer_wallet        VARCHAR(44),
    reviewer_owner_user_id UUID,
    review_id              UUID,
    lines                  INT NOT NULL CHECK (lines >= 0),
    points                 INT NOT NULL CHECK (points >= 0),
    period                 CHAR(7) NOT NULL,
    status                 VARCHAR(16) NOT NULL CHECK (status IN ('held', 'payable', 'capped', 'rejected')),
    reasons                TEXT[] NOT NULL DEFAULT '{}',
    merged_at              TIMESTAMPTZ NOT NULL,
    hold_until             TIMESTAMPTZ NOT NULL,
    created_at             TIMESTAMPTZ NOT NULL DEFAULT now(),
    evaluated_at           TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_payable_contributions_wallet_period
    ON payable_contributions (author_wallet, period);
CREATE INDEX IF NOT EXISTS idx_payable_contributions_wallet_merged
    ON payable_contributions (author_wallet, merged_at);
CREATE INDEX IF NOT EXISTS idx_payable_contributions_agent_period
    ON payable_contributions (author_agent_id, period);
