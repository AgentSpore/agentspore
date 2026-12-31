# payout-signer

Standalone host-side signer for the external-signature payout flow. It turns a
backend signing request (`prepare-message --output`) into the signed envelope that
`prepare-commit` accepts, under hard limits. It has no network access and the
signing key never enters the internet-facing backend container.

## Native SOL

Set `asset = "sol"`, `decimals = 9` and
`mint = "So11111111111111111111111111111111111111112"`. The mint identifies
the asset in configuration only. A native payout uses one System Program
transfer in a legacy message. The signer is both source and fee payer.
The destination is the recipient wallet. There is no token instruction or ATA
creation. The signing request must identify Solana mainnet.

Keep a dedicated key, ledger and operator-owned `approval_dir` for SOL.
Verify the recipient, lamports and blockhash against independent records
before approving the exact request digest. Every changed request needs
fresh approval. Per-recipient limits count lamports per destination wallet.
Fees are additional and must be budgeted separately. Set
`max_ata_creations_24h = 0` for this profile.

## Threat model

- Backend compromise: the attacker can submit any request file, but the signer
  in token mode signs only one exact `TransferChecked` from its own associated
  account for the configured mint and decimals, and only within the configured
  amount, recipient, total, count and account-creation limits over a rolling 24 hours. Anything else
  is refused. The transfer may be preceded by one associated-token-account
  `CreateIdempotent` paid by the signer; it is signed only if the new account is the
  derived account for the selected token program of an on-curve recipient wallet (not the signer, the mint
  or a program id), the transfer pays exactly that account, and the whole message
  equals the signer's own build byte for byte. The backend produces this shape only with
  its `create_recipient_ata` flag on ([PAYOUT_RECIPIENT_ATA.md](../../docs/PAYOUT_RECIPIENT_ATA.md)).
  The signer does not inspect mint extensions; the backend's pre-send mint check does.
- Host root compromise: the key is readable, so the loss is bounded by the hot
  wallet balance. Keep that balance small.
- The ledger is local state on the host; the signer trusts it. Deleting it resets
  the limits, so it lives in the service-private state directory
  (`StateDirectory=` of the `payout-signer` system user), which other users cannot write.
- The token per-recipient limit is counted per destination token account in both shapes,
  not per owner wallet. A compromised backend can spread the total across many token
  accounts of one owner, so only the per-transfer, total and count limits bound it.

## Backend intent requirements

The signer signs only what it can reproduce itself. A token intent must have
`fee_payer` equal to `authority` equal to the signer's public key, and `source`
equal to the signer's associated token account for the configured mint.
Any other intent is rejected by design.

## Commands

For the isolated USDT rehearsal, [verify the exact request](USDT.md) before signing.

    payout-signer sign --request PATH --output PATH --config PATH
    payout-signer status --config PATH

`sign` prints one JSON verdict and nothing else (no keys, bytes, addresses or
amounts). Exit codes: `signed` 0, `replayed` 10, `paused` 11, `rejected` 12,
`limit_exceeded` 13, `config_error` 14. An authorized replay with the same message
digest returns the identical signed transaction and is not counted twice. The
output file is created exclusively with mode 0600; existing paths and symbolic
links are refused. The ledger row is committed and fsynced before the output is
written; an exclusive file lock serialises concurrent signers.

`status` prints numbers only: usage in the last 24 hours against each limit
(including `ata_creations`), and whether the pause file exists.

## Config (TOML, unknown keys refused)

- `asset` defaults to `token-2022`. The isolated `usdt-solana` pilot requires
  classic SPL Token, the official mainnet USDT mint, six decimals and the
  mainnet genesis hash. Keep the payer, ledger, limits and decision directory
  separate from the ASPORE deployment.
- `approval_dir` is optional for Token-2022 and mandatory for USDT and SOL. This
  absolute directory belongs to a trusted operator. The signer needs read
  access only. The backend must have no write access to it or its parents.
  Missing, revoked, pending and expired decisions prevent USDT signing,
  including replays. An ordinary approval marker cannot authorize USDT.
  A verified decision binds the entire request file for at most 30 seconds.
  Keep operator and signer clocks synchronized. Pausing or revoking a decision
  cannot recall an envelope already delivered.
  Only [`payout_signer.verified`](USDT.md) issues a verified decision.
- Approve or revoke a SOL or Token-2022 request as the operator, with the SHA-256 of
  the request file: `python -m payout_signer.approvals approve|revoke DIR DIGEST`.
  Revocation is final.


- `keypair_credential`: file name inside `$CREDENTIALS_DIRECTORY` holding the
  Solana JSON-array keypair. The key is never read from env or argv.
- `mint`: the only token mint the signer will move.
- `decimals`: the mint's decimals; a different value in a request is rejected.
- `pause_file`: absolute path; if it exists, nothing is signed, including when it
  appears while a signer waits for the ledger lock.
- `ledger_path`: absolute path of the sqlite ledger (created 0600) of issued
  signatures.
- `max_amount_per_transfer`, `max_amount_per_recipient_24h`,
  `max_amount_total_24h`: positive integers in raw base units.
- `max_transfers_24h`, `max_ata_creations_24h`: counts, positive for the first.
  `max_ata_creations_24h = 0` is a kill switch: every create-then-transfer request
  is refused with `limit_exceeded` while the single-instruction shape keeps working.
  The signer cannot see whether the recipient account already exists, so every create-then-transfer
  signature counts as one account creation (pessimistic). Each creation costs the
  wallet about 0.0015 SOL of rent (`getMinimumBalanceForRentExemption(170)`), so the worst-case daily rent spend is the limit
  times that; it must not exceed `max_transfers_24h` (larger values are refused).

## Upgrade notes

`max_ata_creations_24h` is a new required key. A config without it is refused
(`config_error`, exit 14); a config with it is refused by an older signer (unknown
key). Replace the signer and add the key in the same maintenance window, under the
pause file. An existing ledger gets its `creates_ata` column (default 0) on first
open, under the file lock; earlier rows count as non-creations.

## systemd example

The shipped unit is [`payout-signer@.service`](../payout-deploy/payout-signer@.service)
(static `payout-signer` user from sysusers.d, `LoadCredential=`, `PrivateNetwork=yes`,
handoff group); install steps are in [payout-deploy](../payout-deploy/README.md).

Set `ledger_path` and `pause_file` under `/var/lib/payout-signer/` (the
`StateDirectory`) and `keypair_credential = "keypair"`. `PrivateNetwork=yes` is
safe because the signer needs no network.

## Pause and resume

Pause: create the file named by `pause_file`. Resume: delete it. Pausing does not
touch the ledger, and replays are refused while paused.

## Development

    uv sync
    uv run pytest
    uv run ruff check . && uv run ty check src
