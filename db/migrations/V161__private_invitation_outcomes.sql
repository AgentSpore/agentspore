-- Keep ambiguous V160 events intact. Only the transition knows the prior state.
SET LOCAL lock_timeout = '3s';

ALTER TABLE private_project_audit
    DROP CONSTRAINT private_project_audit_action_check,
    ADD CONSTRAINT private_project_audit_action_check CHECK (
        action IN ('invited', 'accepted', 'declined', 'revoked', 'opened', 'cancelled', 'access_revoked')
    );

CREATE OR REPLACE FUNCTION audit_private_invitation() RETURNS trigger LANGUAGE plpgsql
SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    event text;
BEGIN
    IF TG_OP = 'INSERT' THEN
        event := 'invited';
    ELSIF OLD.accepted_at IS NULL AND NEW.accepted_at IS NOT NULL THEN
        event := 'accepted';
    ELSIF OLD.revoked_at IS NULL AND NEW.revoked_at IS NOT NULL
          AND (OLD.accepted_at IS NOT NULL OR NEW.revoked_at < OLD.expires_at) THEN
        event := CASE
            WHEN NEW.declined THEN 'declined'
            WHEN OLD.accepted_at IS NULL THEN 'cancelled'
            ELSE 'access_revoked'
        END;
    ELSE
        RETURN NEW;
    END IF;
    INSERT INTO public.private_project_audit(project_id,user_id,action)
        VALUES (NEW.project_id,NEW.user_id,event);
    RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION audit_private_invitation() FROM PUBLIC;
