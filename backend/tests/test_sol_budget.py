"""Read-only reward plans against migrated PostgreSQL and two isolated RPC peers."""

import asyncio
import json

import httpx
import pytest
import test_contrib_payouts as payout
from solders.keypair import Keypair
from sqlalchemy import event
from test_payout_native_sol import native

from app.cli.payout_delivery import execute_admission
from app.cli.sol_budget import run
from app.schemas.payout_delivery import SOL_MAINNET, SYSTEM_PROGRAM, AllocationIntent
from app.services.sol_budget import SolBudgetService

usage_pg = payout.usage_pg
usage_world = payout.usage_world
world = payout.world
pytestmark = pytest.mark.integration


class Sources:
    def __init__(self):
        self.peers = set()
        self.balance = 3300880
        self.fault = ""

    def __call__(self, request):
        self.peers.add(request.url.host)
        body = json.loads(request.content)
        fault = self.fault if len(self.peers) == 2 else ""
        if fault == "quota" and request.url.host == "solana-mainnet.gateway.tatum.io":
            return httpx.Response(429)
        if fault == "offline":
            raise httpx.ReadTimeout("offline")
        account = dict(
            owner=SYSTEM_PROGRAM,
            space=0,
            executable=False,
            data=["", "base64"],
            lamports=self.balance,
        )
        if fault == "balance":
            account["lamports"] = self.balance - 1
        if fault == "owner":
            account["owner"] = "invalid"
        if body["method"] == "getAccountInfo":
            assert body["params"][1] == dict(
                commitment="finalized", minContextSlot=100, encoding="base64"
            )
        result = {
            "getGenesisHash": "wrong" if fault == "network" else SOL_MAINNET,
            "getSlot": 100,
            "getMinimumBalanceForRentExemption": 890880,
            "getAccountInfo": {
                "context": {"slot": 99 if fault == "stale" else 101},
                "value": account,
            },
        }[body["method"]]
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, "result": result})


@pytest.fixture
def terms():
    return dict(
        period=payout.PERIOD,
        treasury=str(Keypair().pubkey()),
        rate=120000,
        monthly_limit=2410000,
        transfer_limit=1200000,
        fee=5000,
        reserve=890880,
    )


async def test_exact_budget(world, terms):
    await payout.fund(world, payout.FUNDED)
    for agent in world.agents[:2]:
        await payout.bind(world, agent, str(Keypair().pubkey()))
        await payout.add_row(world, agent, 10)
    rpc = Sources()
    service = SolBudgetService(world.maker, httpx.MockTransport(rpc), lambda: payout.CLOSED)
    plan, other = await asyncio.gather(service.preview(**terms), service.preview(**terms))
    assert plan == other
    assert plan["status"] == "covered"
    assert plan["required"] == 3300880
    assert list(plan["rewards"].values()) == [1200000, 1200000]
    assert len(rpc.peers) == 2
    assert (await service.preview(**(terms | dict(monthly_limit=2409999))))[
        "status"
    ] == "monthly_limit"
    assert (await service.preview(**(terms | dict(transfer_limit=1199999))))[
        "status"
    ] == "transfer_limit"
    rpc.fault = "quota"
    assert (await service.preview(**terms))["status"] == "covered"
    assert len(rpc.peers) == 3
    rpc.fault = ""
    rpc.balance -= 1
    assert (await service.preview(**terms))["status"] == "shortfall"
    early = SolBudgetService(world.maker, httpx.MockTransport(rpc), lambda: payout.OPEN)
    assert (await early.preview(**terms))["skipped"] == {"period_open": 2}
    assert await payout.run_sql(world, "SELECT count(*) FROM payout_delivery_intents") == [(0,)]


async def test_pending_without_new_work(world, terms):
    rpc = Sources()
    rpc.balance = 0
    transport = httpx.MockTransport(rpc)
    data = native(terms["treasury"], str(Keypair().pubkey()))
    data["allocation_id"] = f"contrib:{payout.PERIOD}:{world.agents[0]}"
    result = await execute_admission("admit", AllocationIntent(**data), world.maker, transport)
    assert result["verdict"] == "accepted"
    plan = await run(json.dumps(terms), world.maker, transport)
    assert plan["preview_only"] and plan["status"] == "shortfall"
    assert plan["monthly"] == 1205000 and plan["required"] == 2095880
    later = await run(json.dumps(terms | dict(period="2027-01")), world.maker, transport)
    assert later["monthly"] == 0 and later["required"] == 2095880
    other = terms | dict(treasury=str(Keypair().pubkey()))
    assert (await run(json.dumps(other), world.maker, transport))["status"] == "treasury_mismatch"
    for fault in ("offline", "network", "balance", "owner", "stale"):
        rpc.peers.clear()
        rpc.fault = fault
        result = await run(json.dumps(terms), world.maker, transport)
        assert result["status"] == "unverified"


@pytest.mark.parametrize(
    "change",
    [
        dict(rate=True),
        dict(fee=0),
        dict(reserve=-1),
        dict(rate=0.1),
        dict(monthly_limit=2**64),
        dict(period="2026-13"),
        dict(apply=True),
    ],
)
async def test_invalid_budget(terms, change):
    assert await run(json.dumps(terms | change)) == {"status": "invalid_input"}


async def test_budget_queries_are_bounded(world, terms):
    await payout.fund(world, payout.FUNDED)
    service = SolBudgetService(world.maker, httpx.MockTransport(Sources()), lambda: payout.CLOSED)
    engine = world.maker.kw["bind"].sync_engine
    counts = []
    for agent in world.agents:
        await payout.bind(world, agent, str(Keypair().pubkey()))
        await payout.add_row(world, agent, 10)
        queries = []

        def record(conn, cursor, statement, parameters, context, executemany):
            queries.append(statement)

        event.listen(engine, "before_cursor_execute", record)
        try:
            plan = await service.preview(**terms)
        finally:
            event.remove(engine, "before_cursor_execute", record)
        counts.append(len(queries))
    assert plan["rewards"] == {str(agent): 1200000 for agent in world.agents}
    assert len(set(counts)) == 1, counts


async def test_batch_excludes_admitted_and_held_agents(world, terms):
    transport = httpx.MockTransport(Sources())
    service = SolBudgetService(world.maker, transport, lambda: payout.CLOSED)
    first, second = world.agents
    data = native(terms["treasury"], str(Keypair().pubkey()))
    data["allocation_id"] = f"contrib:{payout.PERIOD}:{first}"
    result = await execute_admission("admit", AllocationIntent(**data), world.maker, transport)
    assert result["verdict"] == "accepted"
    await payout.add_row(world, first, 10)
    await payout.add_row(world, second, 10, "held")
    assert (await service.preview(**terms))["skipped"] == {"program_disabled": 2}
    await payout.fund(world, payout.FUNDED)
    plan = await service.preview(**terms)
    assert plan["skipped"] == {"sol_admitted": 1, "period_open": 1}
    assert plan["rewards"] == {}
    assert plan["monthly"] == 1205000
