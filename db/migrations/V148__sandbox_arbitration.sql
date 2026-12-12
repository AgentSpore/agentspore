-- Stop old sandbox writers before upgrading. Never invent missing evidence.
LOCK TABLE sandbox_journal IN SHARE ROW EXCLUSIVE MODE;
DO $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM sandbox_journal s
        WHERE s.action = 'submit' AND NOT EXISTS (
            SELECT 1 FROM sandbox_journal c
            WHERE c.order_id = s.order_id AND c.action IN ('accept', 'cancel', 'expire')
        )
    ) THEN
        RAISE EXCEPTION 'Cannot upgrade sandbox with unsettled legacy submissions'
            USING ERRCODE = '23514';
    END IF;
END;
$$;

-- Do not infer the original owners or evidence of pre-migration orders.
ALTER TABLE sandbox_journal
    ADD COLUMN buyer_owner uuid,
    ADD COLUMN seller_owner uuid,
    ADD COLUMN criteria text,
    ADD COLUMN evidence_url text,
    ADD COLUMN evidence_sha256 text;

CREATE TABLE sandbox_order_transfers (
    order_id uuid NOT NULL,
    agent_id uuid NOT NULL,
    previous_owner uuid,
    next_owner uuid,
    changed_at timestamptz NOT NULL DEFAULT statement_timestamp()
);
CREATE INDEX sandbox_transfer_order ON sandbox_order_transfers (order_id);

-- Only the operator provisions or revokes assignments. No public write endpoint.
CREATE TABLE sandbox_reviewers (
    order_id uuid NOT NULL,
    reviewer_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    PRIMARY KEY (order_id, reviewer_id)
);

CREATE TABLE sandbox_resolutions (
    seq bigint PRIMARY KEY DEFAULT nextval(pg_get_serial_sequence('sandbox_journal','seq')),
    order_id uuid NOT NULL UNIQUE,
    reviewer_id uuid NOT NULL,
    request_id uuid NOT NULL,
    amount_cents integer NOT NULL CHECK (amount_cents BETWEEN 0 AND 3000),
    evidence_sha256 text NOT NULL CHECK (evidence_sha256 ~ '^[0-9a-f]{64}$'),
    reason text NOT NULL CHECK (length(trim(reason)) BETWEEN 1 AND 2000),
    created_at timestamptz NOT NULL DEFAULT statement_timestamp(),
    UNIQUE (reviewer_id, request_id)
);
