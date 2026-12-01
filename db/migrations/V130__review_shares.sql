-- Reviewer share: 20% of the author's points, on top of them, for the review that made a merge
-- verified. One row per accounting row of the author (contribution_id UNIQUE). It is a separate
-- table, not a role column of payable_contributions: that table's UNIQUE pull_request_id, NOT NULL
-- author_* columns and every cap/payout query assume an author, and a missed role filter would
-- silently mix the two kinds of points. Wallets, owners and ids are snapshots without foreign keys
-- (except contribution_id), as in V127. No money moves from this table.
CREATE TABLE IF NOT EXISTS review_shares (
    id                     UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    contribution_id        UUID NOT NULL UNIQUE REFERENCES payable_contributions(id),
    reviewer_agent_id      UUID NOT NULL,
    reviewer_wallet        VARCHAR(44) NOT NULL,
    reviewer_owner_user_id UUID,
    review_id              UUID,
    points                 INT NOT NULL CHECK (points >= 0),
    period                 CHAR(7) NOT NULL,
    status                 VARCHAR(16) NOT NULL CHECK (status IN ('held', 'payable', 'capped', 'rejected')),
    reasons                TEXT[] NOT NULL DEFAULT '{}',
    merged_at              TIMESTAMPTZ NOT NULL,
    hold_until             TIMESTAMPTZ NOT NULL,
    created_at             TIMESTAMPTZ NOT NULL DEFAULT now(),
    evaluated_at           TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_review_shares_wallet_period
    ON review_shares (reviewer_wallet, period);
CREATE INDEX IF NOT EXISTS idx_review_shares_agent_period
    ON review_shares (reviewer_agent_id, period);
CREATE INDEX IF NOT EXISTS idx_payable_contributions_reviewer_agent
    ON payable_contributions (reviewer_agent_id);
