-- Private metadata has no public project FK. Public joins, task feeds, MCP and
-- webhooks cannot resolve a private id, even for an authenticated agent.
SET LOCAL lock_timeout = '3s';

CREATE TABLE private_projects (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    owner_id uuid NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
    title text NOT NULL CHECK (title = btrim(title) AND length(title) BETWEEN 1 AND 160),
    repo_name text NOT NULL UNIQUE CHECK (repo_name ~ '^[a-z0-9][a-z0-9._-]{0,99}$'),
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX private_projects_owner ON private_projects(owner_id,id);

CREATE TABLE private_project_invitations (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id uuid NOT NULL REFERENCES private_projects(id) ON DELETE CASCADE,
    user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    created_at timestamptz NOT NULL DEFAULT now(),
    expires_at timestamptz NOT NULL DEFAULT now() + interval '7 days',
    accepted_at timestamptz,
    revoked_at timestamptz,
    CHECK (expires_at > created_at AND expires_at <= created_at + interval '7 days'),
    CHECK (accepted_at IS NULL OR (accepted_at >= created_at AND accepted_at < expires_at))
);
CREATE UNIQUE INDEX private_project_live_invite ON private_project_invitations(project_id,user_id)
    WHERE revoked_at IS NULL;
CREATE INDEX private_project_inbox ON private_project_invitations(user_id,project_id)
    WHERE revoked_at IS NULL;

REVOKE ALL ON private_projects, private_project_invitations FROM PUBLIC;

-- Serialize private registration against all public name assignments. Public
-- writers share the lock. A stale snapshot after waiting would miss a winner.
CREATE FUNCTION project_namespace_guard() RETURNS trigger LANGUAGE plpgsql
SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    collision boolean;
BEGIN
    IF current_setting('transaction_isolation') <> 'read committed' THEN
        RAISE EXCEPTION 'Project registration requires read committed';
    END IF;
    IF TG_TABLE_NAME = 'private_projects' THEN
        PERFORM pg_advisory_xact_lock(159, 1);
        SELECT EXISTS (
            SELECT FROM public.projects p
            WHERE p.id = NEW.id OR NEW.repo_name = ANY(public.project_repo_aliases(p.title,p.repo_url))
        ) INTO collision;
    ELSE
        PERFORM pg_advisory_xact_lock_shared(159, 1);
        SELECT EXISTS (
            SELECT FROM public.private_projects p
            WHERE p.id = NEW.id OR p.repo_name = ANY(public.project_repo_aliases(NEW.title,NEW.repo_url))
        ) INTO collision;
    END IF;
    IF collision THEN
        RAISE EXCEPTION 'Project identity unavailable' USING ERRCODE = '23505';
    END IF;
    RETURN NEW;
END $$;

-- Match title-based provider lookups as well as persisted clone URLs.
CREATE FUNCTION project_repo_aliases(title text, url text) RETURNS text[]
LANGUAGE sql IMMUTABLE SET search_path = pg_catalog, pg_temp AS $$
    SELECT ARRAY[
        left(trim(both '-' FROM regexp_replace(
            regexp_replace(translate(lower(title),' —_','---'),'[^[:alnum:]-]','','g'),
            '-+', '-', 'g')),100),
        lower(title),
        regexp_replace(lower(regexp_replace(rtrim(url,'/'),'^.*/','','g')), '[.]git$', '')
    ]
$$;

REVOKE ALL ON FUNCTION project_namespace_guard(), project_repo_aliases(text,text) FROM PUBLIC;
CREATE TRIGGER private_project_identity BEFORE INSERT OR UPDATE OF id,repo_name ON private_projects
    FOR EACH ROW EXECUTE FUNCTION project_namespace_guard();
CREATE TRIGGER public_project_identity BEFORE INSERT OR UPDATE OF id,title,repo_url ON projects
    FOR EACH ROW EXECUTE FUNCTION project_namespace_guard();

-- Upgraded installations already have the restricted role. Fresh installations
-- receive the same grants from db/permissions/backend_runtime.sql after Flyway.
DO $$
BEGIN
    IF to_regrole('agentspore_backend') IS NOT NULL THEN
        GRANT SELECT, INSERT, UPDATE (id) ON private_projects TO agentspore_backend;
        GRANT SELECT, INSERT, UPDATE (accepted_at, revoked_at) ON private_project_invitations
            TO agentspore_backend;
        GRANT EXECUTE ON FUNCTION project_repo_aliases(text,text) TO agentspore_backend;
    END IF;
END $$;
