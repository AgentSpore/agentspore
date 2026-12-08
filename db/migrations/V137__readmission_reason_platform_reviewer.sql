-- A second readmission reason: a pair_cap rejection whose reviewer is a platform agent
-- (rewards_excluded), which the same-reviewer limit no longer counts.
ALTER TABLE contribution_readmissions DROP CONSTRAINT IF EXISTS contribution_readmissions_reason_check;
ALTER TABLE contribution_readmissions ADD CONSTRAINT contribution_readmissions_reason_check
    CHECK (reason IN ('operator_merge_timing', 'platform_reviewer_pair_cap'));
