#!/usr/bin/env bash
# Disposable, loopback-only PostgreSQL. No host database or signer configuration.
set -euo pipefail
cd "$(dirname "$0")/../.."
cid=$(docker run --rm -d --network none -e POSTGRES_HOST_AUTH_METHOD=trust postgres:16-alpine)
trap 'docker rm -f "$cid" >/dev/null' EXIT
baseline=$(mktemp -d "$PWD/.flyway-test.XXXXXXXX")
cleanup() {
    docker rm -f "$cid" >/dev/null
    rm -f "$baseline"/*.sql
    rmdir "$baseline"
}
trap cleanup EXIT
chmod 755 "$baseline"
for _ in {1..60}; do
    if docker exec "$cid" pg_isready -h 127.0.0.1 -U postgres >/dev/null; then break; fi
    sleep 0.5
done
sql() { docker exec -i "$cid" psql -X -v ON_ERROR_STOP=1 -U postgres -d "$db" -qAt "$@"; }
flyway() {
    docker run --rm --network "container:$cid" -v "$migrations:/flyway/sql:ro" \
        flyway/flyway:10 -url="jdbc:postgresql://127.0.0.1/$db" -user=migrator \
        -postgresql.transactional.lock=false -connectRetries=2 "$@"
}
db=postgres
sql -c 'CREATE ROLE migrator LOGIN NOSUPERUSER;'
for file in db/migrations/*.sql; do
    case "${file##*/}" in
        R__reward_ledger.sql|R__recipient_revocation.sql) continue ;;
        V[0-9]*) version=${file##*/V}; if (( ${version%%__*} > 155 )); then continue; fi ;;
    esac
    cp "$file" "$baseline/"
done
for db in fresh upgrade; do
    docker exec "$cid" createdb -U postgres -O migrator "$db"
    expected=0
    if [[ $db == upgrade ]]; then
        migrations=$baseline
        flyway migrate
        sql <<'SQL'
INSERT INTO payout_delivery_intents(producer_namespace,allocation_id,genesis_hash,mint,source,
    destination,authority,fee_payer,recipient,program,decimals,raw_amount)
SELECT 'contrib.v1','test-'||i, repeat('1',32),repeat('2',32),repeat('3',32),repeat('4',32),
    repeat('5',32),repeat('6',32),repeat('7',32),'TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb',
    6,'1' FROM generate_series(1,8) i;
SQL
        expected=8
    fi
    migrations=$PWD/db/migrations
    flyway migrate
    flyway validate
    flyway migrate
    [[ $(sql -c "SELECT count(DISTINCT intent_id) FROM reward_routes") == "$expected" ]]
    { echo 'BEGIN;'; cat db/permissions/reward_roles.sql db/tests/reward_roles.sql; } | sql
    if [[ $db == upgrade ]]; then
        { echo "BEGIN;"; cat db/permissions/reward_roles.sql db/permissions/backend_runtime.sql; echo "COMMIT;"; } | sql
        sql < db/tests/backend_runtime.sql
        { echo "BEGIN;"; cat db/permissions/a4_runtime.sql; echo "COMMIT;"; } | sql
        sql < db/tests/a4_runtime.sql
        sql -c "BEGIN; SET LOCAL ROLE agentspore_backend; SELECT id FROM sandbox_agents LIMIT 1 FOR NO KEY UPDATE; ROLLBACK;"
    fi
    echo "$db: $expected historical intents, role checks passed"
done

# The backend role already exists on upgrades. It must not need a second CREATE ROLE.
db=private_upgrade
docker exec "$cid" createdb -U postgres -O migrator "$db"
flyway -target=158 migrate
flyway migrate
sql <<'SQL'
BEGIN;
SET LOCAL ROLE agentspore_backend;
SELECT project_repo_aliases('Closed Demo', NULL);
SELECT id FROM private_projects LIMIT 1 FOR UPDATE;
SELECT id FROM private_project_invitations LIMIT 1 FOR UPDATE;
DO $$
BEGIN
    IF has_column_privilege('private_projects','owner_id','UPDATE')
       OR has_column_privilege('private_project_invitations','user_id','UPDATE')
       OR NOT has_column_privilege('private_project_invitations','accepted_at','UPDATE')
       OR NOT has_column_privilege('private_project_invitations','revoked_at','UPDATE') THEN
        RAISE EXCEPTION 'Invalid private upgrade permissions';
    END IF;
END $$;
ROLLBACK;
SQL
echo "private_upgrade: existing backend role verified"
