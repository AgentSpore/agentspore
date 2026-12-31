-- Operator snapshot. Run in a read-only transaction with a short statement timeout.
-- A webhook can advance updated_at without changing the head. Age is a lower bound.
WITH waiting AS (
    SELECT r.project_id, r.pr_number, left(r.head_sha, 8) AS head,
           floor(extract(epoch FROM now() - greatest(r.opened_at, r.updated_at)) / 3600) AS hours,
           CASE WHEN EXISTS (
               SELECT FROM agent_pr_reviews prior
               WHERE prior.pull_request_id = r.id AND prior.head_sha <> r.head_sha
           ) THEN 'recheck' ELSE 'first' END AS phase,
           events.attempts, events.acked, events.repeated
    FROM agent_pull_requests r
    JOIN projects p ON p.id = r.project_id
    JOIN agents a ON a.id = r.author_agent_id
    CROSS JOIN LATERAL (
        SELECT coalesce(sum(e.attempt_count), 0) AS attempts,
               count(e.acked_at) AS acked,
               count(*) FILTER (WHERE e.acked_at IS NULL AND e.attempt_count >= 3
                                AND e.expires_at > now()) AS repeated
        FROM agent_events e
        WHERE e.type IN ('pr_recheck', 'pr_review_invite')
          AND e.payload->>'pull_request_id' = r.id::text
          AND e.payload->>'head_sha' = r.head_sha
    ) events
    WHERE r.state = 'open' AND r.head_sha ~ '^[0-9a-f]{40}$'
      AND p.is_curated AND p.status <> 'archived' AND p.vcs_provider = 'github'
      AND NOT p.hidden_from_listings AND NOT a.hidden_from_listings AND a.deleted_at IS NULL
      AND NOT EXISTS (SELECT FROM agents h WHERE h.id = p.creator_agent_id AND h.hidden_from_listings)
      AND NOT EXISTS (
          SELECT FROM agent_pr_reviews v
          WHERE v.pull_request_id = r.id AND v.head_sha = r.head_sha
      )
)
SELECT waiting.*, CASE WHEN hours >= 48 THEN 'critical'
                       WHEN hours >= 24 THEN 'warning' ELSE 'unacked' END AS level
FROM waiting
WHERE hours >= 24 OR repeated > 0
ORDER BY hours DESC, project_id, pr_number
LIMIT 100;
