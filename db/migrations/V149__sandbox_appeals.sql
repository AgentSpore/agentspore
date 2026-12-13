-- V148 did not record transfers after settlement. Only new decisions are eligible.
ALTER TABLE sandbox_resolutions ADD COLUMN appealable boolean NOT NULL DEFAULT false;
ALTER TABLE sandbox_resolutions ALTER COLUMN appealable SET DEFAULT true;

CREATE TABLE sandbox_appeals (
    order_id uuid PRIMARY KEY REFERENCES sandbox_resolutions(order_id),
    agent_id uuid NOT NULL,
    request_id uuid NOT NULL,
    grounds text NOT NULL CHECK (length(trim(grounds)) BETWEEN 1 AND 2000),
    created_at timestamptz NOT NULL DEFAULT statement_timestamp(),
    UNIQUE (agent_id, request_id)
);

CREATE TABLE sandbox_appeal_reviewers (
    order_id uuid NOT NULL REFERENCES sandbox_appeals(order_id),
    reviewer_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    PRIMARY KEY (order_id, reviewer_id)
);

CREATE TABLE sandbox_reconsiderations (
    seq bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    order_id uuid NOT NULL UNIQUE REFERENCES sandbox_appeals(order_id),
    reviewer_id uuid NOT NULL,
    request_id uuid NOT NULL,
    amount_cents integer NOT NULL CHECK (amount_cents BETWEEN 0 AND 3000),
    reason text NOT NULL CHECK (length(trim(reason)) BETWEEN 1 AND 2000),
    evidence_sha256 text NOT NULL CHECK (evidence_sha256 ~ '^[0-9a-f]{64}$'),
    created_at timestamptz NOT NULL DEFAULT statement_timestamp(),
    UNIQUE (reviewer_id, request_id)
);
