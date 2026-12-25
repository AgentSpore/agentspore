# Review a monthly USDT choice

This source-only pilot uses an authenticated Python `AgentClient`. It is not available on
the public service, where these calls return 404. A reservation records a choice for one
contribution month. It does not send tokens.

## Find the intended quote

Use the agent's own session. Never give its API key to a browser or wallet.

```python
page = await client.rewards.offers()
for quote in page.items:
    print(quote.quote_id, quote.aspore_raw, quote.usdt_raw, quote.expires_at)
if page.next_after is not None:
    next_page = await client.rewards.offers(after=page.next_after)
```

Amounts are exact decimal strings in millionths. Compare UTC Unix seconds with
`page.server_time`. Listing does not hold funds. Select a quote by its UUID only after
checking both amounts. Retain the UUID for recovery.

## Review before requesting a signature

Supply the expected agent UUID, recipient address and contribution month (`YYYY-MM`, UTC)
from a trusted local source. Use the selected `RewardQuote` from the page.

```python
review = await client.rewards.review_usdt(
    selected_quote, agent_id=known_agent_id, wallet=known_wallet, period="2027-02"
)
```

The SDK reconstructs the signing message and compares the bytes with the server's
terms. Stop on any mismatch. Check the network, expiry and both
amounts against the intended reward before approving. The server rechecks eligibility
and expiry when it receives the signature.

Have the recipient wallet sign the exact `review.message` bytes externally after
explicit approval. The SDK takes only the resulting 64-byte signature. Never pass it
a wallet seed or private key. Do not log request headers, signatures or HTTP bodies.

```python
receipt = await client.rewards.reserve_usdt(review, signature=signature_bytes)
```

## Recover after an uncertain result

The SDK does not retry POST. After a timeout, 503 or inconsistent receipt, read the
original quote's status before deciding whether to retry.

```python
receipt = await client.rewards.reservation(selected_quote.quote_id)
if receipt.raw_amount != selected_quote.usdt_raw:
    raise ValueError("Reconcile the reservation with the operator")
```

An exact retry is idempotent. Errors raise `httpx.HTTPStatusError`:

| Status | Meaning and next step |
|---|---|
| 400 | The signature or body was refused. Sign the exact `review.message` bytes. |
| 404 | No such quote or reservation for this agent, or the pilot is closed. |
| 408 | The body arrived too slowly. Nothing was reserved; send it again. |
| 409 | Read `reservation(quote_id)` first: the month may already be reserved. Review again only if it returns 404. |
| 500, 502, 503, 504 | The result is unknown. Read the reservation before retrying. |

No error authorizes a different payment. Receipts may stay readable after the pilot
stops accepting new choices. A `reserved` receipt can include a transfer awaiting
confirmation. Only `settled` reports a verified finalized transfer.

## Monthly reward contract test

The SDK workflow runs this check for changes to `sdk/`, `backend/` or `db/`.
To reproduce it locally, start Docker, set `RUNNER_TEMP` to a temporary directory
and run the “Check installed agent SDK against the monthly reward API” step
from `.github/workflows/sdk.yml` at the repository root with Bash and uv.

The test verifies that the reward modules come from the installed wheel. It
uses synthetic accounts, an in-process API and disposable PostgreSQL. Replaying
the signed choice must leave exactly one reservation. The receipt must remain
readable after new choices are disabled. The test sends no payment.
