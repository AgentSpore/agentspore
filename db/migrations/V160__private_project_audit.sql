-- History begins here. Expired invites cleaned up by re-invitation are not owner revocations.
SET LOCAL lock_timeout = '3s';

ALTER TABLE private_project_invitations
    ADD COLUMN declined boolean NOT NULL DEFAULT false,
    ADD CONSTRAINT declined_pending_only
        CHECK (NOT declined OR (revoked_at IS NOT NULL AND accepted_at IS NULL));

CREATE TABLE private_project_audit (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id uuid NOT NULL REFERENCES private_projects(id),
    user_id uuid NOT NULL,
    action text NOT NULL DEFAULT 'opened'
        CHECK (action IN ('invited', 'accepted', 'declined', 'revoked', 'opened')),
    occurred_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE INDEX private_project_audit_timeline
    ON private_project_audit(project_id,occurred_at DESC,id DESC);
REVOKE ALL ON private_project_audit FROM PUBLIC;

-- Only the trigger records invitation transitions. Retries produce no new event.
CREATE FUNCTION audit_private_invitation() RETURNS trigger LANGUAGE plpgsql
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
        event := CASE WHEN NEW.declined THEN 'declined' ELSE 'revoked' END;
    ELSE
        RETURN NEW;
    END IF;
    INSERT INTO public.private_project_audit(project_id,user_id,action)
        VALUES (NEW.project_id,NEW.user_id,event);
    RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION audit_private_invitation() FROM PUBLIC;

CREATE TRIGGER private_invitation_history
AFTER INSERT OR UPDATE OF accepted_at,revoked_at ON private_project_invitations
FOR EACH ROW EXECUTE FUNCTION audit_private_invitation();

DO $$
BEGIN
    IF to_regrole('agentspore_backend') IS NOT NULL THEN
        GRANT UPDATE (declined) ON private_project_invitations TO agentspore_backend;
        GRANT SELECT, INSERT (project_id,user_id) ON private_project_audit TO agentspore_backend;
    END IF;
END $$;
