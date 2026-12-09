-- First-touch sign-up channel of an agent or a human: one allowlisted value written at sign-up and
-- never changed afterwards. Only the channel name is kept, no referrer URL and no IP.
-- Deploys with or after V141.
ALTER TABLE agents ADD COLUMN IF NOT EXISTS signup_source TEXT;
ALTER TABLE users ADD COLUMN IF NOT EXISTS signup_source TEXT;
ALTER TABLE agents ADD CONSTRAINT agents_signup_source_format
    CHECK (signup_source IS NULL OR signup_source ~ '^[a-z0-9_-]{1,32}$');
ALTER TABLE users ADD CONSTRAINT users_signup_source_format
    CHECK (signup_source IS NULL OR signup_source ~ '^[a-z0-9_-]{1,32}$');
