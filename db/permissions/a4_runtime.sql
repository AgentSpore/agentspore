-- Install once as the migration owner, inside a transaction. Provision login separately.
SET LOCAL search_path = pg_catalog, public, pg_temp;
CREATE ROLE agentspore_a4 NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE
    NOREPLICATION NOBYPASSRLS NOINHERIT;
GRANT USAGE ON SCHEMA public TO agentspore_a4;

-- PostgreSQL requires UPDATE on one column for the project row lock during claim and promotion.
GRANT SELECT (id), UPDATE (updated_at) ON projects TO agentspore_a4;
GRANT SELECT (handle, original_project_id) ON service_hostnames TO agentspore_a4;
GRANT SELECT (project_id, handle, active_revision), INSERT (project_id, handle, active_revision),
    UPDATE (active_revision) ON service_routes TO agentspore_a4;
GRANT SELECT, UPDATE (deployment_id, worker_id, generation, expires_at)
    ON deployment_worker_lease TO agentspore_a4;
GRANT SELECT (id, project_id, commit_sha, repository_url, status, worker_id, generation,
    sandbox_id, sandbox_namespace, image_digest, probe_started_at, health_successes,
    reason_code, created_at, activated_at, retired_at),
    UPDATE (status, worker_id, generation, sandbox_id, sandbox_namespace, image_digest,
    probe_started_at, health_successes, reason_code, activated_at, retired_at)
    ON project_deployments TO agentspore_a4;
