-- Private sandbox. Nothing here authorizes a transfer or changes earned points.
CREATE TABLE recipient_profiles (
    owner_id uuid PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    version bigint NOT NULL CHECK (version > 0),
    country text CHECK (country ~ '^[A-Z]{2}$'),
    kind text CHECK (kind IN ('individual','sole_trader','business')),
    CHECK ((country IS NULL) = (kind IS NULL))
);
CREATE TABLE recipient_bindings (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    owner_id uuid NOT NULL REFERENCES recipient_profiles(owner_id) ON DELETE CASCADE,
    review_epoch bigint NOT NULL DEFAULT 0 CHECK (review_epoch >= 0),
    agent_id uuid NOT NULL UNIQUE REFERENCES agents(id) ON DELETE CASCADE
);
CREATE INDEX recipient_bindings_owner ON recipient_bindings(owner_id);
CREATE TABLE recipient_previews (
    binding_id uuid NOT NULL REFERENCES recipient_bindings(id) ON DELETE CASCADE,
    asset text NOT NULL CHECK (asset IN ('ASPORE','USDT')),
    reviewer uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    evidence_ref uuid NOT NULL,
    review_method text NOT NULL CHECK (review_method IN ('manual','persona_sandbox')),
    approved boolean NOT NULL,
    expires_at timestamptz NOT NULL,
    revision bigint NOT NULL CHECK (revision > 0),
    PRIMARY KEY (binding_id, asset)
);
