# Verify a Solana USDT reward offline

2026-12-25 · [Signer configuration](README.md) · Synthetic pilot only

The tool does not enforce the pilot limit. With a funded key and a current
blockhash its output is a valid mainnet transfer. Rehearse with an unfunded
throwaway key.

Use a separate operator identity. The signer may read the decision directory
but must never write it. Set the operator-owned directory to mode 2750 with
an inherited signer group. Protect its parents from writes by the worker.
Keep its contents across retries and restarts. Synchronize clocks.

## Compare the request

The operator must collect independent records. Never create the reservation
or binding by copying the signing request. Supply one private JSON object per
file. Keep the files outside directories writable by the worker.

| File | Required fields |
|---|---|
| RESERVATION | Frozen quote_id, wallet and positive usdt_raw string in millionths |
| BINDING | Same quote_id, intent_id, worker_id, positive integer epoch, recent_blockhash, last_valid_block_height as a string, payer, asset set to usdt-solana and boolean creates_ata |
| REQUEST | Exact bytes of the staged request from the isolated review queue |

Use canonical lowercase UUIDs. The tool derives both accounts from the
wallets and reconstructs the exact transfer before comparing the bytes.

```sh
python -m payout_signer.terms "$RESERVATION" "$BINDING" "$REQUEST"
```

Only terms_match with the expected request fingerprint permits further
review. This command grants no signing authority.

## Approve the terms once

A person approves one reward: the quote, the wallet and the amount. Run this
with the same independent RESERVATION.

```sh
python -m payout_signer.term_approvals approve "$APPROVAL_DIR" "$RESERVATION"
```

The approval lasts 24 hours. Repeat the same terms to extend it. A quote never
accepts a different wallet or amount. To stop all signing for a quote, run the
command below. It is permanent and acts at once, even on a verified request.

```sh
python -m payout_signer.term_approvals revoke "$APPROVAL_DIR" "$QUOTE_ID"
```

## Verify each attempt

Each attempt has a number, the epoch in BINDING. Collect EVIDENCE from trusted
sources at one cutoff. The tool cannot authenticate EVIDENCE or query the
network. False evidence passes these checks. The worker must have no write
access. Use integer UTC seconds and decimal strings for token amounts.

| Fields | Check |
|---|---|
| quote_id, wallet, usdt_raw | The reservation is included in the outstanding total |
| intent_id, worker_id, epoch, payer | Active lease and the funded signer |
| status, request_sha256 | Review queue status review and SHA-256 of the entire request |
| checked_at, lease_expires_at, height | Observation time, lease expiry and current finalized block height, more than 75 blocks below the limit |
| prior_outcome | null for epoch 1. For a later epoch, failed or expired: how the previous attempt ended. Never settled |
| result, paid_raw, reserved_raw, available_raw, expected_usdt_raw, treasury_usdt_raw | Result matched. Treasury equals available plus reserved. Cumulative funding also includes finalized payments. See [accounting](../../backend/docs/reward-accounting.md) |

A balance verdict alone cannot prove individual membership or lease ownership.
If any evidence is missing, stop.

```sh
python -m payout_signer.verified "$APPROVAL_DIR" "$RESERVATION" "$BINDING" "$REQUEST" "$EVIDENCE"
```

Only verified_approval permits signing. It ends 30 seconds from observation, at
lease expiry or when the terms expire, whichever comes first. Recheck height
before any later action. The decision does not release a queue hold or
transmit funds.

On failure pause signing and reconcile prior decisions. Keep interrupted
temporary files and markers. A fresh verification can retry the identical
request. To reject one request permanently, revoke its fingerprint.

```sh
python -m payout_signer.approvals revoke "$APPROVAL_DIR" "$DIGEST"
```

## Reissue after an attempt failed or expired

First close the previous attempt as failed or expired, whether it was signed or
not. Then compile a new request with the next epoch. The terms approval still
applies while it is live. Verification requires all of the following:

- the epoch is higher than every bound epoch of the quote;
- the finalized height is above the block height limit of every earlier bound
  attempt;
- at least 660 seconds have passed, by the signer host clock, since each
  earlier attempt was first verified;
- prior_outcome is failed or expired.

Every new signature counts in full toward the 24-hour signer limits, even if the
earlier transfer never landed. If signing returns limit_exceeded after
verified_approval, wait for the window to pass. Leave room for reissues when
setting the limits.

Epochs may be skipped. One epoch accepts one request. A directory with an older
binding without an epoch refuses that quote. Never edit or delete the ledger, a
binding or a terms file: a transfer that landed unnoticed could be paid twice.
