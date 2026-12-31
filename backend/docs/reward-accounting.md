# Check Solana USDT backing and issue reward offers

2026-12-25 · Private pilot · [Monthly payouts](contrib-payouts.md)

Use an isolated database after the [migration rehearsal](reward-migrations.md).
Keep public reward flags off. This command never signs, transfers, funds the
pool or releases ASPORE.

## Trust boundary

Use a separate process with its own payout network configuration. The source
must be the dedicated classic SPL USDT associated token account of the
configured signer on Solana mainnet. Do not repoint the ASPORE worker.
Use a trusted RPC independent of the accounting statement. No signing key
is needed. Never accept input from a public endpoint, agent or profile.

The command computes both amounts by the [USDT amount](contrib-usdt-choice.md#usdt-amount) rules.
The external funding statement must cover cumulative funding of the dedicated account at
the same cutoff. Do not derive it from either the database or the RPC.

## Run from backend

Supply one private JSON document on stdin (4096 bytes maximum). Keep input
out of shell history, process arguments and logs.

| Invocation | Input | Success |
|---|---|---|
| `python -m app.cli.reward_accounting` | Only `expected_usdt_raw` as a canonical unsigned decimal string | `matched` for the balance snapshot |
| Same command | `agent_id`, `period` (`YYYY-MM`) and positive `expected_usdt_raw` | `ready` after trial issuance and rollback |
| Add `--apply` | Same document with agent and month | `issued` after commit |

Only monthly contribution rewards get an offer. The welcome reward stays in ASPORE.
`ready` and `issued` also print `quote_id`, `usdt_raw`, `aspore_raw`, `points` and `expires_at`
(UTC Unix seconds), never the wallet. A `ready` quote ID is discarded with the trial.
An offer lives 24 hours. After an unclear commit run the same document again: `active` means an
offer is open (the agent sees it in its quote list), `already_admitted` that the month is taken.
If the points or wallet change after issue, or a cap no longer covers the amount, the offer
cannot be selected, and a new one is possible only after `expires_at`.

A finalized RPC slot must have a block time within the previous 90 seconds
according to PostgreSQL. Free units plus outstanding reservations must equal
the finalized balance. Adding settled units must give cumulative funding. An offer never holds funds. Selection separately checks available funds under lock.

On any nonzero exit, stop and check the statement, configuration, RPC
freshness, eligibility and existing holds. Never adjust balances solely to
silence a mismatch. A matching snapshot does not authorize a transfer.
A transfer without a verified receipt causes a mismatch: reconcile it before issuing more offers.
Never refund the original ASPORE hold.

## Refusals

| Verdict | Next step |
|---|---|
| `invalid_input` | Correct the document. Nothing was read or written. |
| `configuration_error` | Check the settings and the network configuration file. |
| `unverified` | The RPC did not prove the account, its slot is stale, or the three totals differ. Check each before retrying. |
| `unavailable` | Free units do not cover the offer, or the agent cannot select it. Nothing was issued. |
| `storage_error` | The commit may be unknown. After `--apply`, run the same document again. |
| `period_open`, `wallet_paused`, `no_wallet`, `nothing_payable`, `rewards_excluded`, `agent_missing`, `agent_inactive`, `program_disabled` | Nothing is due to the agent now. |
| `before_first_period` | The month is paid in ASPORE only. |
| `recipient_cap`, `month_cap` | The recipient or the month has no USDT left for this amount. |
| `active`, `already_admitted` | An offer is already open, or the month is already paid or reserved. |
| Any other | See [issuing monthly offers](contrib-usdt-choice.md#issuing-monthly-offers-in-isolated-tests). |

## Verification

Run `python -m pytest -q tests/test_reward_accounting.py` with the backend test dependencies
and Docker. Tests use disposable PostgreSQL and synthetic RPC responses. No funded wallet is required.

## Rehearse the handoff

Run `python -m pytest -q tests/test_reward_review_flow.py` from backend in
a full checkout. The tests use the repository's [queue](../../ops/payout-orchestrator/REVIEW.md)
and [offline approval](../../ops/payout-signer/USDT.md) modules. They inject an
ephemeral payer, simulated finalized RPC responses and a synthetic review
lease. No key files, funded accounts or live network are needed.

The internal `compile_review` function takes a trusted review context. The
private intent ID is the original quote UUID. The function checks the stored
USDT choice signature again and requires a fresh funding match. It produces
one unsigned classic SPL transfer for an existing associated token account.
Before compilation, the recipient account must be initialized and match
the wallet, mint and token program. The blockhash must be valid and height
at least 60 blocks below the limit. The finalized reads use the treasury slot as a lower bound.

| Refusal | Next step |
|---|---|
| `invalid_request` | Correct the context, the expected total or the network configuration. |
| `not_reserved` | The agent has not selected USDT for this quote. |
| `invalid_proof` | The stored signature does not verify. Stop and investigate the ledger. |
| `recipient_not_ready` | The account is missing, frozen or owned by another wallet. The agent can create a missing one. Only the token issuer can unfreeze it. |
| `rpc_unverified` | The treasury or a finalized reply failed a check. See `unverified` above, then retry. |
| `expired` | Use a new blockhash and block limit. |
| `unverified` | The totals differ or the balance is stale. |

Keep the draft private. It grants no lease and does not enqueue a payment.
An offline signature proves neither dispatch nor settlement.

## Private settlement pilot

Install the complete pilot SQL on a fresh isolated database. Keep the ASPORE
worker separate. Use only a synthetic signer and an in-memory RPC in tests. [Operator commands](reward-settlement.md) run these steps.

A reward has numbered attempts, and only one can be open. `prepare` takes a
fresh blockhash, builds the transfer, records the attempt and returns the request
with a 90 second deadline. The block limit usually ends the attempt sooner: the
signer needs more than 75 blocks left and `dispatch` more than 60. `revoke`
forbids an unsent attempt for good.
`dispatch` takes the operator-approved request and signed envelope, rebuilds the
transfer with no transaction open, then claims the only send right of that attempt. A
committed claim is permanent even after a crash. The same signed bytes are resent
every 2 seconds until the node shows the signature, the block limit passes or 90
seconds are over. After a claim the result is `submitted` or `pending`. Any other
result names why this call sent nothing. `already_dispatched` calls for reconciliation.
`ledger_unavailable` after `dispatch` leaves the claim unknown: another call
reporting `already_dispatched` means it may have been sent. Reconcile, and never
pay by hand.

A send reply does not close the hold. `reconcile` reads the finalized transaction
of the newest attempt on the pinned network, if it was sent. A receipt with the signed bytes,
both SPL accounts and exact deltas records `settled`. The same bytes with a
transaction error record `failed`. A receipt slot above the finalized slot, or
anything else, records nothing. The route stays, so no second award is possible.
No transfer bytes are stored.

## Reissue an attempt

A new attempt needs a `failed` or `expired` outcome of the previous one. The
database enforces it. `expire` records `expired` only when all of these hold:

1. Ten minutes have passed since the attempt deadline by the database clock.
2. The finalized block height is above the block limit of the attempt.
3. For a sent attempt, a history search for its signature finds nothing.
4. The treasury balance still matches the ledger and the cumulative funding.

The first check holds even if the node reports a wrong height. The later reads
must be no older than the slot of the height. The treasury check also covers a
signed file that was sent outside the service. It cannot see one that an
unrecorded deposit of the same amount hides, so record every deposit first.

| Refusal | Next step |
|---|---|
| `attempt_open` | Dispatch the open attempt, or `expire` it after its block limit. |
| `not_expired` | Wait for ten minutes after the deadline and for the block limit to pass. |
| `signature_found` | The transfer is on chain. Run `reconcile`. |
| `unverified` | The totals differ. Reconcile every sent transfer before retrying. |
| `rpc_unverified` | A reply was missing, malformed or lagging. Retry. |
| `attempt_changed` | The attempt was sent meanwhile. Run `reconcile`. |

No live worker or production database permissions are installed by this pilot.
