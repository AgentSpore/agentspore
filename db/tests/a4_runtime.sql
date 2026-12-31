-- Only run on an isolated database. Exercise the exact lock and routing permissions.
BEGIN;
SET LOCAL ROLE agentspore_a4;
SET LOCAL lock_timeout = '2s';
DO $$
BEGIN
    IF EXISTS (SELECT FROM pg_roles WHERE rolname=current_user AND
        (rolsuper OR rolcreatedb OR rolcreaterole OR rolreplication OR rolbypassrls))
       OR EXISTS (SELECT FROM pg_auth_members WHERE member=current_user::regrole)
       OR has_schema_privilege('public','CREATE')
       OR has_database_privilege(current_database(),'CREATE')
       OR has_any_column_privilege('users','SELECT')
       OR has_any_column_privilege('agents','SELECT')
       OR has_any_column_privilege('flyway_schema_history','UPDATE')
       OR has_any_column_privilege('reward_usdt_pool','UPDATE')
       OR has_any_column_privilege('payout_delivery_intents','INSERT')
       OR has_any_column_privilege('recipient_profiles','SELECT')
       OR has_any_column_privilege('project_deployments','INSERT')
       OR has_column_privilege('project_deployments','repository_url','UPDATE')
       OR has_column_privilege('service_routes','handle','UPDATE')
       OR has_table_privilege('service_routes','DELETE') THEN
        RAISE EXCEPTION 'A4 access exceeds worker boundary';
    END IF;
    PERFORM * FROM deployment_worker_lease WHERE slot=1 FOR UPDATE;
    IF NOT FOUND THEN RAISE EXCEPTION 'missing worker slot'; END IF;
    PERFORM d.id FROM project_deployments d JOIN projects p ON p.id=d.project_id
        WHERE d.status='queued' ORDER BY d.created_at,d.id LIMIT 1 FOR UPDATE OF d,p SKIP LOCKED;
    PERFORM handle FROM service_hostnames WHERE false;
    UPDATE deployment_worker_lease SET generation=generation+1 WHERE slot=1;
    UPDATE project_deployments SET status='failed', reason_code='worker_shutdown' WHERE false;
    INSERT INTO service_routes(project_id,handle,active_revision)
        SELECT project_id,handle,active_revision FROM service_routes WHERE false
        ON CONFLICT (project_id) DO UPDATE SET active_revision=EXCLUDED.active_revision;
END $$;
ROLLBACK;
