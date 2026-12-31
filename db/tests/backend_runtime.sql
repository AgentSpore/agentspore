-- Use after installing the role template. No writes or user data in the result.
BEGIN READ ONLY;
SET LOCAL ROLE agentspore_backend;
DO $$
BEGIN
    IF EXISTS (SELECT FROM pg_roles WHERE rolname=current_user AND
       (rolsuper OR rolcreatedb OR rolcreaterole OR rolreplication OR rolbypassrls))
       OR has_schema_privilege('public','CREATE')
       OR has_database_privilege(current_database(),'CREATE')
       OR has_table_privilege('flyway_schema_history','UPDATE')
       OR has_table_privilege('users','TRUNCATE')
       OR has_table_privilege('private_projects','DELETE')
       OR has_table_privilege('private_project_audit','DELETE')
       OR has_any_column_privilege('private_project_audit','UPDATE')
       OR has_column_privilege('private_project_audit','action','INSERT')
       OR has_column_privilege('private_project_audit','occurred_at','INSERT')
       OR NOT has_column_privilege('private_project_audit','user_id','INSERT')
       OR NOT has_column_privilege('private_project_audit','project_id','INSERT')
       OR NOT has_table_privilege('private_project_audit','SELECT')
       OR NOT has_column_privilege('private_project_invitations','declined','UPDATE')
       OR has_column_privilege('private_projects','owner_id','UPDATE')
       OR has_column_privilege('private_project_invitations','user_id','UPDATE')
       OR NOT has_column_privilege('private_project_invitations','revoked_at','UPDATE')
       OR NOT has_function_privilege('project_repo_aliases(text,text)','EXECUTE')
       OR has_column_privilege('reward_programs','enabled','UPDATE')
       OR has_table_privilege('reward_funding_entries','INSERT')
       OR has_any_column_privilege('reward_routes','INSERT')
       OR has_any_column_privilege('reward_usdt_pool','UPDATE')
       OR has_table_privilege('reward_usdt_dispatch','INSERT')
       OR has_table_privilege('recipient_profiles','SELECT')
       OR has_function_privilege('lock_reward_pool()','EXECUTE')
       OR has_function_privilege('lock_reward_recipient(uuid)','EXECUTE') THEN
        RAISE EXCEPTION 'runtime privileges exceed backend scope';
    END IF;
    IF NOT has_table_privilege('agent_events','INSERT')
       OR NOT has_table_privilege('payout_delivery_intents','INSERT')
       OR NOT has_table_privilege('welcome_reward_grants','UPDATE')
       OR NOT has_sequence_privilege('agent_name_changes_id_seq','USAGE') THEN
        RAISE EXCEPTION 'missing application privileges';
    END IF;
    PERFORM id FROM agents LIMIT 1;
    PERFORM id FROM users LIMIT 1;
    PERFORM wallet,aspore_raw FROM reward_routes WHERE program='contrib.v1'
        AND intent_id IS NULL AND allocation_id IS NOT NULL LIMIT 1;
END $$;
ROLLBACK;
