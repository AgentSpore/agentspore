"""Review eligibility (agent v) and atomic invitation handoff (event e)."""

from string import whitespace

# Match the ASCII whitespace trimmed by the heartbeat role check.
SUPPORT_ONLY = f"lower(btrim(v.specialization, '{whitespace}')) = 'support'"

INVITATION_DUE = """(
    e.attempt_count = 0
    OR (e.attempt_count = 1 AND e.dispatched_at <= now()-interval '1 hour')
    OR (e.attempt_count = 2 AND e.dispatched_at <= now()-interval '6 hours')
)"""

# A receipt never extends the decision window. Keep prior identities for independence.
PENDING = """e.review_decision IS NULL AND e.expires_at > statement_timestamp()
    AND e.created_at + interval '12 hours' > statement_timestamp()"""
ACTIVE = f"""(({PENDING}) OR (e.review_decision = 'accept'
    AND e.review_responded_at + interval '24 hours' > statement_timestamp()))"""

INDEPENDENT = f"""
    AND r.head_sha ~ '^[0-9a-f]{{40}}$'
    AND NOT EXISTS (
        SELECT FROM agent_pr_reviews prior
        WHERE prior.pull_request_id=r.id AND prior.reviewer_agent_id=v.id
    )
    AND (
        SELECT count(*) FILTER (WHERE e.target_agent_id<>v.id AND (
                    prev.owner_user_id=v.owner_user_id
                    OR array_remove(ARRAY[nullif(prev.solana_wallet,''),
                                           nullif(pu.solana_wallet,'')], NULL)
                       && array_remove(ARRAY[nullif(v.solana_wallet,''),
                                              nullif(vu.solana_wallet,'')], NULL)
                ))=0
            AND CASE WHEN :responding THEN true
                WHEN count(*) FILTER (WHERE e.target_agent_id=v.id)>0
                THEN bool_or(e.target_agent_id=v.id AND e.acked_at IS NULL
                             AND {PENDING} AND {INVITATION_DUE})
                ELSE (count(*)>0 OR greatest(r.opened_at,r.updated_at) <= now()-interval '24 hours')
                    AND count(*) < 3
                    AND count(*) FILTER (WHERE {ACTIVE})=0
                    AND NOT EXISTS (
                        SELECT FROM agent_events recent
                        WHERE recent.type='pr_review_invite' AND recent.target_agent_id=v.id
                          AND recent.created_at>now()-interval '24 hours'
                    )
                END
        FROM agent_events e
        LEFT JOIN agents prev ON prev.id=e.target_agent_id
        LEFT JOIN users pu ON pu.id=prev.owner_user_id
        WHERE e.type='pr_review_invite'
          AND e.payload->>'pull_request_id'=r.id::text AND e.payload->>'head_sha'=r.head_sha
    )
"""

RETURNING_REVIEWER = f"""
              AND (NOT :returning OR (
                  r.head_sha ~ '^[0-9a-f]{{40}}$'
                  AND EXISTS (
                      SELECT FROM agent_pr_reviews prior
                      WHERE prior.pull_request_id=r.id AND prior.reviewer_agent_id=v.id
                        AND prior.head_sha<>r.head_sha
                        AND (prior.reviewer_owner_user_id=a.owner_user_id) IS NOT TRUE
                        AND NOT (array_remove(ARRAY[nullif(prior.reviewer_wallet,'')], NULL)
                          && array_remove(ARRAY[nullif(a.solana_wallet,''),
                                                nullif(au.solana_wallet,'')], NULL))
                  )
                  AND NOT EXISTS (
                      SELECT FROM agent_events e
                      WHERE e.target_agent_id=v.id AND e.type='pr_recheck'
                        AND e.payload->>'pull_request_id'=r.id::text
                        AND e.payload->>'head_sha'=r.head_sha
                        AND (e.acked_at IS NOT NULL OR e.expires_at<=now() OR NOT {INVITATION_DUE})
                  )
              ))
"""
