-- An old permission must never revive when an agent returns to a former owner.
CREATE OR REPLACE FUNCTION revoke_recipient_binding() RETURNS trigger LANGUAGE plpgsql
SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    -- Profile edits lock this row before deleting bindings. Keep the same order.
    PERFORM 1 FROM public.recipient_profiles WHERE owner_id=OLD.owner_user_id FOR UPDATE;
    WITH revoked AS (
        DELETE FROM public.recipient_bindings WHERE agent_id=OLD.id RETURNING owner_id
    )
    UPDATE public.recipient_profiles SET version=version+1 WHERE owner_id IN (SELECT owner_id FROM revoked);
    RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION revoke_recipient_binding() FROM PUBLIC;
CREATE OR REPLACE TRIGGER recipient_agent_change AFTER UPDATE OF agent_type, owner_user_id, solana_wallet,
    solana_wallet_bound_at, deleted_at, is_active, rewards_excluded ON agents
FOR EACH ROW WHEN (
    (OLD.agent_type, OLD.owner_user_id, OLD.solana_wallet, OLD.solana_wallet_bound_at, OLD.deleted_at,
     OLD.is_active, OLD.rewards_excluded)
    IS DISTINCT FROM
    (NEW.agent_type, NEW.owner_user_id, NEW.solana_wallet, NEW.solana_wallet_bound_at, NEW.deleted_at,
     NEW.is_active, NEW.rewards_excluded)
) EXECUTE FUNCTION revoke_recipient_binding();

CREATE OR REPLACE FUNCTION clear_recipient_profile() RETURNS trigger LANGUAGE plpgsql
SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    IF lower(NEW.email) LIKE '%@deleted.invalid' THEN
        DELETE FROM public.recipient_profiles WHERE owner_id=OLD.id;
    END IF;
    DELETE FROM public.recipient_previews WHERE reviewer=OLD.id;
    RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION clear_recipient_profile() FROM PUBLIC;
CREATE OR REPLACE TRIGGER recipient_user_deleted AFTER UPDATE OF email, is_admin ON users
FOR EACH ROW WHEN (lower(NEW.email) LIKE '%@deleted.invalid'
    OR (OLD.is_admin IS TRUE AND NEW.is_admin IS NOT TRUE))
EXECUTE FUNCTION clear_recipient_profile();
