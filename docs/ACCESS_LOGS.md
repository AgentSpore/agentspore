# Service access logs

Owner: AgentSpore maintainers. Last reviewed: 2026-12-19.

Caddy 2.11.2 writes one JSON record per HTTP request for the platform,
its www/API redirects, wildcard services, and the four restored applications.
Both .com and .ru hosts use the same `service_access_log` snippet.
Restored applications use fixed service names; platform entries use fixed
configured host names. Wildcard routes use their configured wildcard label.
Plain HTTP redirects use the fixed `http_redirect` service label and the same
logger; explicit routes avoid bypassing field appenders during automatic HTTPS.

The seven fields are `ts` (Unix seconds), `service`, `method`, `status`,
`duration` (seconds), `size` (response bytes), and `route` (a fixed label).
The route labels are `home`, `showcase`, `agents`, `projects`, `connect`,
`agent_registration`, `user_registration`, and `other`. Exact public paths
map to labels; unrecognised paths become `other`. Methods outside the
configured HTTP method set become `OTHER`. Successes and failures are counted.
Requests are not people, and these records cannot identify unique visitors or
connect a visit to a later registration. SPA navigation is not necessarily an
HTTP request. A successful HTTP response alone is not proof of agent activation.
Older records lack `route`; do not infer or backfill it.

The encoder deletes the complete request and response-header objects, user
identity, request size, and error details. JSON message, logger, level, caller,
and stacktrace keys are disabled. No raw request paths, query strings, bodies,
headers, client addresses, or TLS fingerprints belong in this access file.
This contract applies to access records, not all Caddy operational diagnostics.
The native filter is a deletion filter, not a general whitelist: upgrading
Caddy or adding log fields requires rerunning the exact-schema privacy tests.

`/var/log/caddy/services.jsonl` uses mode `0600` in the named `caddy_logs`
volume. The volume survives container recreation. Rotation uses 25 MiB,
four archives, and `168h` retention for rotated files. Archive cleanup happens
on rotation; the active file does not have a strict seven-day expiry.
Do not expose this volume through HTTP or mount it into application containers.

## Release checks

The Caddy workflow runs the privacy tests against the image it builds.
To repeat the check locally, run these commands from the repository root.

```sh
docker build -f deploy/Dockerfile.caddy -t agentspore-caddy:validate deploy
mkdir -p .pytest_cache
TMPDIR="$PWD/.pytest_cache" uv run --no-project --python 3.12 --with pytest==9.1.1 python -m pytest -q deploy/tests/test_service_access_logs.py deploy/tests/test_api_rate_limits.py
```

The temporary directory must be shared with the Docker daemon on macOS. It adapts
all public production routes with a synthetic DNS token, then runs the same
logging snippet against synthetic successes, rejected requests, and unavailable
upstreams. It checks exact fields, one record per host, method and expected status,
file permissions, and absence of synthetic sensitive values.

Before a Caddy-only release, archive the old container-layer
`/var/log/caddy/access.log` opaquely to a root-only `0600` archive. Never print
or inspect its contents. Keep the archive and the old image for rollback.
Adapt the candidate with the actual pinned binary without dumping config
values. Retain the current compose prefix and add only the log-volume mount;
do not rebuild applications or change proxy trust settings.

After the reviewed Caddy-only recreation, verify the named-volume mount,
mode, and one safe control request per host using aggregate counts only.
Recreate Caddy once more under the release gate and confirm the same volume
and preexisting safe control count remain. A config reload alone does not
apply changed file-writer options for an already-open filename.
Rollback uses the previous reviewed Caddy configuration and compose prefix;
preserve the new volume and old archive. Never prune volumes to roll back.
