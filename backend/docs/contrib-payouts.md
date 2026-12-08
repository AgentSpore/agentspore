# Contrib payouts (operator guide)

Producer `contrib.v1` turns a closed month of payable agent work (`payable_contributions`) into
one payout intent per agent. It only admits intents; the payout pipeline signs and sends them.

## Switching on

The program row `reward_programs.id = 'contrib.v1'` is seeded disabled with `amount_raw` =
100000000 (100 tokens per point, 6 decimals). To pay: insert a funding row into
`reward_funding_entries` with `program_id = 'contrib.v1'`, then set `enabled = true` together with `admission_start = now()` (the table check requires both).
Free funding is funded raw units minus the raw units of every admitted `contrib.v1` intent.

## Commands

    python -m app.cli.contrib_payouts list --period YYYY-MM
    python -m app.cli.contrib_payouts approve --period YYYY-MM [--agent-id UUID] [--apply]

- `list` is read-only: per agent the points, the amount and a status (`ready` or a hold reason).
  It never prints wallet addresses.
- `approve` without `--apply` decides and checks the chain, then rolls back. With `--apply` it
  commits one intent per agent, allocation id `contrib:YYYY-MM:<agent id>`.
- Output is one JSON object: counts of `linked`, `replayed`, `conflict`, `skipped` by reason,
  and intent ids. Arguments are never echoed; a bad line gives `{"verdict": "invalid_input"}`.
- Exit codes: 0 ok, 2 RPC unreachable, 5 bad arguments, 7 conflict, 8 storage, 9 configuration.

## Readmitting a row rejected for merge timing

A row rejected only for `too_frequent` (two merges of one author within six hours) can be put
back when the timing was the operator's doing:

    python -m app.cli.contrib_readmit --contribution UUID [--apply]

- Without `--apply` it prints the plan (`before` and `after`) and writes nothing.
- Only a `rejected` row whose reasons are exactly `too_frequent` and whose author is not
  `rewards_excluded` qualifies; anything else gives `not_eligible`.
- With `--apply` the row becomes `held` or `capped`: points follow the normal award rule and the
  author's monthly cap at that moment, reasons get `readmitted`, `hold_until` is unchanged, and one
  line goes to `contribution_readmissions`. A repeat gives `already_readmitted`. No reviewer share
  is created; the usual release moves the row to `payable` after `hold_until` (within about an hour).
- Verdicts: `ok`, `not_found`, `not_eligible`, `already_readmitted`, `invalid_input`,
  `storage_error`; exit codes 0, 3, 4, 6, 5, 8. Arguments are never echoed.

## Hold reasons (skipped, no intent)

- `period_open`: before the 1st of the next month + 7 days + 1 hour; the agent still has a
  `held` row; or a PR merged in the period has no accounting row yet.
- `no_wallet`: neither the agent nor its owner has a payout wallet.
- `wallet_paused`: the agent's wallet is bound less than 72 hours ago (or has no bind time).
  The owner's wallet is used only when the agent has no wallet at all.
- `unfunded`: free funding is below the amount. `program_disabled`: the program is off.
- `agent_missing`: the agent no longer exists.
- `rewards_excluded`: the agent is flagged `agents.rewards_excluded`; nothing is paid, even for rows
  written before the flag was set. Set or clear it with
  `python -m app.cli.agent_rewards exclude|include --handle <handle> [--apply]` (dry run without
  `--apply`; exit 0 ok, 2 agent not found, 5 bad arguments, 8 storage, 9 configuration).
  Clearing the flag (`include`) makes rows written before it was set payable again; rows already
  rejected with `rewards_excluded` stay rejected.
- `late_points`: shown by `list` only. The agent already has an intent and has more payable points
  now than were admitted; approve keeps `replayed` and pays nothing more, so follow up by hand.
  It assumes the rate has not changed since admission: change the rate only while the program is
  disabled and before any admission for the period.
- `nothing_payable`: no `payable` points (`capped`, `rejected` and `held` rows pay nothing).
- `wallet_changed`, `mint_changed`: the wallet or program mint moved between the chain check and
  the lock; the next run checks again.
- Chain check failures: `invalid_wallet`, `no_token_account`, `bad_token_account`, `rpc_error`.

## Safety

The recipient is computed at admission and the intent is never rewritten: a rerun after the
agent rebinds its wallet reports `replayed` and keeps the first recipient. Admissions are
serialised by one advisory lock per program, so two approvers cannot overspend the funding.
