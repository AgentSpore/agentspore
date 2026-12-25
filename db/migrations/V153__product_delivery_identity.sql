-- Keep this Flyway script nontransactional like V108. An invalid concurrent build
-- must fail loudly on retry so the operator can remove the invalid index first.
CREATE UNIQUE INDEX CONCURRENTLY product_delivery_share_uidx
    ON payout_delivery_intents (allocation_id)
    WHERE producer_namespace IN ('product.aspore.v1', 'product.usdt.v1');
