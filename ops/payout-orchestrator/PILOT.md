# One-run USDT pilot

2026-12-25 · [Units and users](../payout-deploy/USDT.md) · [Backend commands](../../backend/docs/reward-settlement.md) · [Offline signer](../payout-signer/USDT.md)

The pilot is not enabled. There is no timer, only a person starts it, and it
has not been run with the real programs on a systemd host. CI only runs the
units with stub programs and checks the directory permissions.

The [database rehearsal](../../backend/docs/reward-migrations.md)
checks the migrated ledger on disposable databases. A successful rehearsal
does not enable the pilot, verify real funding or authorize a transfer.

Evidence lives 30 seconds and a blockhash one or two minutes, so one command
runs every step back to back:

```sh
systemd-run --unit=payout-usdt-orchestrator.service --collect --wait \
/opt/payout-orchestrator/bin/payout-orchestrator pilot \
    /etc/payout-usdt/pilot.toml "$Q" "$EXPECTED_USDT_RAW"
```

The private alert relay requires this exact unit name and journal output.
Direct shell execution loses incident notifications. Verify the relay with a
no-funds check before any separately authorized pilot.

Run it as root on the host of the backend container, one reward per run.
`Q` is the quote id. `EXPECTED_USDT_RAW` is the independent total of your funding records, in
millionths. Type it from those records every time. Never copy it from a backend
answer.

## Before the first run

1. Install the users, directories and units: [payout-deploy](../payout-deploy/USDT.md).
2. Install this program as the [existing units](../payout-deploy/README.md) do,
   under `/opt/payout-orchestrator`.
3. Backend settings: `reward_usdt_dispatch_enabled` must be true, or `prepare`
   and `dispatch` answer `disabled`. `reward_usdt_network_config_path` names the
   network file inside the container: a regular file with mode `0600`, owned by
   the user the backend runs as. The stock compose file sets neither setting.
4. Write `/etc/payout-usdt/pilot.toml`, owned by root with mode `0600`:

```toml
container = "<backend-container>"
worker_id = "<a-uuid-you-choose-once>"
input_dir = "/var/lib/payout-usdt/in"
output_dir = "/var/lib/payout-usdt/out"
pause_path = "/var/lib/payout-usdt/pause"
lock_path = "/var/lib/payout-usdt/pilot.lock"
```

Optional: `container_request_dir`, `container_python`, `step_timeout_seconds`
(60, keep it above the units' 45 seconds), `reconcile_wait_seconds` (180) and
`reconcile_interval_seconds` (5). The paths `in`, `out` and `decisions` are
fixed in the unit files. `dispatch` has its own timeout of 150 seconds.

## Approve the terms

A person approves each reward once. The approval lasts 24 hours. Run as root,
with `C` the container and `Q` the quote id:

```sh
docker exec "$C" mkdir -m 700 "/run/payout/terms-$Q"
echo "{\"quote_id\": \"$Q\"}" | docker exec -i "$C" /app/.venv/bin/python \
    -m app.cli.reward_settlement terms "/run/payout/terms-$Q"
F="/var/lib/payout-usdt/reservation-$Q.json"
install -m 0640 -g payout-usdt-verify /dev/null "$F"
docker exec "$C" cat "/run/payout/terms-$Q/reservation.json" > "$F"
cat "$F"
```

Compare `quote_id`, `wallet` and `usdt_raw` with your own independent record of
who earned what. Only if all three match:

```sh
sudo -u payout-usdt-verify /opt/payout-usdt-signer/bin/python -I -m \
    payout_signer.term_approvals approve /var/lib/payout-usdt/decisions "$F"
```

It must print `terms_approved`. The `decisions` directory has to belong to
`payout-usdt-verify` with mode `2750`: the signer tools refuse a directory that
group or others can write. Then remove `$F` and the container directory.

## Run

Use a session that survives a lost connection, such as `tmux`.

| Step | What happens |
|---|---|
| `start` | Checks arguments, directory modes, pause file and lock, then stops old unit instances |
| `check` | `reconcile`. `settled` ends the run. `absent`, `failed`, `expired` allow an attempt |
| `expire` | Any other word: one `expire`. Only `expired` allows an attempt |
| `prepare`, `copy` | New container directory, `prepare`, four files copied to the host |
| `verify`, `sign` | Two units under two users. The pause file is checked between them |
| `envelope`, `dispatch` | Envelope copied back and sent |
| `reconcile` | Repeats until `settled` or `failed`, or the wait limit |

A refusal before `dispatch` revokes the attempt. After `dispatch` was tried,
whatever it answered, the run only reconciles.

The output is one line, `{"verdict": ..., "step": ...}`. Exit code 0 means
`settled`. Alerts go to standard error. No wallet, amount, bytes or error text
is printed.

## After a run that did not settle

Never pay by hand. This also holds after Ctrl-C, a lost connection or a killed
process: run the same command again. It never opens a second attempt while one
can still be paid.

- After `failed`, wait at least 11 minutes. The verification step does not
  wait, it refuses, and an early run burns an attempt.
- A revoked or unsent attempt answers `not_expired` until ten minutes after its
  deadline.
- A `revoke_failed` alert needs no manual action on the reward: the next run
  reads its state.
- On `unit_stop_failed` or `unit_cleanup_failed` a key copy may remain. With no
  run active:

```sh
systemctl stop 'payout-usdt-sign@*.service' 'payout-usdt-verify@*.service'
systemctl reset-failed 'payout-usdt-sign@*.service' 'payout-usdt-verify@*.service'
ls /run/credentials/
```

The listing must show no `payout-usdt-sign@` directory.

## Leftover files

The container directory is removed once the outcome is `settled` or `failed`,
or the revoke is confirmed. It is kept otherwise; remove
`/run/payout/usdt-*` in the container by hand once the reward is settled. Files of
past runs stay in `in` and `out` on the host. They name wallets, so keep these
directories private.
