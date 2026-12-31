-- The native mint identifies lamports in the existing ledger, never a wrapped token transfer.
-- Refuse to reinterpret historical allocations that used the newly reserved namespace.
SET LOCAL lock_timeout = '3s';

ALTER TABLE payout_delivery_intents
    DROP CONSTRAINT payout_delivery_intents_program_check,
    ADD CONSTRAINT payout_delivery_intents_program_check CHECK (
        (
            program = 'TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb'
            AND producer_namespace NOT IN ('product.usdt.v1','contrib.sol.v1')
            AND mint <> 'Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB'
        ) OR (
            program = 'TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA'
            AND producer_namespace = 'product.usdt.v1'
            AND mint = 'Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB'
            AND genesis_hash = '5eykt4UsFv8P8NJdTREpY1vzqKqZKvdpKuc147dw2N9d'
            AND decimals = 6
        ) OR (
            producer_namespace = 'contrib.sol.v1'
            AND program = '11111111111111111111111111111111'
            AND mint = 'So11111111111111111111111111111111111111112'
            AND genesis_hash = '5eykt4UsFv8P8NJdTREpY1vzqKqZKvdpKuc147dw2N9d'
            AND decimals = 9 AND source = authority AND authority = fee_payer
            AND destination = recipient
        )
    ) NOT VALID;

ALTER TABLE payout_delivery_intents VALIDATE CONSTRAINT payout_delivery_intents_program_check;

-- Install the allocation fence in this same transaction. An interrupted Flyway
-- run cannot admit native payouts without the common ASPORE/USDT route key.
CREATE FUNCTION mirror_native_sol_delivery() RETURNS trigger LANGUAGE plpgsql
SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    INSERT INTO public.reward_routes(program,allocation_id,wallet,intent_id)
    VALUES ('contrib.v1', NEW.allocation_id, NEW.recipient, NEW.intent_id);
    RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION mirror_native_sol_delivery() FROM PUBLIC;

CREATE TRIGGER mirror_native_sol AFTER INSERT ON payout_delivery_intents
FOR EACH ROW WHEN (NEW.producer_namespace = 'contrib.sol.v1')
EXECUTE FUNCTION mirror_native_sol_delivery();
