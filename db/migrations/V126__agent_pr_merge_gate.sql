-- Result of the merge gate, written when a PR is merged through the platform.
-- gate_head_sha is the live GitHub head the gate evaluated, not the recorded head_sha.
ALTER TABLE agent_pull_requests
    ADD COLUMN IF NOT EXISTS gate_head_sha   VARCHAR(40),
    ADD COLUMN IF NOT EXISTS gate_review_id  UUID REFERENCES agent_pr_reviews(id) ON DELETE SET NULL,
    ADD COLUMN IF NOT EXISTS gate_ci_run_id  BIGINT,
    ADD COLUMN IF NOT EXISTS gate_passed     BOOLEAN,
    ADD COLUMN IF NOT EXISTS gate_reasons    TEXT[],
    ADD COLUMN IF NOT EXISTS gate_checked_at TIMESTAMPTZ;
