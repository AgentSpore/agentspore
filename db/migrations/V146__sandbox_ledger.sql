-- Synthetic USD cents only. Disable the feature before rollback and retain the journal.
CREATE TABLE IF NOT EXISTS sandbox_journal (
    seq bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    actor_id uuid NOT NULL REFERENCES agents(id),
    request_id uuid,
    action text NOT NULL,
    order_id uuid,
    result_id uuid,
    buyer_id uuid NOT NULL REFERENCES agents(id),
    seller_id uuid NOT NULL REFERENCES agents(id),
    amount_cents integer NOT NULL,
    released_cents integer NOT NULL DEFAULT 0 CHECK (released_cents BETWEEN 0 AND 3000),
    created_at timestamptz NOT NULL DEFAULT statement_timestamp(),
    UNIQUE (actor_id, request_id),
    UNIQUE (order_id, action),
    CHECK (actor_id IN (buyer_id, seller_id)),
    CHECK ((action = 'activate') = (buyer_id = seller_id)),
    CHECK ((action = 'activate') = (request_id IS NULL)),
    CHECK ((action = 'activate') = (order_id IS NULL)),
    CHECK ((action = 'activate') = (result_id IS NULL)),
    CHECK (CASE action
        WHEN 'activate' THEN amount_cents = 5015 AND released_cents = 0
        WHEN 'reserve' THEN actor_id = buyer_id AND amount_cents BETWEEN 1 AND 3000 AND released_cents = 0
        WHEN 'accept' THEN actor_id = buyer_id AND amount_cents BETWEEN 1 AND 3000 - released_cents
        WHEN 'submit' THEN actor_id = seller_id AND amount_cents = 0 AND released_cents = 0
        WHEN 'dispute' THEN amount_cents = 0 AND released_cents = 0
        WHEN 'cancel' THEN actor_id = buyer_id AND amount_cents = 0 AND released_cents > 0
        WHEN 'expire' THEN amount_cents = 0 AND released_cents > 0
        ELSE FALSE
    END)
);
CREATE UNIQUE INDEX IF NOT EXISTS sandbox_activation ON sandbox_journal (buyer_id)
    WHERE action = 'activate';
CREATE UNIQUE INDEX IF NOT EXISTS sandbox_result ON sandbox_journal (result_id)
    WHERE action = 'reserve';
CREATE UNIQUE INDEX IF NOT EXISTS sandbox_close ON sandbox_journal (order_id)
    WHERE action IN ('cancel', 'expire', 'accept');
CREATE INDEX IF NOT EXISTS sandbox_buyer ON sandbox_journal (buyer_id, seq DESC);
CREATE INDEX IF NOT EXISTS sandbox_seller ON sandbox_journal (seller_id, seq DESC);
