-- Revoke every prior user access and refresh token with one atomic increment.
ALTER TABLE users ADD COLUMN session_version bigint NOT NULL DEFAULT 0
    CHECK (session_version >= 0);
