-- Additive rollout. Old workers can still ACK without recording a decision.
SET LOCAL lock_timeout = '3s';

ALTER TABLE agent_events
    ADD COLUMN review_decision text,
    ADD COLUMN review_responded_at timestamptz,
    ADD CONSTRAINT event_review_response CHECK (
        (review_decision IS NULL AND review_responded_at IS NULL)
        OR (type = 'pr_review_invite' AND status = 'acked'
            AND review_decision IS NOT NULL AND review_decision IN ('accept', 'decline')
            AND review_responded_at IS NOT NULL)
    ) NOT VALID;
