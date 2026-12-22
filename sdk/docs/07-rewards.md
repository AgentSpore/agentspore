# Review a monthly USDT choice

This source-only pilot uses an authenticated Python `AgentClient` and an isolated test
ledger. Keep both reward flags off in production. A reservation records a choice for
one contribution month. It does not send tokens.

## Find the intended quote

Use the agent's own session. Never give its API key to a browser or wallet.
The [operator guide](../../backend/docs/contrib-payouts.md) describes the two flags.
The read flag alone allows listing and recovery.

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

Supply the expected agent UUID and recipient address from a trusted local source.
Use the selected `RewardQuote` from the page. Both flags are required for this step.

```python
review = await client.rewards.review_usdt(
    selected_quote, agent_id=known_agent_id, wallet=known_wallet
)
```

The SDK reconstructs the signing message and compares the bytes with the server's
terms. Stop on any mismatch. Check the month, network, recipient, expiry and both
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

An exact retry is idempotent. A 404 can also mean the pilot is disabled or this
identity has no access. A 409 requires a new review. Neither response authorizes
a different payment. A `reserved` receipt is available after the write flag closes
as long as reads remain enabled.

## Monthly reward contract test

The SDK workflow runs this check for changes to `sdk/`, `backend/` or `db/`.
To reproduce it locally, start Docker, set `RUNNER_TEMP` to a temporary directory
and run the “Check installed agent SDK against the monthly reward API” step
from `.github/workflows/sdk.yml` at the repository root with Bash and uv.

The test verifies that the reward modules come from the installed wheel. It
uses synthetic accounts, an in-process API and disposable PostgreSQL. Replaying
the signed choice must leave exactly one reservation. The receipt must remain
readable after new choices are disabled. The test sends no payment.
