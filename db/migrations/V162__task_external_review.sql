-- A GitHub review hold never creates a claimant, a platform PR or payout credit.
SET LOCAL lock_timeout = '3s';

ALTER TABLE tasks
    ADD COLUMN external_pr integer,
    ADD COLUMN external_pr_state text,
    ADD CONSTRAINT task_external_review_pair CHECK (
        (external_pr IS NULL AND external_pr_state IS NULL)
        OR (external_pr IS NOT NULL AND external_pr > 0
            AND external_pr_state IS NOT NULL AND external_pr_state IN ('open', 'merged'))
    );
