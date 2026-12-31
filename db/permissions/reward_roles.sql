-- One-time group template for a clean schema. No logins or memberships.
-- Run in one transaction. Existing application permissions remain separate.
SET LOCAL search_path = pg_catalog, public, pg_temp;
CREATE ROLE reward_legacy_writer;
CREATE ROLE reward_quote_writer;
CREATE ROLE reward_reservation_writer;
CREATE ROLE reward_settlement_writer;
CREATE ROLE reward_ledger_reader;
GRANT INSERT, SELECT ON reward_quotes TO reward_quote_writer;
GRANT SELECT ON reward_quotes, reward_routes, reward_usdt_pool TO reward_reservation_writer;
GRANT INSERT (program,allocation_id,wallet,subject_id,quote_id,aspore_raw,usdt_raw,
    issued_at,expires_at,proof,first_pr_bonus,owner_user_id) ON reward_routes TO reward_reservation_writer;
GRANT SELECT (id,owner_user_id) ON agents TO reward_reservation_writer;
GRANT EXECUTE ON FUNCTION lock_reward_pool() TO reward_reservation_writer, reward_settlement_writer;
GRANT SELECT ON reward_routes, reward_usdt_pool TO reward_settlement_writer;
GRANT SELECT, INSERT ON reward_usdt_attempts, reward_usdt_decisions,
    reward_usdt_dispatch, reward_usdt_outcomes TO reward_settlement_writer;
GRANT SELECT ON reward_usdt_pool TO reward_ledger_reader;
GRANT USAGE ON SCHEMA public TO reward_legacy_writer, reward_quote_writer,
    reward_reservation_writer, reward_settlement_writer, reward_ledger_reader;
GRANT SELECT (program,allocation_id,wallet,aspore_raw,intent_id)
    ON reward_routes TO reward_legacy_writer;
GRANT EXECUTE ON FUNCTION lock_reward_pool() TO reward_quote_writer;
GRANT SELECT ON reward_usdt_pool TO reward_quote_writer;
GRANT SELECT (program,allocation_id,quote_id,intent_id,usdt_raw)
    ON reward_routes TO reward_quote_writer;
GRANT SELECT (quote_id,kind,finalized_slot) ON reward_usdt_outcomes TO reward_quote_writer;
GRANT SELECT (quote_id,kind) ON reward_usdt_outcomes TO reward_reservation_writer;
