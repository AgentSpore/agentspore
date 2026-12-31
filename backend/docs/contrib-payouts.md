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

    python -m app.cli.contrib_readmit --contribution UUID [--apply]

Puts back a row rejected only for `too_frequent` (merges of one author under six hours apart) when
the timing was the operator's doing. Without `--apply` it prints the plan and writes nothing.

- Eligible: `rejected`, reasons exactly `too_frequent`, author not `rewards_excluded`; else
  `not_eligible`. A repeat gives `already_readmitted`.
- Also eligible: `rejected`, reasons exactly `pair_cap`, reviewer agent now `rewards_excluded`
  (a platform agent; its reviews no longer count toward the pair limit). Journal reason
  `platform_reviewer_pair_cap` (migration V137); the too_frequent case keeps `operator_merge_timing`. A pair_cap row with a counted row of the same author merged within 6 hours on either side stays `not_eligible`: the 6-hour spacing still applies.
- `--apply`: status `held` or `capped`, points by the normal award rule and the author's monthly
  cap, reason `readmitted` added, `hold_until` unchanged, one line in `contribution_readmissions`.
  No reviewer share is created.
- Release then makes it `payable` after `hold_until`, 1 hour to about 1 hour 10 minutes after
  readmission (`evaluated_at` plus one hour, release cycle every 600 s).
- A row of an already approved period gives `ok`, but that period's `approve` returns `replayed`
  and `list` shows the late points; no payout is made for them.
- If adding points would change a month reserved in USDT, both preview and apply return
  `reservation_review`. Reconcile the proposed points separately. No row or journal entry changes.
- Exit codes: 0 ok, 3 not found, 4 not eligible, 5 bad arguments, 6 already readmitted,
  7 reservation review, 8 storage.

## Monthly reservations (not enabled)

Apply V156, V157 and the repeatable migrations before starting this backend.
Keep writers stopped until the backfill and role checks finish. ASPORE preflight
requires read access to existing reservations even while USDT selection is off.
Never drop the ledger to disable new offers. See [migration checks](reward-migrations.md).

For an otherwise payable month, a matching wallet and ASPORE amount give `usdt_reserved`.
A changed wallet or amount gives `conflict` (exit 7 on approval). Neither creates a new intent.
Reconcile the reservation before taking further action. A reservation does not prove a transfer.

Offers, the USDT amount, selection and reading: [monthly USDT choice](contrib-usdt-choice.md).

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

## Native SOL rehearsal (D45, V158)

The regular producer and scheduler still use ASPORE. Native SOL intake and
dispatch are available only in the isolated rehearsal. From `backend`, run
`uv run --frozen --extra dev pytest -q tests/test_payout_native_sol.py tests/test_payout_sol_cycle.py tests/test_payout_sol_receipt.py`
with Docker and the test configuration. Never use a treasury key for this test.

- Keep the same contribution allocation ID for both assets. The SOL namespace
  `contrib.sol.v1` shares the unique `contrib.v1` route with ASPORE and USDT.
  V158 installs this fence atomically with the native identity check.
  The monthly ASPORE list reports `sol_admitted` and excludes lamports from ASPORE totals.
- Use positive, integer lamports. The signer pays the network fee separately.
  The native mint is only a storage tag. Neither wrapped SOL nor ATA creation
  is part of a native transfer. See the [signer rules](../../ops/payout-signer/README.md#native-sol).
- A disposable signer approves the exact request digest. A process-local
  LiteSVM executes the signed transaction. The test RPC loses the reply,
  then supplies a synthetic finalized receipt using the observed balance
  changes. Reconciliation must record one confirmation without resending.
- The tests do not establish mainnet finality, price a contribution in SOL,
  or authorize a real payment. The live scheduler excludes SOL. Do not copy
  ASPORE limits or funding entries into a lamport budget.

### Read-only SOL budget preview

From the backend, run `uv run --frozen python -m app.cli.sol_budget` with a
single JSON object on stdin. The command needs read access to migrated tables.
Use an isolated database for rehearsals. Supply a public treasury address only.
Two public RPC operators will see that address. No signature or private key is needed.

```json
{"period":"2026-12","treasury":"<public Solana address>","rate":120000,"monthly_limit":2410000,"transfer_limit":1200000,"fee":5000,"reserve":890880}
```

These example values are for simulation only. All units are integer lamports.
Each eligible agent gets payable points times rate. The monthly cap includes
previously admitted principal and one estimated fee per old and new transfer.
The transfer cap applies to each new reward. Neither cap truncates a reward.
The preview stops above 1,000 candidate agents and reports skipped reasons.

The required balance includes pending principal across months, new rewards,
estimated fees for both and the larger of the reserve and network rent floor.
The snapshot uses read-only repeatable read. An outstanding transfer from
another treasury blocks the calculation. RPC reads happen after the transaction.
Only matching finalized System account observations can produce `covered`.
`empty` means no new or pending obligations. Neither status approves spending.
The operator must recheck the exact message fee, eligibility and limits under
an admission lock before any future live path. No funds are locked here.
