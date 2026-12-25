-- One upstream allocation offers two amounts. The recipient can select only one.
SET LOCAL lock_timeout = '3s';

CREATE TABLE IF NOT EXISTS product_revenue_shares (
    share_id UUID PRIMARY KEY,
    project_id UUID NOT NULL REFERENCES projects(id) ON DELETE RESTRICT,
    distribution_id UUID NOT NULL,
    user_id UUID NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
    aspore_raw TEXT NOT NULL CHECK (aspore_raw ~ '^[1-9][0-9]{0,19}$'
        AND aspore_raw::numeric BETWEEN 1 AND 18446744073709551615),
    usdt_raw TEXT NOT NULL CHECK (usdt_raw ~ '^[1-9][0-9]{0,19}$'
        AND usdt_raw::numeric BETWEEN 1 AND 18446744073709551615),
    created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    selected_asset TEXT CHECK (selected_asset IN ('ASPORE', 'USDT')),
    wallet TEXT CHECK (wallet ~ '^[1-9A-HJ-NP-Za-km-z]{32,44}$'),
    choice_signature BYTEA CHECK (octet_length(choice_signature) = 64),
    selected_at TIMESTAMPTZ,
    UNIQUE (project_id, distribution_id, user_id),
    CHECK (num_nonnulls(selected_asset, wallet, choice_signature, selected_at) IN (0, 4))
);

CREATE INDEX IF NOT EXISTS product_revenue_shares_user_idx ON product_revenue_shares (user_id);
