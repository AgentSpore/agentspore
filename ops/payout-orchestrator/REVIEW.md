# Review queue for a disposable pilot

Use synthetic intents only. Stop other workers and timers first. A local hold
cannot recall a signature, stop an in-flight send or control another journal.
Keep the same private journal and handoff directory across restarts.

Set `review_only = true` in the pilot TOML. Run `payout-orchestrator CONFIG_PATH`
to stage requests. This tick skips reward linking, scans up to 1000 pending rows
and respects `per_tick`. It can acquire or recover leases, compile requests and
write holds. It never starts the signer, commits a signature, sends or resends.
A held request stays held even after switching back to the default mode.
Unheld intents can proceed automatically in that mode. Both modes expand
the scan by the number of review holds. If the first 1000 rows are held, later
intents remain out of reach until reconciliation frees space.

An explicit compile refusal, such as `insufficient_sol`, leaves no hold. The next
tick tries again. A timeout or an unreadable answer keeps `review_reconcile`.

Run `payout-orchestrator review CONFIG_PATH` with the flag enabled to read the
private JSON snapshot. Each item has an intent ID and a status. Only `review`
includes lease expiry, seconds and blocks left, and the SHA-256 of the entire
request file. Keep this output private. Recheck before any decision.

| Status | Operator action |
| --- | --- |
| `review` | Compare the exact bytes independently. Verify recipient, asset, amount and funding from trusted records before considering approval. |
| `reconcile` | Preserve artifacts and inspect attempts, signatures and holds before proceeding. |
| `stale` | Check the current lease owner, intent and epoch. |
| `expired` | Stop using this request. The lease or block window has ended. |
| `changed` | Investigate why a readable request differs from the journal. |
| `unknown` | Restore missing evidence or connectivity and repeat the check. |

The snapshot cannot approve or release anything. Even a separate
[offline approval](../payout-signer/USDT.md)
does not resume delivery. Never clear holds in bulk to enable dispatch.

To run one approved reward end to end, see [the pilot command](PILOT.md).
