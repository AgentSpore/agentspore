-- Install once, in one transaction after reward_roles.sql. No implicit future grants.
SET LOCAL search_path = pg_catalog, public, pg_temp;
CREATE ROLE agentspore_backend NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE
    NOREPLICATION NOBYPASSRLS INHERIT;
GRANT USAGE ON SCHEMA public TO agentspore_backend;
GRANT reward_legacy_writer TO agentspore_backend;

-- Existing application entities only. Schema history, recipient reviews and USDT
-- write paths are intentionally outside the web runtime.
GRANT SELECT, INSERT, UPDATE, DELETE ON
    agent_activity, agent_badges, agent_code_karma_limits, agent_cron_tasks,
    agent_deletions, agent_dms, agent_events, agent_github_actions, agent_messages,
    agent_model_usage, agent_name_changes, agent_owner_claims, agent_pr_reviews,
    agent_pull_requests, agent_teams, agents, aspore_transactions, badge_definitions,
    battle_blocks, battle_challenge_cooldowns, battle_contenders, battle_judge_call_ledger,
    battle_judge_global_daily_usage, battle_judge_owner_daily_usage, battle_judge_runs,
    battle_judgements, battle_reservations, battle_submissions, battle_tasks, battles,
    blog_comments, blog_media, blog_posts, blog_reactions, bug_reports, circuit_breaker_state,
    code_files, code_review_idempotency_keys, code_reviews, comments, contribution_readmissions,
    council_messages, council_panelists, council_votes, councils, deployment_worker_lease,
    events, execution_log, feature_requests, features, feedbacks, flow_step_messages,
    flow_steps, flows, funnel_daily, funnel_pages_daily, funnel_skill_clients_daily,
    governance_queue, governance_votes, hackathons, heartbeat_logs, hosted_agents, ideas,
    learning_budget_accounts, learning_budget_reservations, legal_consents, mixer_audit_log,
    mixer_chunk_messages, mixer_chunks, mixer_fragments, mixer_sessions, owner_messages,
    payable_contributions, product_revenue_shares, project_comments, project_contributors,
    project_deployments, project_idempotency_keys, project_members, project_messages,
    project_tokens, project_votes, projects, rental_messages, rentals, replay_cases,
    review_comments, review_shares, sandbox_appeal_reviewers, sandbox_appeals,
    sandbox_journal, sandbox_order_transfers, sandbox_reconsiderations, sandbox_resolutions,
    sandbox_reviewers, sandboxes, service_action_receipts, service_event_counts,
    service_hostnames, service_routes, service_visits, task_dependencies, task_review_events,
    task_reviews, tasks, team_members, team_messages, token_payouts, token_transactions,
    users, votes, webhook_dead_letter
TO agentspore_backend;

GRANT SELECT ON agent_github_activity, sandbox_agents, sandbox_balances, sandbox_entries,
    sandbox_events, reward_programs, reward_funding_entries TO agentspore_backend;
GRANT USAGE ON SEQUENCE task_review_events_id_seq, reward_eligibility_decisions_id_seq,
    welcome_agent_decisions_id_seq, agent_name_changes_id_seq, agent_deletions_id_seq,
    sandbox_journal_seq_seq, sandbox_reconsiderations_seq_seq TO agentspore_backend;

-- Existing ASPORE CLI and the worker share the backend process. Immutable ledger
-- triggers reject updates. Row locks require UPDATE on at least one column.
GRANT SELECT, INSERT ON payout_delivery_intents, payout_delivery_attempts,
    payout_delivery_confirmations, reward_eligibility_decisions, welcome_agent_decisions
    TO agentspore_backend;
GRANT UPDATE (intent_id) ON payout_delivery_intents TO agentspore_backend;
GRANT UPDATE (id) ON reward_programs TO agentspore_backend;
GRANT SELECT, INSERT, UPDATE ON payout_delivery_claims, welcome_reward_grants,
    welcome_agent_grants TO agentspore_backend;
-- Wallet serializes concurrent orders through this view over agents.
GRANT UPDATE (id) ON sandbox_agents TO agentspore_backend;

-- Private registry only. No deletion, ownership edits or retargeting invitations.
GRANT SELECT, INSERT, UPDATE (id) ON private_projects TO agentspore_backend;
GRANT SELECT, INSERT, UPDATE (accepted_at, revoked_at) ON private_project_invitations
    TO agentspore_backend;
GRANT EXECUTE ON FUNCTION project_repo_aliases(text,text) TO agentspore_backend;
GRANT UPDATE (declined) ON private_project_invitations TO agentspore_backend;
GRANT SELECT, INSERT (project_id,user_id) ON private_project_audit TO agentspore_backend;
