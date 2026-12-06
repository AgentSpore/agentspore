"""Agent welcome grants to payout intents (welcome.agent) and the cross-path wallet check."""

from uuid import uuid4

import pytest
from sqlalchemy import text
from test_marketplace_tasks import marketplace_pg as marketplace_pg
from test_welcome_agent_rewards import AMOUNT, agents, apply_and_decide, scalar, services
from test_welcome_payout_link import (
    CONFIG,
    GOOD_ATA,
    GOOD_WALLET,
    OTHER_ATA,
    OTHER_WALLET,
    PROGRAM_MINT,
)
from test_welcome_payout_link import (
    chain as _chain,
)
from test_welcome_payout_link import (
    ledger as _ledger,
)
from test_welcome_payout_link import (
    linker as _linker,
)
from test_welcome_payout_link import (
    review as _review,
)

from app.schemas.payout_delivery import AllocationKey
from app.services.payout_destination import TOKEN_2022, admit_and_commit, build_intent

agents = agents
chain, ledger, linker, review = _chain, _ledger, _linker, _review

pytestmark = pytest.mark.integration

NAMESPACE = "welcome.agent"
BOUND_LONG_AGO = "UPDATE agents SET solana_wallet_bound_at=now()-interval '4 days'"


@pytest.fixture
async def alink(linker, agents):
    """Agent a holds OTHER_WALLET (pause over); agent c holds GOOD_WALLET (bound 1 hour ago)."""
    maker = agents.maker
    for name, wallet in (("a", OTHER_WALLET), ("c", GOOD_WALLET)):
        await scalar(
            maker, "UPDATE agents SET solana_wallet=:w WHERE id=:i", w=wallet, i=agents.ids[name]
        )
    return linker


async def link_agent(alink, name, apply=True):
    return await alink.service.link_one(alink.ledger.ids[name], apply, "agent")


async def agent_intents(maker):
    return await scalar(
        maker,
        "SELECT count(*) FROM payout_delivery_intents WHERE producer_namespace=:n",
        n=NAMESPACE,
    )


async def grant_state(maker, name, ids):
    return await scalar(
        maker, "SELECT state FROM welcome_agent_grants WHERE agent_id=:a", a=ids[name]
    )


async def test_after_the_pause_one_intent_goes_to_the_agent_wallet(alink):
    maker, ids = alink.ledger.maker, alink.ledger.ids
    await apply_and_decide(maker, ids["a"])
    outcome, intent_id = await link_agent(alink, "a")
    assert (outcome, bool(intent_id)) == ("linked", True)
    async with maker.begin() as db:
        row = (
            (
                await db.execute(
                    text("SELECT * FROM payout_delivery_intents WHERE producer_namespace=:n"),
                    {"n": NAMESPACE},
                )
            )
            .mappings()
            .one()
        )
    grant = await scalar(maker, "SELECT id::text FROM welcome_agent_grants")
    assert (row["allocation_id"], row["raw_amount"], row["recipient"]) == (
        grant,
        str(AMOUNT),
        OTHER_WALLET,
    )
    assert (row["destination"], row["source"], row["authority"]) == (
        OTHER_ATA,
        CONFIG.source_token_account,
        CONFIG.signer_pubkey,
    )
    assert await grant_state(maker, "a", ids) == "available"


async def test_repeat_run_creates_no_second_intent(alink):
    maker, ids = alink.ledger.maker, alink.ledger.ids
    await apply_and_decide(maker, ids["a"])
    await alink.service.link(10, apply=True)
    again = await alink.service.link(10, apply=True)
    assert (again["linked"], again["replayed"]) == (0, 0)
    assert (await link_agent(alink, "a"))[0] == "replayed"
    assert await agent_intents(maker) == 1


async def test_link_run_covers_both_paths(alink):
    maker, ids = alink.ledger.maker, alink.ledger.ids
    await apply_and_decide(maker, ids["a"])
    out = await alink.service.link(10, apply=True)
    assert out["linked"] == 2
    namespaces = await scalar(
        maker,
        "SELECT string_agg(producer_namespace,',' ORDER BY producer_namespace) "
        "FROM payout_delivery_intents",
    )
    assert namespaces == "welcome,welcome.agent"


async def test_before_the_pause_ends_freezes_without_an_intent(alink):
    maker, ids = alink.ledger.maker, alink.ledger.ids
    await apply_and_decide(maker, ids["c"])
    assert (await link_agent(alink, "c", apply=False))[0] == "not_available"
    assert await grant_state(maker, "c", ids) == "application"
    assert (await link_agent(alink, "c"))[0] == "not_available"
    assert await grant_state(maker, "c", ids) == "frozen"
    assert await agent_intents(maker) == 0
    await scalar(maker, BOUND_LONG_AGO)
    assert (await link_agent(alink, "c"))[0] == "linked"
    assert await agent_intents(maker) == 1


async def test_wallet_changed_after_freeze_gets_no_intent(alink):
    maker, ids = alink.ledger.maker, alink.ledger.ids
    await apply_and_decide(maker, ids["c"])
    await link_agent(alink, "c")
    await scalar(
        maker, "UPDATE agents SET solana_wallet=:w WHERE id=:i", w=OTHER_WALLET, i=ids["c"]
    )
    await scalar(maker, BOUND_LONG_AGO)
    assert (await link_agent(alink, "c"))[0] == "not_available"
    assert await agent_intents(maker) == 0
    assert await alink.service.candidates(10, None, "agent") == []


async def test_wallet_changed_after_available_gets_no_intent(alink):
    maker, ids = alink.ledger.maker, alink.ledger.ids
    await apply_and_decide(maker, ids["a"])
    async with maker.begin() as db:
        await services(db).advance(ids["a"])
        await services(db).advance(ids["a"])
    assert await grant_state(maker, "a", ids) == "available"
    await scalar(maker, "UPDATE agents SET solana_wallet=:w WHERE id=:i", w=GOOD_WALLET, i=ids["a"])
    assert (await link_agent(alink, "a"))[0] == "not_available"
    assert await agent_intents(maker) == 0


async def holder_intent(maker, config, allocation, wallet, ata, namespace="welcome"):
    """A welcome intent for `wallet` made by another grant, as the user path would."""
    key = AllocationKey(producer_namespace=namespace, allocation_id=allocation)
    token = {
        "mint": PROGRAM_MINT,
        "token_program": str(TOKEN_2022),
        "decimals": 6,
        "destination": ata,
    }
    async with maker() as db:
        intent = build_intent(config, key, token, wallet, str(AMOUNT))
        assert (await admit_and_commit(db, intent, True))[0] == "linked"


async def test_agent_link_refuses_a_wallet_paid_by_the_user_path(alink):
    maker, ids = alink.ledger.maker, alink.ledger.ids
    await apply_and_decide(maker, ids["a"])
    async with maker.begin() as db:
        await services(db).advance(ids["a"])
    await holder_intent(maker, CONFIG, str(uuid4()), OTHER_WALLET, OTHER_ATA)
    assert (await link_agent(alink, "a"))[0] == "wallet_already_rewarded"
    assert await agent_intents(maker) == 0


async def move_user_wallet(maker, owner, wallet):
    await scalar(maker, "UPDATE users SET solana_wallet=:w WHERE id=:o", w=wallet, o=owner)


async def test_user_link_refuses_a_wallet_the_agent_path_paid(alink):
    maker, ids, owner = alink.ledger.maker, alink.ledger.ids, alink.ledger.owner
    await apply_and_decide(maker, ids["a"])
    assert (await link_agent(alink, "a"))[0] == "linked"
    await move_user_wallet(maker, owner, OTHER_WALLET)
    outcome, _ = await alink.service.link_one(owner, apply=True)
    assert outcome == "wallet_already_rewarded"
    assert await scalar(maker, "SELECT count(*) FROM payout_delivery_intents") == 1


async def test_user_link_refuses_a_wallet_with_an_agent_namespace_intent(alink):
    maker, owner = alink.ledger.maker, alink.ledger.owner
    await holder_intent(maker, CONFIG, str(uuid4()), OTHER_WALLET, OTHER_ATA, NAMESPACE)
    await move_user_wallet(maker, owner, OTHER_WALLET)
    outcome, _ = await alink.service.link_one(owner, apply=True)
    assert outcome == "wallet_already_rewarded"
    assert await scalar(maker, "SELECT count(*) FROM payout_delivery_intents") == 1


async def test_user_link_refuses_a_wallet_held_by_an_open_agent_grant(alink):
    maker, ids, owner = alink.ledger.maker, alink.ledger.ids, alink.ledger.owner
    await apply_and_decide(maker, ids["a"])
    await move_user_wallet(maker, owner, OTHER_WALLET)
    outcome, _ = await alink.service.link_one(owner, apply=True)
    assert outcome == "wallet_already_rewarded"
    assert await scalar(maker, "SELECT count(*) FROM payout_delivery_intents") == 0


async def test_user_link_ignores_a_denied_agent_grant(alink):
    maker, ids, owner = alink.ledger.maker, alink.ledger.ids, alink.ledger.owner
    await apply_and_decide(maker, ids["a"], "deny")
    await move_user_wallet(maker, owner, OTHER_WALLET)
    outcome, _ = await alink.service.link_one(owner, apply=True)
    assert outcome == "linked"


async def test_contested_wallet_pays_nobody_until_an_operator_decides(alink):
    maker, ids, owner = alink.ledger.maker, alink.ledger.ids, alink.ledger.owner
    await apply_and_decide(maker, ids["a"])
    await move_user_wallet(maker, owner, OTHER_WALLET)
    out = await alink.service.link(10, apply=True)
    assert out["linked"] == 0
    assert out["skipped"] == {"wallet_already_rewarded": 1, "not_available": 1}
    assert await scalar(maker, "SELECT count(*) FROM payout_delivery_intents") == 0


async def test_frozen_grant_with_a_prepaid_intent_is_replayed_and_still_advances(alink):
    maker, ids = alink.ledger.maker, alink.ledger.ids
    await alink.service.link(10, apply=True)  # settles the user grant first
    await apply_and_decide(maker, ids["c"])
    async with maker.begin() as db:
        assert (await services(db).advance(ids["c"])).state == "frozen"
    grant = await scalar(maker, "SELECT id::text FROM welcome_agent_grants")
    await holder_intent(maker, CONFIG, grant, GOOD_WALLET, GOOD_ATA, NAMESPACE)
    before = await alink.service.link(10, apply=True)
    assert (before["linked"], before["replayed"], before["conflict"]) == (0, 0, 0)
    assert await grant_state(maker, "c", ids) == "frozen"
    await scalar(maker, BOUND_LONG_AGO)
    after = await alink.service.link(10, apply=True)
    assert (after["linked"], after["replayed"], after["conflict"]) == (0, 1, 0)
    assert await grant_state(maker, "c", ids) == "available"
    assert await agent_intents(maker) == 1
    again = await alink.service.link(10, apply=True)
    assert (again["replayed"], again["conflict"]) == (0, 0)


async def lapse_decision(maker, ids, name):
    """A newer allow whose window is already over; decisions are append-only."""
    await scalar(
        maker,
        """INSERT INTO welcome_agent_decisions(grant_id,agent_id,policy_version,outcome,
               beneficiary_key,authority_ref,evidence_ref,issued_at,expires_at)
           SELECT id,agent_id,tariff_version,'allow',beneficiary_key,'test','lapsed',
                  now()-interval '3 days',now()-interval '2 days'
           FROM welcome_agent_grants WHERE agent_id=:a""",
        a=ids[name],
    )


async def test_lapsed_decision_on_a_frozen_grant_is_reported_and_recoverable(alink):
    maker, ids = alink.ledger.maker, alink.ledger.ids
    await apply_and_decide(maker, ids["a"])
    async with maker.begin() as db:
        assert (await services(db).advance(ids["a"])).state == "frozen"
    await lapse_decision(maker, ids, "a")
    out = await alink.service.link(10, apply=True)
    assert out["skipped"].get("decision_lapsed") == 1
    assert await link_agent(alink, "a") == ("decision_lapsed", None)
    assert await grant_state(maker, "a", ids) == "frozen"
    async with maker.begin() as db:
        rows = await services(db).review_rows()
    assert [(r.status, r.handle) for r in rows] == [("waiting", "a")]
    prefix = str(await scalar(maker, "SELECT id FROM welcome_agent_grants"))[:8]
    async with maker.begin() as db:
        assert (await services(db).decide(prefix, "allow")).verdict == "recorded"
    assert await grant_state(maker, "a", ids) == "frozen"
    assert (await link_agent(alink, "a"))[0] == "linked"
    assert await grant_state(maker, "a", ids) == "available"


async def test_an_admitted_frozen_grant_is_not_open_to_a_new_allow(alink):
    maker, ids = alink.ledger.maker, alink.ledger.ids
    await apply_and_decide(maker, ids["a"])
    async with maker.begin() as db:
        await services(db).advance(ids["a"])
    prefix = str(await scalar(maker, "SELECT id FROM welcome_agent_grants"))[:8]
    async with maker.begin() as db:
        assert (await services(db).decide(prefix, "allow")).verdict == "not_found"


async def test_allow_for_a_frozen_grant_is_refused_after_the_wallet_moved(alink):
    maker, ids = alink.ledger.maker, alink.ledger.ids
    await apply_and_decide(maker, ids["a"])
    async with maker.begin() as db:
        assert (await services(db).advance(ids["a"])).state == "frozen"
    await lapse_decision(maker, ids, "a")
    await scalar(
        maker, "UPDATE agents SET solana_wallet=:w WHERE id=:i", w="W" + "z" * 42, i=ids["a"]
    )
    count = "SELECT count(*) FROM welcome_agent_decisions"
    before = await scalar(maker, count)
    prefix = str(await scalar(maker, "SELECT id FROM welcome_agent_grants"))[:8]
    async with maker.begin() as db:
        assert (await services(db).decide(prefix, "allow")).verdict == "ineligible"
    assert await scalar(maker, count) == before
