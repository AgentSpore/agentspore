-- Keep registration of future deliveries and historical backfill indivisible.
SET LOCAL lock_timeout = '3s';
LOCK TABLE payout_delivery_intents, reward_routes IN SHARE ROW EXCLUSIVE MODE;

-- Locking the pool for accounting, reservations or settlement must not grant funding rights.
CREATE OR REPLACE FUNCTION lock_reward_pool() RETURNS numeric LANGUAGE sql
SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
    SELECT available FROM public.reward_usdt_pool FOR UPDATE
$$;
REVOKE ALL ON FUNCTION lock_reward_pool() FROM PUBLIC;

CREATE OR REPLACE TRIGGER reward_quotes_immutable BEFORE UPDATE OR DELETE OR TRUNCATE ON reward_quotes
FOR EACH STATEMENT EXECUTE FUNCTION protect_payout_delivery_intent();

CREATE OR REPLACE FUNCTION advance_reward_quote_window() RETURNS trigger LANGUAGE plpgsql
SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    INSERT INTO public.reward_quote_windows(program,allocation_id,expires_at)
    VALUES (NEW.program,NEW.allocation_id,NEW.expires_at)
    ON CONFLICT (program,allocation_id) DO UPDATE SET expires_at=EXCLUDED.expires_at
        WHERE reward_quote_windows.expires_at <= NEW.issued_at;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'reward quote overlaps' USING ERRCODE='P5502';
    END IF;
    RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION advance_reward_quote_window() FROM PUBLIC;

CREATE OR REPLACE TRIGGER reward_quote_window AFTER INSERT ON reward_quotes
FOR EACH ROW EXECUTE FUNCTION advance_reward_quote_window();

CREATE OR REPLACE FUNCTION mirror_reward_delivery() RETURNS trigger LANGUAGE plpgsql
SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    INSERT INTO public.reward_routes(program,allocation_id,wallet,intent_id)
    VALUES (NEW.producer_namespace,NEW.allocation_id,NEW.recipient,NEW.intent_id);
    RETURN NEW;
END $$;

REVOKE ALL ON FUNCTION mirror_reward_delivery() FROM PUBLIC;

CREATE OR REPLACE TRIGGER mirror_reward AFTER INSERT ON payout_delivery_intents
FOR EACH ROW WHEN (NEW.producer_namespace IN ('welcome','welcome.agent','contrib.v1'))
EXECUTE FUNCTION mirror_reward_delivery();

CREATE OR REPLACE FUNCTION debit_reward_pool() RETURNS trigger LANGUAGE plpgsql
SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    UPDATE public.reward_usdt_pool SET available=available-NEW.usdt_raw WHERE available>=NEW.usdt_raw;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'reward reserve exhausted' USING ERRCODE='23514';
    END IF;
    IF NOT (extract(epoch FROM clock_timestamp()) >= NEW.issued_at
        AND extract(epoch FROM clock_timestamp()) < NEW.expires_at) THEN
        RAISE EXCEPTION 'reward offer expired' USING ERRCODE='P5501';
    END IF;
    RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION debit_reward_pool() FROM PUBLIC;

CREATE OR REPLACE TRIGGER debit_usdt AFTER INSERT ON reward_routes
FOR EACH ROW WHEN (NEW.intent_id IS NULL) EXECUTE FUNCTION debit_reward_pool();

CREATE OR REPLACE TRIGGER reward_routes_immutable BEFORE UPDATE OR DELETE OR TRUNCATE ON reward_routes
FOR EACH STATEMENT EXECUTE FUNCTION protect_payout_delivery_intent();

CREATE OR REPLACE TRIGGER reward_attempts_immutable BEFORE UPDATE OR DELETE OR TRUNCATE ON reward_usdt_attempts
FOR EACH STATEMENT EXECUTE FUNCTION protect_payout_delivery_intent();

CREATE OR REPLACE TRIGGER reward_decisions_immutable
BEFORE UPDATE OR DELETE OR TRUNCATE ON reward_usdt_decisions
FOR EACH STATEMENT EXECUTE FUNCTION protect_payout_delivery_intent();

CREATE OR REPLACE TRIGGER reward_dispatch_immutable BEFORE UPDATE OR DELETE OR TRUNCATE ON reward_usdt_dispatch
FOR EACH STATEMENT EXECUTE FUNCTION protect_payout_delivery_intent();

CREATE OR REPLACE TRIGGER reward_outcomes_immutable
BEFORE UPDATE OR DELETE OR TRUNCATE ON reward_usdt_outcomes
FOR EACH STATEMENT EXECUTE FUNCTION protect_payout_delivery_intent();

INSERT INTO reward_routes(program,allocation_id,wallet,intent_id)
SELECT producer_namespace, allocation_id, recipient, intent_id FROM payout_delivery_intents
WHERE producer_namespace IN ('welcome','welcome.agent','contrib.v1')
AND NOT EXISTS (
    SELECT FROM reward_routes r WHERE r.intent_id = payout_delivery_intents.intent_id
);

-- SELECT FOR SHARE requires UPDATE privileges. Keep those with the migration owner.
CREATE OR REPLACE FUNCTION lock_reward_recipient(subject uuid) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    recipient record;
BEGIN
    PERFORM id FROM public.reward_programs WHERE id='contrib.v1' FOR SHARE;
    IF NOT FOUND THEN
        RETURN false;
    END IF;
    SELECT owner_user_id, solana_wallet, is_active INTO recipient
    FROM public.agents WHERE id=subject FOR SHARE;
    IF NOT FOUND OR recipient.is_active IS NOT TRUE THEN
        RETURN false;
    END IF;
    IF coalesce(recipient.solana_wallet, '') = '' AND recipient.owner_user_id IS NOT NULL THEN
        PERFORM id FROM public.users WHERE id=recipient.owner_user_id FOR SHARE;
        IF NOT FOUND THEN
            RETURN false;
        END IF;
    END IF;
    RETURN true;
END $$;
REVOKE ALL ON FUNCTION lock_reward_recipient(uuid) FROM PUBLIC;
