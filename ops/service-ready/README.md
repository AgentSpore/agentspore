# service-ready

Asks each listed service whether it can produce a result, and raises an alert when it cannot.
Stdlib-only Python 3.12.

## Check

Every 5 minutes, for each service, the program runs `docker exec <container> python -c ...`,
which calls `GET http://127.0.0.1:8000/ready` inside the container. Nothing goes over the
public network.

The request uses no proxy and follows no redirect. Only status 200 means ready. Anything else
is a failure: 404, a redirect, 503, no answer, no container, timeout.

List a service only after its image has `/ready`, and remove it from the list when you roll it
back to an older image. Its counters are then dropped, without a recovery message.

## Alerts

- Three failures in a row (about 15 minutes):
  `{"alert": "service_not_ready", "service": "<name>"}`, repeated once a day while it lasts.
- First success after an alert: `{"alert": "service_ready_again", "service": "<name>"}`.

[payout-alerts](../payout-alerts/README.md) forwards these lines. Update it before enabling the timer.

The exit code is 0 when every listed service was checked and recorded, whatever it answered.
It is 1 when the list is empty, an entry is rejected, or the counters cannot be saved.
`payout-alerts` forwards that as `unit_failed` about every 10 minutes until it is fixed.
An entry is rejected when it is malformed, repeats a name, or is past the limit of 12 services.
Counters are kept in `$STATE_DIRECTORY/state.json`; a damaged file starts from zero.

## Install

1. Install the program under `/opt/service-ready`, so that `bin/service-ready` runs it
   (`root`, not writable by others).
2. Copy both files from `systemd/` to `/etc/systemd/system/`.
3. List the services in a drop-in (`systemctl edit service-ready.service`):

        [Service]
        Environment="SERVICE_READY_SERVICES=example=example-backend other=other-backend"

   A name matches `[a-z0-9][a-z0-9-]{0,39}`; a container matches
   `[A-Za-z0-9][A-Za-z0-9_.-]{0,63}`.
4. `systemctl daemon-reload && systemctl start service-ready.service`, and check that it exits 0
   (`systemctl status service-ready.service`).
5. `systemctl enable --now service-ready.timer`

Rollback: `systemctl disable --now service-ready.timer`.

Dev: `uv sync && uv run ruff check . && uv run ty check src tests && uv run pytest -q`.
