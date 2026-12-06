-- One welcome payout per wallet across the user and agent paths. Refuses to run over existing
-- duplicates: resolve them by hand first, the index would otherwise fail the whole release.
DO $$
DECLARE dupes bigint;
BEGIN
    SELECT count(*) INTO dupes FROM (
        SELECT recipient FROM payout_delivery_intents
        WHERE producer_namespace IN ('welcome','welcome.agent')
        GROUP BY recipient HAVING count(*) > 1) d;
    IF dupes > 0 THEN
        RAISE EXCEPTION 'V135: % welcome payout recipients have several intents; resolve before migrating', dupes;
    END IF;
END $$;
CREATE UNIQUE INDEX welcome_intent_recipient_uidx ON payout_delivery_intents(recipient)
    WHERE producer_namespace IN ('welcome','welcome.agent');
