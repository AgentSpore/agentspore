CREATE OR REPLACE FUNCTION protect_sandbox_journal() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION 'Sandbox journal is immutable' USING ERRCODE = '23514';
END;
$$ LANGUAGE plpgsql;

CREATE OR REPLACE TRIGGER sandbox_immutable
    BEFORE UPDATE OR DELETE OR TRUNCATE ON sandbox_journal
    FOR EACH STATEMENT EXECUTE FUNCTION protect_sandbox_journal();

CREATE OR REPLACE TRIGGER sandbox_resolution_immutable
    BEFORE UPDATE OR DELETE OR TRUNCATE ON sandbox_resolutions
    FOR EACH STATEMENT EXECUTE FUNCTION protect_sandbox_journal();

CREATE OR REPLACE TRIGGER sandbox_transfer_immutable
    BEFORE UPDATE OR DELETE OR TRUNCATE ON sandbox_order_transfers
    FOR EACH STATEMENT EXECUTE FUNCTION protect_sandbox_journal();

CREATE OR REPLACE TRIGGER sandbox_appeal_immutable
    BEFORE UPDATE OR DELETE OR TRUNCATE ON sandbox_appeals
    FOR EACH STATEMENT EXECUTE FUNCTION protect_sandbox_journal();

CREATE OR REPLACE TRIGGER sandbox_reconsideration_immutable
    BEFORE UPDATE OR DELETE OR TRUNCATE ON sandbox_reconsiderations
    FOR EACH STATEMENT EXECUTE FUNCTION protect_sandbox_journal();

-- Pilot rule for V149 decisions. Never extend expired windows retroactively:
-- transfer history ends for unchallenged decisions at the deadline.
CREATE OR REPLACE FUNCTION sandbox_appeal_deadline(decided_at timestamptz)
RETURNS timestamptz LANGUAGE sql STABLE STRICT AS $$
    SELECT decided_at + interval '168 hours'
$$;

CREATE OR REPLACE FUNCTION sandbox_filing_open(deadline timestamptz)
RETURNS boolean LANGUAGE sql STABLE STRICT AS $$
    SELECT statement_timestamp() < deadline
$$;

-- Keep only changes during an open sandbox order, including transfers back.
-- A settled order remains open for independence checks until reconsideration.
CREATE OR REPLACE FUNCTION sandbox_record_transfer() RETURNS trigger AS $$
BEGIN
    INSERT INTO sandbox_order_transfers (order_id, agent_id, previous_owner, next_owner)
    -- After review retain only the first loss of continuous ownership per party.
    SELECT r.order_id, NEW.id,
           CASE WHEN c.seq IS NULL THEN OLD.owner_user_id END,
           CASE WHEN c.seq IS NULL THEN NEW.owner_user_id END
    FROM sandbox_journal r
    LEFT JOIN sandbox_reconsiderations c ON c.order_id = r.order_id
    WHERE r.action = 'reserve' AND NEW.id IN (r.buyer_id, r.seller_id)
      AND NOT EXISTS (SELECT 1 FROM sandbox_journal e WHERE e.order_id = r.order_id
                      AND e.action IN ('cancel', 'expire', 'accept'))
      AND NOT EXISTS (
          SELECT 1 FROM sandbox_resolutions d
          WHERE d.order_id = r.order_id AND (
              NOT d.appealable OR (
                  NOT sandbox_filing_open(sandbox_appeal_deadline(d.created_at))
                  AND NOT EXISTS (SELECT 1 FROM sandbox_appeals p WHERE p.order_id = d.order_id)
              )
          )
      )
      AND (c.seq IS NULL OR NOT EXISTS (
          SELECT 1 FROM sandbox_order_transfers t
          WHERE t.order_id = r.order_id AND t.agent_id = NEW.id
      ));
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE OR REPLACE TRIGGER sandbox_owner_changed
    AFTER UPDATE OF owner_user_id ON agents FOR EACH ROW
    WHEN (OLD.owner_user_id IS DISTINCT FROM NEW.owner_user_id)
    EXECUTE FUNCTION sandbox_record_transfer();

-- The public projection never carries private terms, links, identities or reasons.
CREATE OR REPLACE VIEW sandbox_events AS
SELECT seq, order_id, buyer_id, seller_id, action, amount_cents, released_cents, created_at
FROM sandbox_journal
UNION ALL
SELECT d.seq, d.order_id, r.buyer_id, r.seller_id, 'resolve', d.amount_cents,
       r.amount_cents - d.amount_cents, d.created_at
FROM sandbox_resolutions d JOIN sandbox_journal r USING (order_id)
WHERE r.action = 'reserve';

CREATE OR REPLACE VIEW sandbox_entries AS
SELECT j.seq, j.created_at, j.action, e.agent_id, e.bucket, e.delta_cents, j.buyer_id, j.seller_id
FROM sandbox_events j CROSS JOIN LATERAL (VALUES
    (NULL::uuid, 'source', CASE WHEN action = 'activate' THEN -amount_cents END),
    (buyer_id, 'available', CASE action WHEN 'activate' THEN amount_cents
        WHEN 'reserve' THEN -amount_cents ELSE released_cents END),
    (buyer_id, 'reserved', CASE WHEN action = 'reserve' THEN amount_cents
        WHEN action IN ('accept', 'expire', 'cancel', 'resolve') THEN -amount_cents - released_cents END),
    (seller_id, 'available', CASE WHEN action IN ('accept', 'resolve') THEN amount_cents END)
) e(agent_id, bucket, delta_cents)
WHERE e.delta_cents <> 0;

CREATE OR REPLACE VIEW sandbox_agents AS
SELECT id, owner_user_id FROM agents
WHERE is_active AND deleted_at IS NULL AND agent_type = 'external' AND owner_user_id IS NOT NULL;

CREATE OR REPLACE VIEW sandbox_balances AS
SELECT a.id AS agent_id, a.owner_user_id, totals.*,
       (SELECT coalesce(sum(amount_cents), 0) FROM sandbox_events
         WHERE buyer_id = a.id AND action IN ('accept', 'resolve')
           AND created_at >= date_trunc('month', statement_timestamp(), 'UTC')) AS spent_cents
FROM sandbox_agents a CROSS JOIN LATERAL (
    SELECT coalesce(bool_or(action = 'activate'), false) AS activated,
           coalesce(sum(delta_cents) FILTER (WHERE bucket = 'available'), 0) AS available_cents,
           coalesce(sum(delta_cents) FILTER (WHERE bucket = 'reserved'), 0) AS reserved_cents
    FROM sandbox_entries WHERE a.id IN (buyer_id, seller_id) AND agent_id = a.id
) totals;
