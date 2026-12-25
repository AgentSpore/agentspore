"""Resend of the same signed bytes after a claim, and the receipt slot check."""

import asyncio
import threading

import httpx
import pytest
import test_reward_settlement as base

pytestmark = pytest.mark.integration
flow = base.flow
accounting = flow.accounting
signer = base.signer
treasury = base.treasury
payer = base.payer
usage_pg = base.usage_pg
usage_world = base.usage_world
world = base.world
funded = base.funded
offer = base.offer
maker = base.maker
pilot = base.pilot


class Clock:
    """Time that moves only when the sender pauses."""

    def __init__(self, sender):
        self.now = 1000.0
        self.pauses = []
        sender.clock = lambda: self.now
        sender.pause = self.pause

    async def pause(self, seconds):
        self.pauses.append(seconds)
        self.now += seconds
        assert len(self.pauses) < 100, "the resend never stops"


@pytest.fixture
def clock(pilot):
    return Clock(pilot.service.sender)


async def test_lost_first_packet_is_resent(pilot, clock):
    pilot.lost = 1
    assert await pilot.dispatch() == "submitted"
    assert pilot.sent == [pilot.signature] * 2
    assert clock.pauses == [2]
    assert await base.count(pilot, "reward_usdt_dispatch") == 1
    assert await base.count(pilot, "reward_usdt_outcomes") == 0


async def test_resend_stops_when_the_status_shows_the_signature(pilot, clock):
    pilot.confirm_after = 3
    assert await pilot.dispatch() == "submitted"
    assert len(pilot.sent) == 3


@pytest.mark.parametrize(("shown", "sends"), [("processed", 45), ("finalized", 1)])
async def test_only_a_confirmed_status_stops_the_resend(pilot, clock, shown, sends):
    pilot.shown_status = shown
    assert await pilot.dispatch() == "submitted"
    assert len(pilot.sent) == sends


@pytest.mark.parametrize(("lost", "verdict"), [(100, "pending"), (0, "submitted")])
async def test_resend_stops_past_the_block_limit(pilot, clock, lost, verdict):
    limit = int(pilot.draft.last_valid_block_height)
    pilot.lost, pilot.confirm_after = lost, None

    async def advance(seconds):
        await clock.pause(seconds)
        pilot.block_height = limit + len(clock.pauses) - 1  # the limit itself is still valid

    pilot.service.sender.pause = advance
    assert await pilot.dispatch() == verdict
    assert len(pilot.sent) == 3


async def test_a_failing_node_is_retried_for_ninety_seconds(pilot, clock):
    pilot.send_failure = httpx.ConnectError("down")
    pilot.block_height = "1000000"  # a wrong type proves nothing
    assert await pilot.dispatch() == "pending"
    assert len(pilot.sent) == 45
    assert clock.now == 1090


async def test_another_signature_in_the_reply_is_not_success(pilot, clock, monkeypatch):
    pilot.confirm_after = None
    answer = pilot.respond

    def foreign(request):
        reply = answer(request)
        if b"sendTransaction" in request.content:
            return httpx.Response(200, json=dict(jsonrpc="2.0", id=1, result="1" * 64))
        return reply

    monkeypatch.setattr(pilot.client, "_transport", httpx.MockTransport(foreign))
    assert await pilot.dispatch() == "pending"


async def test_a_hanging_call_cannot_pass_the_cap(pilot, monkeypatch):
    release = threading.Event()
    answer = pilot.respond

    def hang(request):
        if b"sendTransaction" in request.content:
            release.wait(5)
        return answer(request)

    monkeypatch.setattr(pilot.client, "_transport", httpx.MockTransport(hang))
    pilot.service.sender.limit_seconds = 0.05
    try:
        async with asyncio.timeout(3):
            assert await pilot.dispatch() == "pending"
    finally:
        release.set()


async def test_cancel_during_resend_spends_the_claim(pilot):
    pilot.confirm_after = None
    paused = asyncio.Event()
    sleep = pilot.service.sender.pause

    async def pause(seconds):
        paused.set()
        await sleep(60)

    pilot.service.sender.pause = pause
    task = asyncio.create_task(pilot.dispatch())
    async with asyncio.timeout(8):
        await paused.wait()  # the loop is free while the sender waits
    assert pilot.sessions.open == 0
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert await pilot.dispatch() == "already_dispatched"
    assert pilot.sent == [pilot.signature]


@pytest.mark.parametrize("error", [None, "failure"])
async def test_receipt_slot_must_not_pass_the_finalized_slot(pilot, error):
    assert await pilot.dispatch() == "submitted"
    pilot.receipt = pilot.landed(err=error)
    quote = pilot.terms.quote_id
    for tip in (17, "18", True, None, -1):
        pilot.tip_slot = tip
        assert await pilot.service.reconcile(quote) == "rpc_unverified"
    assert await base.count(pilot, "reward_usdt_outcomes") == 0
    pilot.tip_slot = 18
    assert await pilot.service.reconcile(quote) == ("failed" if error else "settled")
