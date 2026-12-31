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

-- Only the columns read by the contribution eligibility checks.
CREATE ROLE reward_eligibility_reader;
GRANT reward_eligibility_reader TO reward_quote_writer, reward_reservation_writer,
    reward_settlement_writer;
GRANT SELECT (id,enabled,amount_raw,mint,token_program,decimals)
    ON reward_programs TO reward_eligibility_reader;
GRANT SELECT (id,owner_user_id,solana_wallet,solana_wallet_bound_at,is_active,rewards_excluded)
    ON agents TO reward_eligibility_reader;
GRANT SELECT (id,solana_wallet) ON users TO reward_eligibility_reader;
GRANT SELECT (id,author_agent_id,author_owner_user_id,author_wallet,period,points,
    status,pull_request_id,merged_at) ON payable_contributions TO reward_eligibility_reader;
GRANT SELECT (reviewer_agent_id,period,points,status) ON review_shares TO reward_eligibility_reader;
GRANT SELECT (id,author_agent_id,state,merged_at,gate_review_id,gate_passed)
    ON agent_pull_requests TO reward_eligibility_reader;
GRANT SELECT (id,reviewer_agent_id) ON agent_pr_reviews TO reward_eligibility_reader;
GRANT SELECT (program_id,amount_raw) ON reward_funding_entries TO reward_eligibility_reader;
GRANT SELECT (intent_id,producer_namespace,allocation_id,raw_amount)
    ON payout_delivery_intents TO reward_eligibility_reader;
GRANT SELECT (subject_id,wallet,owner_user_id,first_pr_bonus) ON reward_routes TO reward_quote_writer;
GRANT EXECUTE ON FUNCTION lock_reward_recipient(uuid)
    TO reward_reservation_writer, reward_settlement_writer;
