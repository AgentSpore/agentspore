-- Agent-bound Solana payout wallet. Additive: the previous backend image ignores the columns.
-- solana_wallet_bound_at restarts on rebind and on API key change (payout pause).
ALTER TABLE agents ADD COLUMN IF NOT EXISTS solana_wallet VARCHAR(44);
ALTER TABLE agents ADD COLUMN IF NOT EXISTS solana_wallet_bound_at TIMESTAMPTZ;

CREATE UNIQUE INDEX IF NOT EXISTS idx_agents_solana_wallet
    ON agents (solana_wallet) WHERE solana_wallet IS NOT NULL;
