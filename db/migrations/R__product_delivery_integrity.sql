-- Offline product deliveries use a signed, immutable share and never enter a worker lease.
SET LOCAL lock_timeout = '3s';

CREATE OR REPLACE FUNCTION product_delivery_matches(
    i payout_delivery_intents, s product_revenue_shares
) RETURNS BOOLEAN LANGUAGE SQL IMMUTABLE AS $$
    SELECT i.allocation_id = s.share_id::text AND i.recipient = s.wallet
        AND i.genesis_hash = '5eykt4UsFv8P8NJdTREpY1vzqKqZKvdpKuc147dw2N9d'
        AND i.decimals = 6 AND i.authority = i.fee_payer
        AND i.authority NOT IN (
            i.recipient, i.source, i.destination, i.program,
            '5ZkjEjfDAPuSg7pRxCRJsJuZ8FByRSyAgAA8SLMMpump',
            'Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB'
        )
        AND (
            (s.selected_asset = 'ASPORE' AND i.producer_namespace = 'product.aspore.v1'
                AND i.raw_amount = s.aspore_raw
                AND i.mint = '5ZkjEjfDAPuSg7pRxCRJsJuZ8FByRSyAgAA8SLMMpump'
                AND i.program = 'TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb')
            OR (s.selected_asset = 'USDT' AND i.producer_namespace = 'product.usdt.v1'
                AND i.raw_amount = s.usdt_raw
                AND i.mint = 'Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB'
                AND i.program = 'TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA')
        )
$$;

CREATE OR REPLACE FUNCTION require_product_delivery_choice() RETURNS TRIGGER AS $$
DECLARE
    matches BOOLEAN;
BEGIN
    IF NEW.allocation_id ~ '^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$' THEN
        EXECUTE pg_catalog.format(
            'SELECT %I.product_delivery_matches($1, s)
             FROM %I.product_revenue_shares s WHERE s.share_id = $2',
            TG_TABLE_SCHEMA, TG_TABLE_SCHEMA
        ) INTO matches USING NEW, NEW.allocation_id::uuid;
    END IF;
    IF matches IS NOT TRUE THEN
        RAISE EXCEPTION 'Product delivery must match the selected share' USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE OR REPLACE TRIGGER product_delivery_choice
    BEFORE INSERT ON payout_delivery_intents
    FOR EACH ROW WHEN (NEW.producer_namespace IN ('product.aspore.v1', 'product.usdt.v1'))
    EXECUTE FUNCTION require_product_delivery_choice();

CREATE OR REPLACE FUNCTION require_claimable_delivery() RETURNS TRIGGER AS $$
DECLARE
    claimable BOOLEAN;
BEGIN
    -- A missing parent must fail closed even if a concurrent insert later satisfies the FK.
    EXECUTE pg_catalog.format(
        'SELECT producer_namespace NOT IN (''product.aspore.v1'', ''product.usdt.v1'')
         FROM %I.payout_delivery_intents WHERE intent_id = $1',
        TG_TABLE_SCHEMA
    ) INTO claimable USING NEW.intent_id;
    IF claimable IS NOT TRUE THEN
        RAISE EXCEPTION 'Delivery is offline or absent' USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE OR REPLACE TRIGGER product_delivery_offline
    BEFORE INSERT OR UPDATE ON payout_delivery_claims
    FOR EACH ROW EXECUTE FUNCTION require_claimable_delivery();

-- Trigger DDL locks both tables against concurrent writes through this final validation.
DO $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM payout_delivery_intents i
        LEFT JOIN product_revenue_shares s ON s.share_id::text = i.allocation_id
        LEFT JOIN payout_delivery_claims c ON c.intent_id = i.intent_id
        WHERE i.producer_namespace IN ('product.aspore.v1', 'product.usdt.v1')
            AND (c.intent_id IS NOT NULL OR product_delivery_matches(i, s) IS NOT TRUE)
    ) THEN
        RAISE EXCEPTION 'Existing product delivery is inconsistent or already claimed'
            USING ERRCODE = '23514';
    END IF;
END;
$$;
