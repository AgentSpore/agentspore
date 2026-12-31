-- Only for disposable Flyway databases. No login, network, keys or signer.
-- The runner loads the grant template first, inside this transaction.
GRANT INSERT ON payout_delivery_intents TO reward_legacy_writer;
SET LOCAL ROLE reward_legacy_writer;
INSERT INTO payout_delivery_intents(producer_namespace,allocation_id,genesis_hash,mint,source,
    destination,authority,fee_payer,recipient,program,decimals,raw_amount)
VALUES ('contrib.v1','after',repeat('1',32),repeat('2',32),repeat('3',32),repeat('4',32),
    repeat('5',32),repeat('6',32),repeat('7',32),'TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb',6,'1');
DO $$ BEGIN
    INSERT INTO reward_routes DEFAULT VALUES;
    RAISE EXCEPTION 'legacy writer may insert routes';
EXCEPTION WHEN insufficient_privilege THEN NULL;
END $$;
RESET ROLE;

DO $$ BEGIN
    IF (SELECT count(*) FROM reward_routes WHERE intent_id IS NOT NULL) <>
       (SELECT count(*) FROM payout_delivery_intents)
       OR NOT EXISTS (SELECT FROM reward_routes WHERE allocation_id='after')
       OR (SELECT available FROM reward_usdt_pool) IS DISTINCT FROM 0 THEN
        RAISE EXCEPTION 'invalid delivery mirror or nonzero initial balance';
    END IF;
END $$;

-- Synthetic units. An eight-unit pool must retain three after a five-unit hold.
UPDATE reward_usdt_pool SET available=8;
SET LOCAL ROLE reward_quote_writer;
INSERT INTO reward_quotes VALUES (gen_random_uuid(),'contrib.v1','test-hold',gen_random_uuid(),
    repeat('8',32),1,5,1,4102444800);
DO $$ BEGIN
    PERFORM public.lock_reward_recipient(gen_random_uuid());
    RAISE EXCEPTION 'quote role can lock recipients';
EXCEPTION WHEN insufficient_privilege THEN NULL;
END $$;
SET LOCAL ROLE reward_reservation_writer;
DO $$ BEGIN
    IF public.lock_reward_recipient(gen_random_uuid()) IS DISTINCT FROM false THEN
        RAISE EXCEPTION 'missing recipient passed';
    END IF;
    IF has_any_column_privilege(current_user, 'public.agents', 'UPDATE')
        OR has_any_column_privilege(current_user, 'public.users', 'UPDATE')
        OR has_any_column_privilege(current_user, 'public.reward_programs', 'UPDATE')
        OR has_column_privilege(current_user, 'public.users', 'email', 'SELECT') THEN
        RAISE EXCEPTION 'excessive eligibility permissions';
    END IF;
END $$;
CREATE TEMP TABLE reward_usdt_pool (available numeric);
SET LOCAL search_path = pg_temp, public;
DO $$ BEGIN
    IF public.lock_reward_pool() IS DISTINCT FROM 8 THEN
        RAISE EXCEPTION 'wrong pool lock';
    END IF;
END $$;
DO $$ BEGIN
    UPDATE public.reward_usdt_pool SET available=100;
    RAISE EXCEPTION 'reservation role can fund the pool';
EXCEPTION WHEN insufficient_privilege THEN NULL;
END $$;
INSERT INTO reward_routes(quote_id,program,allocation_id,subject_id,wallet,aspore_raw,
    usdt_raw,issued_at,expires_at,proof,first_pr_bonus,owner_user_id)
SELECT q.*,decode(repeat('00',64),'hex'),false,
       (SELECT owner_user_id FROM agents WHERE id=q.subject_id)
FROM reward_quotes q WHERE allocation_id='test-hold'
ON CONFLICT DO NOTHING RETURNING true;
DO $$ BEGIN
    INSERT INTO reward_usdt_decisions DEFAULT VALUES;
    RAISE EXCEPTION 'reservation role can authorize dispatch';
EXCEPTION WHEN insufficient_privilege THEN NULL;
END $$;

SET LOCAL ROLE reward_settlement_writer;
DO $$ BEGIN
    IF public.lock_reward_pool() IS DISTINCT FROM 3 THEN
        RAISE EXCEPTION 'wrong settlement lock';
    END IF;
END $$;
INSERT INTO reward_usdt_attempts(quote_id,epoch,request_digest,last_valid_block_height)
SELECT quote_id,1,repeat('a',64),1 FROM reward_routes WHERE allocation_id='test-hold';
INSERT INTO reward_usdt_decisions SELECT quote_id,epoch,true FROM reward_usdt_attempts;
INSERT INTO reward_usdt_dispatch(quote_id,epoch,signature,transaction_digest,payer,source_account)
SELECT quote_id,epoch,'synthetic',repeat('b',64),'payer','source' FROM reward_usdt_decisions;
INSERT INTO reward_usdt_outcomes(quote_id,epoch,kind,finalized_slot)
SELECT quote_id,epoch,'settled',1 FROM reward_usdt_dispatch;
DO $$ BEGIN
    IF (SELECT count(*) FROM reward_usdt_outcomes WHERE kind='settled') <> 1 THEN
        RAISE EXCEPTION 'missing synthetic settlement';
    END IF;
END $$;
DO $$ BEGIN
    DELETE FROM reward_usdt_outcomes;
    RAISE EXCEPTION 'settlement role can delete history';
EXCEPTION WHEN insufficient_privilege THEN NULL;
END $$;

SET LOCAL ROLE reward_ledger_reader;
DO $$ BEGIN
    IF (SELECT available FROM public.reward_usdt_pool) IS DISTINCT FROM 3 THEN
        RAISE EXCEPTION 'wrong remaining balance';
    END IF;
END $$;
DO $$ BEGIN
    PERFORM public.lock_reward_pool();
    RAISE EXCEPTION 'reader can lock funds';
EXCEPTION WHEN insufficient_privilege THEN NULL;
END $$;
DO $$ BEGIN
    PERFORM 1 FROM recipient_profiles;
    RAISE EXCEPTION 'reader can see private recipients';
EXCEPTION WHEN insufficient_privilege THEN NULL;
END $$;
ROLLBACK;
