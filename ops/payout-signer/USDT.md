# Verify a Solana USDT reward offline

2026-12-23 · [Signer configuration](README.md) · Synthetic pilot only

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

## Approve or revoke

Collect EVIDENCE from trusted sources at one cutoff. Neither command can
authenticate those sources or query the network. The worker must have no
write access. Use integer UTC seconds and decimal strings for token amounts.

| Fields | Check |
|---|---|
| quote_id, wallet, usdt_raw | The reservation is included in the outstanding total |
| intent_id, worker_id, epoch, payer | Active lease and the funded signer |
| status, request_sha256 | Review queue status review and SHA-256 of the entire request |
| checked_at, lease_expires_at, height | Observation time, lease expiry and current finalized block height, more than 75 blocks below the limit |
| result, paid_raw, reserved_raw, available_raw, expected_usdt_raw, treasury_usdt_raw | Result matched. Treasury equals available plus reserved. Cumulative funding also includes finalized payments. See [accounting](../../backend/docs/reward-accounting.md) |

A balance verdict alone cannot prove individual membership or lease ownership.
If any evidence is missing, stop.

```sh
python -m payout_signer.verified "$APPROVAL_DIR" "$RESERVATION" "$BINDING" "$REQUEST" "$EVIDENCE"
```

Only verified_approval permits signing. Approval ends at lease expiry or
30 seconds from observation, whichever comes first. Recheck height before
any later action. A quote and request are bound one to one, including after
revocation. The decision does not release a queue hold or transmit funds.

On failure pause signing and reconcile prior decisions. Keep interrupted
temporary files and markers. A fresh verification can retry the identical
request. Never delete a binding to retry a changed request. Revoke a
fingerprint permanently with the following command.

```sh
python -m payout_signer.approvals revoke "$APPROVAL_DIR" "$DIGEST"
```

## When a bound request expires unsigned

A recompiled request has a new blockhash, so the quote refuses it. The
reservation is permanent and allows no second quote for the allocation.
This pilot has no recovery command. Revoke the fingerprint, keep the hold
and record the reward as unpaid. Never edit the ledger or a binding: a
transfer that landed unnoticed would then be paid twice.
