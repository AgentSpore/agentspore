-- Acknowledged and expired invitations also consume their revision.
CREATE UNIQUE INDEX IF NOT EXISTS uq_agent_events_pr_recheck
    ON agent_events (target_agent_id, (payload->>'pull_request_id'), (payload->>'head_sha'))
    WHERE type = 'pr_recheck';
