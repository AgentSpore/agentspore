# Operator commands of the settlement pilot

2026-12-25 · Synthetic pilot only · [Accounting and attempts](reward-accounting.md) · [Offline signer](../../ops/payout-signer/USDT.md)

`app.cli.reward_settlement` calls the settlement service and writes the files
the offline signer checks. Each call reads one JSON object from standard input
(at most 8192 bytes) and prints one verdict.

```sh
python -m app.cli.reward_settlement COMMAND [DIR] < input.json
```

| Command | Input fields | Success | Effect |
|---|---|---|---|
| `terms DIR` | `quote_id` | `ready` | Writes `reservation.json` for a person to approve |
| `prepare DIR` | `quote_id`, `worker_id`, `expected_usdt_raw` | `ready` | Opens an attempt and writes its files |
| `evidence DIR` | as `prepare` | `ready` | Replaces `evidence.json` for the stored request |
| `dispatch DIR` | `expected_usdt_raw` | `submitted` | Sends `envelope.json` for `request.json` |
| `revoke DIR` | `{}` | `revoked` | Forbids the unsent attempt of `request.json` |
| `reconcile` | `quote_id` | `settled` | Records the finalized outcome |
| `expire` | `quote_id`, `expected_usdt_raw` | `expired` | Closes an attempt that can no longer land |

Exit code 0 means the success word of that command. Any other word exits 1,
`pending` included.

`prepare` and `dispatch` answer `disabled` unless the server enables them. The
other commands keep working, so stopping the pilot does not block revocation or
reconciliation.

One command can run these steps on the backend host: see [the pilot command](../../ops/payout-orchestrator/PILOT.md).

## The directory

`DIR` is an absolute path without symbolic links, owned by the current user,
with mode 700. Files get mode 600. `request.json` is never overwritten, so use
a new directory for every attempt.

## One attempt

The signer accepts evidence for 30 seconds, and a blockhash lives for one or two
minutes. Have each command ready before you start.

1. `terms DIR`, then approve `reservation.json` with
   `payout_signer.term_approvals`. The approval lasts 24 hours.
2. `prepare DIR`.
3. Verify with `payout_signer.verified` and sign `request.json`.
4. Copy the signed envelope to `DIR/envelope.json` and run `dispatch DIR`.
5. Run `reconcile` until it answers `settled` or `failed`. Any other answer is
   explained below. Never pay by hand: after `failed` or `expired` the next
   attempt pays the reward, and a manual transfer would pay it twice.

The approval belongs to the reward, not to the directory. For a later attempt
within the 24 hours, skip step 1 and run `prepare` on a new directory. After
that, approve the same reservation again.

If the 30 seconds pass, run `evidence DIR`. If `prepare` stopped after it wrote
`request.json`, the attempt is open: run `evidence DIR` or `revoke DIR`. If it
stopped before that, wait and run `expire`.

## Refusals

| Verdict | Next step |
|---|---|
| `reconcile_required` | The send right may be taken. Run `reconcile`. |
| `not_sent` | The newest attempt has not been sent. Repeat `dispatch` before its deadline, otherwise `expire` it. |
| `not_finalized` | Repeat `reconcile`. If this lasts ten minutes past the deadline, run `expire`. |
| `absent` | The reward has no attempt. |
| `storage_error`, `internal_error` | The result is unknown. Repeat the command. |
| `request_exists` | Use a new directory, or run `evidence` for the stored request. |
| `reservation_mismatch` | The directory belongs to another reward. Use a new one. |
| `binding_mismatch` | `binding.json` does not match the request. `revoke` the attempt, then `expire` it. |
| `rpc_unverified` | Run `evidence` again. If it repeats, check the network configuration and the node. |
| `unsafe_directory` | Fix the path, the owner or the mode. |
| `prior_unresolved` | The previous attempt has no failed or expired outcome. Stop. |
| `expired` | Too few blocks are left. `expire` the attempt, then `prepare` again. |

Other words come from the [attempt rules](reward-accounting.md).

## What the evidence does not prove

The request and its evidence come from the same source. The evidence catches a
stale or inconsistent ledger, not a compromised backend. The independent
protections of the signer are the terms a person approved, the 660 seconds it
waits by its own clock before another attempt, its spending limits and its own
ledger.
