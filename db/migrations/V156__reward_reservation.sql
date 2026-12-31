-- A new pool has no funding. Triggers and backfill run together in R__reward_ledger.sql.
CREATE TABLE reward_usdt_pool (
    singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
    available numeric(20,0) NOT NULL DEFAULT 0 CHECK (available BETWEEN 0 AND 18446744073709551615)
);
INSERT INTO reward_usdt_pool DEFAULT VALUES;

-- Trusted accounting publishes exact alternatives. History is append-only.
CREATE TABLE reward_quotes (
    quote_id uuid PRIMARY KEY,
    program text NOT NULL CHECK (program IN ('welcome','welcome.agent','contrib.v1')),
    allocation_id text NOT NULL CHECK (length(allocation_id) BETWEEN 1 AND 128),
    subject_id uuid NOT NULL,
    wallet text NOT NULL CHECK (length(wallet) BETWEEN 32 AND 44),
    aspore_raw numeric(20,0) NOT NULL CHECK (aspore_raw BETWEEN 1 AND 18446744073709551615),
    usdt_raw numeric(20,0) NOT NULL CHECK (usdt_raw BETWEEN 1 AND 18446744073709551615),
    issued_at bigint NOT NULL CHECK (issued_at >= 0),
    expires_at bigint NOT NULL CHECK (expires_at > issued_at),
    UNIQUE (quote_id,program,allocation_id,subject_id,wallet,aspore_raw,usdt_raw,issued_at,expires_at)
);
CREATE INDEX reward_quote_subject ON reward_quotes(subject_id,quote_id);

-- Serialize concurrent offers per allocation even when there is no previous row to lock.
CREATE TABLE reward_quote_windows (
    program text NOT NULL,
    allocation_id text NOT NULL,
    expires_at bigint NOT NULL,
    PRIMARY KEY (program,allocation_id)
);

CREATE TABLE reward_routes (
    program text NOT NULL CHECK (program IN ('welcome','welcome.agent','contrib.v1')),
    allocation_id text NOT NULL,
    wallet text NOT NULL,
    intent_id uuid UNIQUE REFERENCES payout_delivery_intents(intent_id),
    quote_id uuid UNIQUE,
    subject_id uuid,
    aspore_raw numeric(20,0) CHECK (aspore_raw BETWEEN 1 AND 18446744073709551615),
    usdt_raw numeric(20,0) CHECK (usdt_raw BETWEEN 1 AND 18446744073709551615),
    issued_at bigint,
    expires_at bigint,
    proof bytea CHECK (octet_length(proof)=64),
    -- Snapshots without a foreign key: deleting an agent must not reset its owner's limits.
    owner_user_id uuid,
    first_pr_bonus boolean NOT NULL DEFAULT false CHECK (intent_id IS NULL OR NOT first_pr_bonus),
    PRIMARY KEY (program, allocation_id),
    CONSTRAINT reward_quote_terms FOREIGN KEY
        (quote_id,program,allocation_id,subject_id,wallet,aspore_raw,usdt_raw,issued_at,expires_at)
        REFERENCES reward_quotes
        (quote_id,program,allocation_id,subject_id,wallet,aspore_raw,usdt_raw,issued_at,expires_at),
    CHECK (num_nonnulls(quote_id, subject_id, aspore_raw, usdt_raw, issued_at, expires_at, proof)
        = CASE WHEN intent_id IS NULL THEN 7 ELSE 0 END)
);
CREATE UNIQUE INDEX reward_welcome_once ON reward_routes(wallet)
    WHERE program IN ('welcome','welcome.agent');

-- A reward has numbered attempts. Every table of an attempt is append-only.
CREATE TABLE reward_usdt_attempts (
    quote_id uuid NOT NULL REFERENCES reward_routes(quote_id),
    epoch integer NOT NULL CHECK (epoch >= 1),
    request_digest text NOT NULL UNIQUE CHECK (request_digest ~ '^[0-9a-f]{64}$'),
    last_valid_block_height numeric(20,0) NOT NULL CHECK (last_valid_block_height > 0),
    expires_at timestamptz NOT NULL DEFAULT clock_timestamp() + interval '90 seconds',
    prior_epoch integer GENERATED ALWAYS AS (CASE WHEN epoch > 1 THEN epoch - 1 END) STORED,
    prior_reissuable boolean GENERATED ALWAYS AS (CASE WHEN epoch > 1 THEN true END) STORED,
    PRIMARY KEY (quote_id, epoch)
);

-- Revocation (false) and dispatch (true) compete for this single row.
CREATE TABLE reward_usdt_decisions (
    quote_id uuid NOT NULL,
    epoch integer NOT NULL,
    authorized boolean NOT NULL,
    PRIMARY KEY (quote_id, epoch),
    UNIQUE (quote_id, epoch, authorized),
    FOREIGN KEY (quote_id, epoch) REFERENCES reward_usdt_attempts(quote_id, epoch)
);

-- A committed row consumes the only dispatch right of its attempt, including after a crash.
CREATE TABLE reward_usdt_dispatch (
    quote_id uuid NOT NULL,
    epoch integer NOT NULL,
    authorized boolean NOT NULL DEFAULT true CHECK (authorized),
    signature text NOT NULL UNIQUE,
    transaction_digest text NOT NULL UNIQUE CHECK (transaction_digest ~ '^[0-9a-f]{64}$'),
    payer text NOT NULL,
    source_account text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (quote_id, epoch),
    FOREIGN KEY (quote_id, epoch, authorized)
        REFERENCES reward_usdt_decisions(quote_id, epoch, authorized)
);

-- One outcome per attempt. `settled` and `failed` are only possible after a dispatch.
CREATE TABLE reward_usdt_outcomes (
    quote_id uuid NOT NULL,
    epoch integer NOT NULL,
    kind text NOT NULL CHECK (kind IN ('settled','failed','expired')),
    finalized_slot bigint NOT NULL CHECK (finalized_slot > 0),
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    sent_epoch integer GENERATED ALWAYS AS (CASE WHEN kind <> 'expired' THEN epoch END) STORED,
    reissuable boolean GENERATED ALWAYS AS (kind <> 'settled') STORED,
    PRIMARY KEY (quote_id, epoch),
    UNIQUE (quote_id, epoch, reissuable),
    FOREIGN KEY (quote_id, epoch) REFERENCES reward_usdt_attempts(quote_id, epoch),
    FOREIGN KEY (quote_id, sent_epoch) REFERENCES reward_usdt_dispatch(quote_id, epoch)
);
CREATE UNIQUE INDEX reward_settled_once ON reward_usdt_outcomes(quote_id) WHERE kind = 'settled';

-- INVARIANT(usdt-pilot): attempt n+1 exists only after attempt n failed or expired.
ALTER TABLE reward_usdt_attempts ADD CONSTRAINT attempt_follows
    FOREIGN KEY (quote_id, prior_epoch, prior_reissuable)
    REFERENCES reward_usdt_outcomes(quote_id, epoch, reissuable);
