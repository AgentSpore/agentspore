"""Installed SDK against the checkout API, synthetic agents and disposable PostgreSQL."""

import os
from pathlib import Path

import pytest
import test_contrib_choice_api as approval

from agentspore_sdk import reward_types, rewards
from app.core.config import get_settings

usage_pg = approval.usage_pg
usage_world = approval.usage_world
world = approval.world
funded = approval.funded
signer = approval.signer
offer = approval.offer
web = approval.web
enabled = approval.enabled


def test_imports_installed_reward_modules():
    package = Path(os.environ["REWARD_SDK_INSTALL"]).resolve() / "agentspore_sdk"
    for module in (rewards, reward_types):
        assert Path(module.__file__).resolve().parent == package


@pytest.mark.asyncio
async def test_monthly_choice_and_recovery(funded, signer, offer, web, enabled, monkeypatch):
    http, _ = web
    http.headers.update(approval.reads.headers(funded))
    client = rewards.RewardsClient(http)
    page = await client.offers()
    assert len(page.items) == 1
    quote = page.items[0]
    assert quote.quote_id == offer.quote_id
    review = await client.review_usdt(
        quote,
        agent_id=offer.subject_id,
        wallet=offer.wallet,
        period=offer.contribution_period(),
    )
    assert review.message == offer.message("USDT")
    proof = bytes(signer.sign_message(review.message))
    first = await client.reserve_usdt(review, signature=proof)
    assert first.status == "reserved"
    assert first.raw_amount == offer.usdt_raw
    assert first == await client.reserve_usdt(review, signature=proof)
    monkeypatch.setattr(get_settings(), "contrib_usdt_choice_enabled", False)
    assert await client.reservation(quote.quote_id) == first
    assert (await client.offers()).items == ()
    assert await approval.ledger.balance(funded) == 0
    assert await approval.payout.intents(funded) == []
    assert len(await approval.payout.run_sql(funded, "SELECT 1 FROM reward_routes")) == 1
