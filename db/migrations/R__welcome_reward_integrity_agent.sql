-- Named to sort after R__welcome_reward_integrity.sql: Flyway runs repeatables by description and
-- these triggers use protect_reward_record() defined there.
-- Agent welcome ledger guards; same shape and lock order as R__welcome_reward_integrity.sql
-- (agents -> program -> grant).
DROP TRIGGER IF EXISTS welcome_agent_decision_immutable ON welcome_agent_decisions;
CREATE TRIGGER welcome_agent_decision_immutable BEFORE UPDATE OR DELETE ON welcome_agent_decisions
FOR EACH ROW EXECUTE FUNCTION protect_reward_record();

CREATE OR REPLACE FUNCTION lock_welcome_agent_decision() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF current_setting('transaction_isolation') <> 'read committed' THEN
        RAISE EXCEPTION 'Reward mutations require READ COMMITTED' USING ERRCODE='23514';
    END IF;
    PERFORM 1 FROM agents WHERE id=NEW.agent_id FOR UPDATE;
    PERFORM 1 FROM reward_programs WHERE id='welcome' FOR UPDATE;
    PERFORM 1 FROM welcome_agent_grants WHERE id=NEW.grant_id FOR UPDATE;
    SELECT COALESCE(max(revision),0)+1 INTO NEW.revision
        FROM welcome_agent_decisions WHERE grant_id=NEW.grant_id;
    RETURN NEW;
END;
$$;
DROP TRIGGER IF EXISTS welcome_agent_decision_serialized ON welcome_agent_decisions;
CREATE TRIGGER welcome_agent_decision_serialized BEFORE INSERT ON welcome_agent_decisions
FOR EACH ROW EXECUTE FUNCTION lock_welcome_agent_decision();

CREATE OR REPLACE FUNCTION protect_welcome_agent_grant() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP='DELETE' THEN
        RAISE EXCEPTION 'Reward history cannot be deleted' USING ERRCODE='23514';
    END IF;
    IF TG_OP='INSERT' THEN
        IF NEW.state <> 'application' THEN
            RAISE EXCEPTION 'Reward must start as an application' USING ERRCODE='23514';
        END IF;
        RETURN NEW;
    END IF;
    IF ROW(NEW.id,NEW.program_id,NEW.agent_id,NEW.created_at)
        IS DISTINCT FROM ROW(OLD.id,OLD.program_id,OLD.agent_id,OLD.created_at)
        OR (OLD.state<>'application' AND NEW.wallet IS DISTINCT FROM OLD.wallet)
        OR (OLD.state IN ('frozen','available') AND NEW.state<>'denied' AND
            ROW(NEW.amount_raw,NEW.beneficiary_key,NEW.tariff_version,NEW.decision_id)
            IS DISTINCT FROM
            ROW(OLD.amount_raw,OLD.beneficiary_key,OLD.tariff_version,OLD.decision_id))
        OR NOT (NEW.state=OLD.state OR
                (OLD.state='application' AND NEW.state IN ('frozen','denied')) OR
                (OLD.state='frozen' AND NEW.state IN ('available','denied'))) THEN
        RAISE EXCEPTION 'Invalid reward transition' USING ERRCODE='23514';
    END IF;
    RETURN NEW;
END;
$$;
DROP TRIGGER IF EXISTS welcome_agent_grant_integrity ON welcome_agent_grants;
CREATE TRIGGER welcome_agent_grant_integrity BEFORE INSERT OR UPDATE OR DELETE ON welcome_agent_grants
FOR EACH ROW EXECUTE FUNCTION protect_welcome_agent_grant();

CREATE OR REPLACE FUNCTION validate_welcome_agent_transition() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    a agents%ROWTYPE;
    p reward_programs%ROWTYPE;
    d welcome_agent_decisions%ROWTYPE;
BEGIN
    IF current_setting('transaction_isolation') <> 'read committed' THEN
        RAISE EXCEPTION 'Reward mutations require READ COMMITTED' USING ERRCODE='23514';
    END IF;
    SELECT * INTO STRICT a FROM agents WHERE id=NEW.agent_id FOR UPDATE;
    SELECT * INTO STRICT p FROM reward_programs WHERE id=NEW.program_id FOR UPDATE;
    IF NEW.state='denied' THEN RETURN NEW; END IF;
    IF NOT p.enabled THEN
        RAISE EXCEPTION 'Reward program is disabled' USING ERRCODE='23514';
    END IF;
    IF a.owner_user_id IS NOT NULL OR a.rewards_excluded THEN
        RAISE EXCEPTION 'Agent is not eligible for a welcome reward' USING ERRCODE='23514';
    END IF;
    IF TG_OP='INSERT' OR OLD.state='application' THEN
        IF p.admission_start IS NULL OR a.created_at<p.admission_start
            OR (p.admission_end IS NOT NULL AND a.created_at>=p.admission_end) THEN
            RAISE EXCEPTION 'Reward source outside admission window' USING ERRCODE='23514';
        END IF;
    END IF;
    IF NEW.state NOT IN ('frozen','available') THEN RETURN NEW; END IF;
    SELECT * INTO d FROM welcome_agent_decisions WHERE grant_id=NEW.id ORDER BY revision DESC LIMIT 1;
    IF d.id IS NULL OR d.outcome<>'allow' OR d.beneficiary_key IS NULL
        OR d.issued_at>clock_timestamp() OR d.expires_at<=clock_timestamp()
        OR d.beneficiary_key<>NEW.beneficiary_key OR d.policy_version<>NEW.tariff_version
        OR NEW.beneficiary_key<>'solana:'||NEW.wallet THEN
        RAISE EXCEPTION 'Current reward admission required' USING ERRCODE='23514';
    END IF;
    IF a.solana_wallet IS DISTINCT FROM NEW.wallet THEN
        RAISE EXCEPTION 'Agent wallet changed since admission' USING ERRCODE='23514';
    END IF;
    IF OLD.state='application' THEN
        IF NEW.amount_raw<>p.amount_raw OR NEW.tariff_version<>p.tariff_version OR NEW.decision_id<>d.id THEN
            RAISE EXCEPTION 'Reward terms mismatch' USING ERRCODE='23514';
        END IF;
        IF welcome_free_raw(p.id)<NEW.amount_raw THEN
            RAISE EXCEPTION 'Reward funding unavailable' USING ERRCODE='23514';
        END IF;
    END IF;
    IF NEW.state='available' AND (a.solana_wallet_bound_at IS NULL
        OR a.solana_wallet_bound_at + interval '72 hours' > clock_timestamp()) THEN
        RAISE EXCEPTION 'Agent wallet payout pause not over' USING ERRCODE='23514';
    END IF;
    RETURN NEW;
END;
$$;
DROP TRIGGER IF EXISTS welcome_agent_grant_policy ON welcome_agent_grants;
CREATE TRIGGER welcome_agent_grant_policy BEFORE INSERT OR UPDATE ON welcome_agent_grants
FOR EACH ROW EXECUTE FUNCTION validate_welcome_agent_transition();
