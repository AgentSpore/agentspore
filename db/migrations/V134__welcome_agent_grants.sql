-- Welcome reward for agents without an owner: separate ledger rows, same program and funding pool.
CREATE TABLE welcome_agent_grants (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    program_id text NOT NULL REFERENCES reward_programs(id) ON DELETE RESTRICT,
    agent_id uuid NOT NULL REFERENCES agents(id) ON DELETE RESTRICT,
    wallet text NOT NULL CHECK (length(wallet) BETWEEN 32 AND 44),
    state text NOT NULL DEFAULT 'application'
        CHECK (state IN ('application','frozen','available','denied')),
    beneficiary_key text CHECK (length(beneficiary_key) BETWEEN 1 AND 200),
    tariff_version text,
    amount_raw bigint CHECK (amount_raw > 0),
    decision_id bigint,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    UNIQUE(program_id, agent_id),
    UNIQUE(program_id, beneficiary_key),
    UNIQUE(id, agent_id),
    CHECK ((state IN ('application','denied') AND amount_raw IS NULL
            AND beneficiary_key IS NULL AND tariff_version IS NULL AND decision_id IS NULL)
        OR (state IN ('frozen','available') AND amount_raw IS NOT NULL
            AND beneficiary_key IS NOT NULL AND tariff_version IS NOT NULL AND decision_id IS NOT NULL))
);
CREATE UNIQUE INDEX welcome_agent_wallet_live_idx ON welcome_agent_grants(program_id, wallet)
    WHERE state <> 'denied';

CREATE TABLE welcome_agent_decisions (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    revision bigint NOT NULL CHECK (revision > 0),
    grant_id uuid NOT NULL,
    agent_id uuid NOT NULL,
    policy_version text NOT NULL CHECK (length(policy_version) BETWEEN 1 AND 80),
    outcome text NOT NULL CHECK (outcome IN ('allow','hold','deny')),
    beneficiary_key text CHECK (length(beneficiary_key) BETWEEN 1 AND 200),
    authority_ref text NOT NULL CHECK (length(authority_ref) BETWEEN 1 AND 200),
    evidence_ref text NOT NULL UNIQUE CHECK (length(evidence_ref) BETWEEN 1 AND 200),
    issued_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    expires_at timestamptz NOT NULL,
    CHECK (expires_at > issued_at),
    FOREIGN KEY(grant_id, agent_id)
        REFERENCES welcome_agent_grants(id, agent_id) ON DELETE RESTRICT,
    UNIQUE(id, grant_id),
    UNIQUE(grant_id, revision)
);
CREATE INDEX welcome_agent_decision_latest_idx ON welcome_agent_decisions(grant_id, revision DESC);
ALTER TABLE welcome_agent_grants ADD CONSTRAINT welcome_agent_decision_fk
    FOREIGN KEY(decision_id, id) REFERENCES welcome_agent_decisions(id, grant_id) ON DELETE RESTRICT;
