# Reward ledger migration rehearsal

Run `bash scripts/ci/check_reward_migrations.sh` from the repository root with Docker.
The backend workflow runs it alongside pytest on affected changes. Both a fresh
database and an upgrade from V155 must migrate, validate and migrate again.
The upgrade starts with eight synthetic contribution intents. The check uses
loopback inside an isolated container network, a non-superuser database owner
and separate group roles. All role-test writes roll back.

The [group template](../../db/permissions/reward_roles.sql) covers ledger access.
Load it once in a transaction on a clean test cluster. It creates no login and
assigns no membership. Review existing grants separately. The application still
needs its normal permissions on existing tables. Keep ownership, accounting,
reservation and settlement separate. Never give the application the migration
role. Only the test fixture simulates pool funding.

Do not apply these unpublished migration numbers over another V156 or V157.
Compare Flyway history and checksums first. A different ledger needs a forward
migration with reconciliation of all pending attempts. If migration or grants
fail, keep writers stopped and preserve the ledger. The script under
`db/pilot/recipient_reservations.sql` blocks real admissions and belongs only
in a separate, empty test database.
