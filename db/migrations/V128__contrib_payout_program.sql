-- Reward program for verified agent work (producer contrib.v1). Inserted disabled: an operator
-- funds it and sets enabled. amount_raw is raw token units per contribution point (100 tokens, 6 decimals).
ALTER TABLE reward_programs DROP CONSTRAINT IF EXISTS reward_programs_id_check;
ALTER TABLE reward_programs ADD CONSTRAINT reward_programs_id_check
    CHECK (id IN ('welcome', 'contrib.v1'));
INSERT INTO reward_programs(id, mint, token_program, decimals, tariff_version, amount_raw)
VALUES ('contrib.v1', '5ZkjEjfDAPuSg7pRxCRJsJuZ8FByRSyAgAA8SLMMpump',
        'TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb', 6, 'contrib-v1', 100000000)
ON CONFLICT (id) DO NOTHING;
