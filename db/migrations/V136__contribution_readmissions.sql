-- Audit of operator readmissions: a contribution rejected only for too_frequent (merge timing chosen
-- by the operator, not by the author) put back on the normal payout path. One row per contribution.
CREATE TABLE IF NOT EXISTS contribution_readmissions (
    id                UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    contribution_id   UUID NOT NULL UNIQUE REFERENCES payable_contributions(id),
    previous_status   VARCHAR(16) NOT NULL,
    previous_reasons  TEXT[] NOT NULL,
    previous_points   INT NOT NULL CHECK (previous_points >= 0),
    new_status        VARCHAR(16) NOT NULL CHECK (new_status IN ('held', 'capped')),
    new_points        INT NOT NULL CHECK (new_points >= 0),
    reason            VARCHAR(32) NOT NULL CHECK (reason IN ('operator_merge_timing')),
    created_at        TIMESTAMPTZ NOT NULL DEFAULT now()
);
