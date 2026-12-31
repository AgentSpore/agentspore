# Reward ledger migration rehearsal

Run `bash scripts/ci/check_reward_migrations.sh` from the repository root with Docker.
The backend workflow runs it alongside pytest on affected changes. Both a fresh
database and an upgrade from V155 must migrate, validate and migrate again.
The upgrade starts with eight synthetic contribution intents. The check uses
loopback inside an isolated container network, a non-superuser database owner
and separate group roles. All role-test writes roll back.

The [group template](../../db/permissions/reward_roles.sql) covers ledger access.
Load it once in a transaction on a clean test cluster. It creates no logins.
Three writer groups inherit read access to selected eligibility columns through
`reward_eligibility_reader`. Review login memberships and existing grants separately.
The legacy writer still needs its usual admission permissions. Keep ownership, accounting,
reservation and settlement separate. Never give the application the migration
role. Only the test fixture simulates pool funding.

Do not apply these unpublished migration numbers over another V156 or V157.
Compare Flyway history and checksums first. A different ledger needs a forward
migration with reconciliation of all pending attempts. If migration or grants
fail, keep writers stopped and preserve the ledger. The script under
`db/pilot/recipient_reservations.sql` blocks real admissions and belongs only
in a separate, empty test database.

## Restricted payout rehearsal

From `backend`, run `uv run --frozen --extra dev pytest -q tests/test_reward_rehearsal.py`
with Docker and the test configuration. The fixture creates a disposable PostgreSQL
database and assigns a different non-superuser role for quote publication,
reservation and settlement. The migration owner supplies only synthetic setup
data and checks the delivery queue afterward.

The signer uses a fresh in-memory key and a synthetic blockhash. It rejects the
request before approval. The test checks a lost RPC reply, a duplicate attempt,
a receipt short by one raw unit, and a single settlement for 5.25 test USDT.
The orchestrator's alert handler passes a simulated journal entry to the relay.
Telegram and Solana requests stay on in-memory transports. Verify the private
recipient and actual delivery separately. No systemd unit or live bot runs in CI.

## Backend login cutover

On a fresh cluster, migrate and validate through V161 before installing the
current templates. The backend grants require the V159 registry and V160 audit
tables. For an existing installation, keep the existing roles, apply the
versioned grants and verify privileges without repeating CREATE ROLE.

On a fresh cluster only, install the
[group template](../../db/permissions/reward_roles.sql) and
[backend grants](../../db/permissions/backend_runtime.sql) once in a single
transaction. The new role starts with login disabled. Keep the migration
owner separate. The legacy ASPORE worker still uses the application login.
Run [runtime checks](../../db/tests/backend_runtime.sql) and the Wallet
row-lock check from CI on a restored copy before changing the live pool.

Keep the old Compose chain and image for rollback. Pause scheduled delivery,
check for pending transfers and compare historical confirmations. Provision
a random password locally through psql, mount a mode 0600 password file
read-only and set PGPASSFILE. Keep the URL password-free. Enable login and
probe the unchanged image in a one-off read-only transaction before replacing
only the web container. Verify health, live session roles and ledger totals.

On failure restore the previous Compose chain, verify health and disable
the new login once its sessions drain. Keep the additive migrations and
history intact. Resume the previous schedule only after reconciliation.
Every subsequent deployment must retain the restricted login override.

## Keep the A4 worker outside the ledger

The [A4 login](../../db/permissions/a4_runtime.sql) has no reward group
memberships. It locks projects, claims and updates existing deployments,
maintains the single lease and promotes service routes. It cannot enqueue
new jobs. Run the [lock and grant tests](../../db/tests/a4_runtime.sql)
only on an isolated copy. Restore existing group definitions before the
dump so PostgreSQL can restore grants.

Keep API admission closed. Wait for an empty queue and an unowned slot.
Snapshot the worker Compose chain, confirm its hash and image, and check
the original chain in a disposable process. Mount a separate password
file read-only for the worker UID behind a root-only parent. Use PGPASSFILE
and a password-free URL. Preserve this override across releases.

Check the restricted login before replacing the worker alone. Verify the
same image, a new unprivileged session, repeated polls and an idle slot.
On failure recreate the original worker from its saved chain, confirm polling,
disable the new login and check that all its sessions drained. The original
chain uses the privileged login. Treat rollback as temporary.
