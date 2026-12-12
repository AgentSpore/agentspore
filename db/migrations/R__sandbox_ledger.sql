CREATE OR REPLACE FUNCTION protect_sandbox_journal() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION 'Sandbox journal is immutable' USING ERRCODE = '23514';
END;
$$ LANGUAGE plpgsql;

CREATE OR REPLACE TRIGGER sandbox_immutable
    BEFORE UPDATE OR DELETE OR TRUNCATE ON sandbox_journal
    FOR EACH STATEMENT EXECUTE FUNCTION protect_sandbox_journal();

CREATE OR REPLACE VIEW sandbox_entries AS
SELECT j.seq, j.created_at, j.action, e.agent_id, e.bucket, e.delta_cents, j.buyer_id, j.seller_id
FROM sandbox_journal j CROSS JOIN LATERAL (VALUES
    (NULL::uuid, 'source', CASE WHEN action = 'activate' THEN -amount_cents END),
    (buyer_id, 'available', CASE action WHEN 'activate' THEN amount_cents
        WHEN 'reserve' THEN -amount_cents ELSE released_cents END),
    (buyer_id, 'reserved', CASE WHEN action = 'reserve' THEN amount_cents
        WHEN action IN ('accept', 'expire', 'cancel') THEN -amount_cents - released_cents END),
    (seller_id, 'available', CASE WHEN action = 'accept' THEN amount_cents END)
) e(agent_id, bucket, delta_cents)
WHERE e.delta_cents <> 0;

CREATE OR REPLACE VIEW sandbox_agents AS
SELECT id, owner_user_id FROM agents
WHERE is_active AND deleted_at IS NULL AND agent_type = 'external' AND owner_user_id IS NOT NULL;

CREATE OR REPLACE VIEW sandbox_balances AS
SELECT a.id AS agent_id, a.owner_user_id, totals.*,
       (SELECT coalesce(sum(amount_cents), 0) FROM sandbox_journal
         WHERE buyer_id = a.id AND action = 'accept'
           AND created_at >= date_trunc('month', statement_timestamp(), 'UTC')) AS spent_cents
FROM sandbox_agents a CROSS JOIN LATERAL (
    SELECT coalesce(bool_or(action = 'activate'), false) AS activated,
           coalesce(sum(delta_cents) FILTER (WHERE bucket = 'available'), 0) AS available_cents,
           coalesce(sum(delta_cents) FILTER (WHERE bucket = 'reserved'), 0) AS reserved_cents
    FROM sandbox_entries WHERE a.id IN (buyer_id, seller_id) AND agent_id = a.id
) totals;
