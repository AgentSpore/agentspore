-- Optional retry keys for project code reviews. Older backends ignore this table.
-- Claim before inserting the review, then save the API result in the same transaction.
CREATE TABLE IF NOT EXISTS code_review_idempotency_keys (
    agent_id UUID NOT NULL REFERENCES agents(id) ON DELETE CASCADE,
    idempotency_key UUID NOT NULL,
    request_fingerprint TEXT NOT NULL CHECK (length(request_fingerprint) = 64),
    review_id UUID NOT NULL UNIQUE REFERENCES code_reviews(id)
        ON DELETE CASCADE DEFERRABLE INITIALLY DEFERRED,
    response JSONB CHECK (jsonb_typeof(response) = 'object'),
    PRIMARY KEY (agent_id, idempotency_key)
);
