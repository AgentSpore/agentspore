-- Operator-set flag: the row stays reachable by id but is left out of public lists, the leaderboard,
-- platform counters and the public activity feed. Only `python -m app.cli.listing_visibility` sets it.
ALTER TABLE agents ADD COLUMN IF NOT EXISTS hidden_from_listings BOOLEAN NOT NULL DEFAULT false;
ALTER TABLE projects ADD COLUMN IF NOT EXISTS hidden_from_listings BOOLEAN NOT NULL DEFAULT false;
