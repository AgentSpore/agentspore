-- Only the system expiry worker can journal a refund without an agent identity.
-- Explicit expiry requests still carry the authenticated participant's ID.
ALTER TABLE sandbox_journal
    ALTER COLUMN actor_id DROP NOT NULL,
    ADD CONSTRAINT sandbox_actor_required CHECK (actor_id IS NOT NULL OR action = 'expire');

CREATE INDEX sandbox_reserve_age ON sandbox_journal (created_at, seq)
    WHERE action = 'reserve';
