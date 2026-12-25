# Operator commands of the settlement pilot

2026-12-25 · Synthetic pilot only · [Accounting and attempts](reward-accounting.md) · [Offline signer](../../ops/payout-signer/USDT.md)

`app.cli.reward_settlement` sends and closes the attempts of the settlement
service. Each call reads one JSON object from standard input
(at most 8192 bytes) and prints one verdict.

```sh
python -m app.cli.reward_settlement COMMAND [DIR] < input.json
```

| Command | Input fields | Success | Effect |
|---|---|---|---|
| `dispatch DIR` | `expected_usdt_raw` | `submitted` | Sends `envelope.json` for `request.json` |
| `revoke DIR` | `{}` | `revoked` | Forbids the unsent attempt of `request.json` |
| `reconcile` | `quote_id` | `settled` | Records the finalized outcome |
| `expire` | `quote_id`, `expected_usdt_raw` | `expired` | Closes an attempt that can no longer land |

Exit code 0 means the success word of that command. Any other word exits 1,
`pending` included.

`dispatch` answers `disabled` unless the server enables it. The other commands
keep working, so stopping the pilot does not block revocation or
reconciliation.

## The directory

`DIR` is an absolute path without symbolic links, owned by the current user,
with mode 700. The commands read `request.json`, the exact request of the open
attempt, and `envelope.json`, the signed envelope. Use a new directory for every
attempt.

Sign `request.json` within its deadline, store the envelope, run `dispatch DIR`,
then run `reconcile` until it answers `settled` or `failed`. Any other answer is
explained below. Never pay by hand: after `failed` or `expired` the next attempt
pays the reward, and a manual transfer would pay it twice.

## Refusals

| Verdict | Next step |
|---|---|
| `reconcile_required` | The send right may be taken. Run `reconcile`. |
| `not_sent` | The newest attempt has not been sent. Repeat `dispatch` before its deadline, otherwise `expire` it. |
| `not_finalized` | Repeat `reconcile`. If this lasts ten minutes past the deadline, run `expire`. |
| `absent` | The reward has no attempt. |
| `storage_error`, `internal_error` | The result is unknown. Repeat the command. |
| `unsafe_directory` | Fix the path, the owner or the mode. |

Other words come from the [attempt rules](reward-accounting.md).
