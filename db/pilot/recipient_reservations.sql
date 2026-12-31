-- Disposable DB only, in one transaction after Flyway V157 and repeatable migrations.
SET LOCAL lock_timeout = '3s';
LOCK TABLE reward_routes IN ACCESS EXCLUSIVE MODE;
DO $$ BEGIN
    IF EXISTS (SELECT FROM reward_routes) THEN
        RAISE EXCEPTION 'requires an empty reward pilot';
    END IF;
END $$;
CREATE FUNCTION reject_reward_delivery() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'simulation only';
END $$;
-- Also rejects mirrored ASPORE intents, rolling back their insertion.
CREATE TRIGGER simulation_only BEFORE INSERT ON reward_routes
FOR EACH STATEMENT EXECUTE FUNCTION reject_reward_delivery();

CREATE TABLE recipient_test_limits (
    asset text PRIMARY KEY CHECK (asset IN ('ASPORE','USDT')),
    capacity numeric(20,0) NOT NULL DEFAULT 0 CHECK (capacity >= 0)
);
INSERT INTO recipient_test_limits(asset) VALUES ('ASPORE'), ('USDT');

CREATE TABLE recipient_test_holds (
    allocation_id text PRIMARY KEY,
    quote_id uuid UNIQUE NOT NULL REFERENCES reward_quotes,
    binding_id uuid NOT NULL,
    asset text NOT NULL REFERENCES recipient_test_limits,
    revision bigint NOT NULL,
    bonus boolean NOT NULL,
    FOREIGN KEY (binding_id,asset) REFERENCES recipient_previews ON DELETE CASCADE
);

CREATE VIEW recipient_active_holds AS
SELECT h.*, b.owner_id,q.wallet,q.subject_id,
       CASE h.asset WHEN 'ASPORE' THEN q.aspore_raw ELSE q.usdt_raw END AS amount
FROM recipient_test_holds h
JOIN recipient_bindings b ON b.id=h.binding_id
JOIN recipient_previews v USING(binding_id,asset,revision)
JOIN reward_quotes q USING(quote_id,allocation_id)
WHERE b.agent_id=q.subject_id AND v.approved AND v.expires_at>clock_timestamp()
  AND q.expires_at>extract(epoch FROM clock_timestamp());
