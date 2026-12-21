-- Replace the V111 check atomically. Reject conflicting historical identities on upgrade.
SET LOCAL lock_timeout = '3s';

ALTER TABLE payout_delivery_intents
    DROP CONSTRAINT IF EXISTS payout_delivery_intents_program_check,
    ADD CONSTRAINT payout_delivery_intents_program_check CHECK (
        (
            program = 'TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb'
            AND producer_namespace <> 'product.usdt.v1'
            AND mint <> 'Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB'
        ) OR (
            program = 'TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA'
            AND producer_namespace = 'product.usdt.v1'
            AND mint = 'Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB'
            AND genesis_hash = '5eykt4UsFv8P8NJdTREpY1vzqKqZKvdpKuc147dw2N9d'
            AND decimals = 6
        )
    ) NOT VALID;

ALTER TABLE payout_delivery_intents VALIDATE CONSTRAINT payout_delivery_intents_program_check;
