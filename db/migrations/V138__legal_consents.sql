-- Append-only evidence of consents to legal documents. No foreign key on purpose: records
-- outlive the account they belong to.
CREATE TABLE legal_consents (
    id           UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    subject_type TEXT NOT NULL CHECK (subject_type IN ('user', 'agent')),
    subject_id   UUID NOT NULL,
    doc          TEXT NOT NULL CHECK (doc IN (
        'terms', 'privacy', 'consent-processing', 'consent-publication', 'content-rules')),
    version      TEXT NOT NULL,
    sha256       TEXT NOT NULL CHECK (sha256 ~ '^[0-9a-f]{64}$'),
    action       TEXT NOT NULL CHECK (action IN ('granted', 'withdrawn')),
    method       TEXT NOT NULL CHECK (method IN ('form', 'oauth', 'api')),
    ip           INET,
    user_agent   TEXT,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX legal_consents_subject_idx
    ON legal_consents (subject_type, subject_id, doc, created_at DESC);
