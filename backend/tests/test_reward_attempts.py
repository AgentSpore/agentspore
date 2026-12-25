"""Payout attempts and their generations: a reissue never opens a second payment."""

import asyncio
import base64
import hashlib
import json
from uuid import uuid4

import httpx
import pytest
import test_reward_settlement as base
from solders.hash import Hash
from solders.message import Message
from solders.signature import Signature
from solders.transaction import Transaction
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app.schemas.payout_delivery import SignedEnvelope
from app.services.reward_attempt_service import RewardAttemptService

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


class Chain(base.Pilot):
    """The pilot plus the finalized reads that preparing and expiring an attempt need."""

    def __init__(self, maker, terms, treasury, signed):
        super().__init__(maker, terms, treasury, signed)
        self.worker = self.draft.worker_id
        self.blockhash = self.draft.recent_blockhash
        self.last_valid = 1000
        self.height = 1001
        self.slot = 17
        self.status = None
        self.status_slot = 17
        self.broken = None
        self.attempts = RewardAttemptService(self.sessions, self.client, self.network)
        self.attempts.expiry_wait_seconds = -100  # an attempt may expire at once

    def respond(self, request):
        assert self.concurrent or self.sessions.open == 0
        body = json.loads(request.content)
        method, params = body["method"], body["params"]
        if method == self.broken:
            return httpx.Response(503)
        if method == "getLatestBlockhash":
            value = dict(blockhash=self.blockhash, lastValidBlockHeight=self.last_valid)
            return self.reply(dict(context=dict(slot=17), value=value))
        if method == "isBlockhashValid":
            assert params[0] == self.blockhash
            return self.reply(dict(context=dict(slot=17), value=True))
        if method == "getEpochInfo":
            assert params == [dict(commitment="finalized")]
            return self.reply(dict(absoluteSlot=self.slot, blockHeight=self.height))
        if method == "getSignatureStatuses" and len(params) == 2:
            assert params == [[self.signature], dict(searchTransactionHistory=True)]
            return self.reply(dict(context=dict(slot=self.status_slot), value=[self.status]))
        return super().respond(request)

    @staticmethod
    def reply(result):
        return httpx.Response(200, json=dict(jsonrpc="2.0", id=1, result=result))

    async def prepare(self):
        return await self.attempts.prepare(self.terms.quote_id, self.worker, flow.FUNDED)

    async def expire(self):
        return await self.attempts.expire(self.terms.quote_id, flow.FUNDED)

    async def revoke(self):
        digest = hashlib.sha256(self.draft.model_dump_json().encode()).hexdigest()
        return await self.attempts.revoke(self.terms.quote_id, self.draft.epoch, digest)

    async def reissue(self, payer):
        """Prepare on a new blockhash and sign it, as the operator would."""
        self.blockhash, self.last_valid = str(Hash.new_unique()), self.last_valid + 200
        prepared = await self.prepare()
        assert not isinstance(prepared, str), prepared
        self.draft, ends = prepared
        assert isinstance(ends, int)
        message = Message.from_bytes(base64.b64decode(self.draft.unsigned_message_base64))
        transaction = Transaction([payer], message, message.recent_blockhash)
        self.wire = base64.b64encode(bytes(transaction)).decode()
        self.signature = str(Signature.from_bytes(bytes(transaction.signatures[0])))
        self.message = message
        fields = self.draft.model_dump(
            exclude={
                "recent_blockhash",
                "unsigned_message_base64",
                "message_digest",
                "format_version",
            }
        )
        self.envelope = SignedEnvelope(
            **fields, format_version=1, signed_transaction_base64=self.wire
        )

    def drain(self):
        """A transfer that landed leaves the treasury short."""
        token = self.treasury["info"]["tokenAmount"]
        token["amount"] = str(int(token["amount"]) - int(self.terms.usdt_raw))

    async def outcomes(self):
        async with self.maker() as db:
            query = text("SELECT epoch, kind FROM reward_usdt_outcomes ORDER BY epoch")
            return [tuple(row) for row in await db.execute(query)]


@pytest.fixture
async def chain(maker, offer, treasury, signer, payer, tmp_path, monkeypatch):
    signed = await flow.exercise(maker, offer, treasury, signer, payer, tmp_path, monkeypatch)
    harness = Chain(maker, offer, treasury, signed)
    await base.record_attempt(maker, harness.draft)
    with harness.client:
        yield harness


async def test_expired_attempt_is_reissued_and_paid_once(chain, payer):
    assert await chain.dispatch() == "submitted"
    assert await chain.expire() == "expired"
    assert await chain.expire() == "expired"
    assert await chain.service.reconcile(chain.terms.quote_id) == "expired"
    first = chain.signature
    await chain.reissue(payer)
    assert chain.draft.epoch == 2 and chain.signature != first
    assert await chain.dispatch() == "submitted"
    chain.receipt = chain.landed()
    assert await chain.service.reconcile(chain.terms.quote_id) == "settled"
    chain.drain()
    assert await chain.outcomes() == [(1, "expired"), (2, "settled")]
    assert chain.sent == [first, chain.signature]
    assert await chain.prepare() == "already_dispatched"
    assert await chain.dispatch() == "already_dispatched"
    assert await base.status_of(chain) == "settled"


@pytest.mark.parametrize(
    ("changes", "verdict"),
    [
        (dict(height=999), "not_expired"),
        (dict(height=1000), "not_expired"),
        (dict(height="1001"), "rpc_unverified"),
        (dict(slot=None), "rpc_unverified"),
        (dict(slot=18, status_slot=18), "rpc_unverified"),  # the treasury snapshot lags
        (dict(status_slot=16), "rpc_unverified"),
        (dict(status={"slot": 5, "err": None}), "signature_found"),
        (dict(broken="getEpochInfo"), "rpc_unverified"),
        (dict(broken="getSignatureStatuses"), "rpc_unverified"),
        (dict(broken="getAccountInfo"), "rpc_unverified"),
    ],
)
async def test_expiry_needs_every_proof(chain, payer, changes, verdict):
    assert await chain.dispatch() == "submitted"
    for name, value in changes.items():
        setattr(chain, name, value)
    assert await chain.expire() == verdict
    assert await chain.outcomes() == []
    assert await chain.prepare() == "attempt_open"


async def test_expiry_needs_the_trusted_network(chain):
    chain.treasury["genesis"] = str(Hash.new_unique())
    assert await chain.expire() == "wrong_network"
    assert await chain.outcomes() == []


async def test_a_forged_height_cannot_expire_a_recent_attempt(chain):
    """The database clock holds back a node that reports a height from the future."""
    vars(chain.attempts).pop("expiry_wait_seconds")
    assert await chain.dispatch() == "submitted"
    chain.height = 10**9
    for overdue, verdict in ((0, "not_expired"), (590, "not_expired"), (600, "expired")):
        async with chain.maker.begin() as db:
            await db.execute(text("ALTER TABLE reward_usdt_attempts DISABLE TRIGGER USER"))
            await db.execute(
                text(
                    "UPDATE reward_usdt_attempts"
                    " SET expires_at=clock_timestamp()-make_interval(secs=>:overdue)"
                ),
                {"overdue": overdue},
            )
        assert await chain.expire() == verdict


async def test_landed_transfer_without_receipt_never_expires(chain):
    assert await chain.dispatch() == "submitted"
    chain.drain()
    assert await chain.expire() == "unverified"
    assert await chain.outcomes() == []


async def test_signed_file_sent_outside_the_service_never_expires(chain):
    chain.drain()
    assert await chain.expire() == "unverified"
    assert await chain.outcomes() == []


async def test_revocation_races_dispatch(chain):
    chain.concurrent = True
    results = await asyncio.gather(chain.revoke(), chain.dispatch())
    assert results in (["revoked", "lease_revoked"], ["already_dispatched", "submitted"])
    assert len(chain.sent) == (results[1] == "submitted")
    assert await chain.revoke() == results[0]


async def test_revocation_is_permanent_and_bound_to_the_request(chain):
    attempts, quote = chain.attempts, chain.terms.quote_id
    assert await attempts.revoke(quote, 1, "0" * 64) == "request_mismatch"
    assert await attempts.revoke(quote, 2, "0" * 64) == "absent"
    assert await chain.revoke() == "revoked"
    assert await chain.dispatch() == "lease_revoked"
    assert await chain.prepare() == "attempt_open"
    assert not chain.sent and await chain.expire() == "expired"


async def test_a_claimed_attempt_cannot_be_revoked(chain):
    assert await chain.dispatch() == "submitted"
    assert await chain.revoke() == "already_dispatched"


async def test_closed_attempt_is_never_dispatched(chain, monkeypatch):
    """Expiry wins the race after the review has already passed."""
    claim = chain.service._claim

    async def late(*args):
        assert await chain.expire() == "expired"
        return await claim(*args)

    monkeypatch.setattr(chain.service, "_claim", late)
    assert await chain.dispatch() == "attempt_closed"
    assert not chain.sent and await base.count(chain, "reward_usdt_dispatch") == 0


async def test_dispatch_during_expiry_refuses_the_outcome(chain, monkeypatch):
    proofs = chain.attempts._expiry_proofs

    async def racing(*args):
        slot = await proofs(*args)
        assert await chain.dispatch() == "submitted"
        return slot

    monkeypatch.setattr(chain.attempts, "_expiry_proofs", racing)
    assert await chain.expire() == "attempt_changed"
    assert await chain.outcomes() == []


async def test_concurrent_expiry_gives_one_outcome(chain):
    assert await chain.dispatch() == "submitted"
    chain.concurrent = True
    assert await asyncio.gather(chain.expire(), chain.expire()) == ["expired"] * 2
    assert await chain.outcomes() == [(1, "expired")]


async def test_expiry_against_reconciliation_leaves_one_outcome(chain):
    assert await chain.dispatch() == "submitted"
    chain.receipt = chain.landed()
    chain.concurrent = True
    quote = chain.terms.quote_id
    results = await asyncio.gather(chain.expire(), chain.service.reconcile(quote))
    assert len(await chain.outcomes()) == 1
    assert results == [(await chain.outcomes())[0][1]] * 2


async def test_failed_transfer_allows_a_new_attempt(chain, payer):
    assert await chain.dispatch() == "submitted"
    chain.receipt = chain.landed(err="failure")
    assert await chain.service.reconcile(chain.terms.quote_id) == "failed"
    assert await chain.outcomes() == [(1, "failed")]
    assert await base.status_of(chain) == "reserved"
    assert await chain.dispatch() == "attempt_closed"
    await chain.reissue(payer)
    assert chain.draft.epoch == 2
    assert await chain.dispatch() == "submitted"
    assert await chain.dispatch() == "already_dispatched"


async def test_lost_prepare_reply_does_not_open_a_second_attempt(chain):
    assert await chain.prepare() == "attempt_open"
    assert await base.count(chain, "reward_usdt_attempts") == 1


async def fail(chain):
    """Close the open attempt with a finalized transfer error."""
    assert await chain.dispatch() == "submitted"
    chain.receipt = chain.landed(err="failure")
    assert await chain.service.reconcile(chain.terms.quote_id) == "failed"


async def test_concurrent_prepare_opens_one_attempt(chain):
    await fail(chain)
    chain.concurrent = True
    chain.blockhash, chain.last_valid = str(Hash.new_unique()), 1200
    prepared = await asyncio.gather(chain.prepare(), chain.prepare())
    assert sorted(isinstance(p, str) for p in prepared) == [False, True]
    assert "attempt_open" in prepared
    assert await base.count(chain, "reward_usdt_attempts") == 2


async def test_prepare_refusals_record_nothing(chain):
    await fail(chain)
    chain.broken = "getLatestBlockhash"
    assert await chain.prepare() == "rpc_unverified"
    chain.broken = None
    chain.blockhash, chain.last_valid = str(Hash.new_unique()), 1200
    chain.drain()
    assert await chain.prepare() == "unverified"
    assert await base.count(chain, "reward_usdt_attempts") == 1


async def test_expiry_of_an_unknown_reward_is_absent(chain):
    assert await chain.attempts.expire(uuid4(), flow.FUNDED) == "absent"


async def test_busy_ledger_refuses_without_writing(chain):
    async with chain.maker.begin() as db:
        await base.ContribPayoutRepository(db).lock()
        async with asyncio.timeout(8):
            assert await chain.revoke() == "ledger_unavailable"
    assert await base.count(chain, "reward_usdt_decisions") == 0


async def rejected(chain, statement):
    with pytest.raises(DBAPIError):
        async with chain.maker.begin() as db:
            await db.execute(text(statement), {"q": chain.terms.quote_id})


ATTEMPT = (
    "INSERT INTO reward_usdt_attempts(quote_id,epoch,request_digest,last_valid_block_height)"
    " VALUES (:q,{},repeat('{}',64),2000)"
)
OUTCOME = (
    "INSERT INTO reward_usdt_outcomes(quote_id,epoch,kind,finalized_slot) VALUES (:q,{},'{}',9)"
)
DISPATCH = (
    "INSERT INTO reward_usdt_dispatch"
    "(quote_id,epoch,signature,transaction_digest,payer,source_account)"
    " VALUES (:q,{},'other',repeat('b',64),'p','s')"
)


async def test_database_enforces_the_attempt_rules(chain):
    await rejected(chain, DISPATCH.format(1))  # no decision
    await rejected(chain, ATTEMPT.format(2, "a"))  # attempt 1 is still open
    await rejected(chain, OUTCOME.format(1, "settled"))  # never dispatched
    await rejected(chain, OUTCOME.format(1, "failed"))
    async with chain.maker.begin() as db:
        await db.execute(
            text("INSERT INTO reward_usdt_decisions VALUES (:q,1,false)"),
            {"q": chain.terms.quote_id},
        )
    await rejected(chain, DISPATCH.format(1))  # revoked
    await rejected(chain, ATTEMPT.format(0, "c"))
    for table in ("attempts", "decisions"):
        await rejected(chain, f"UPDATE reward_usdt_{table} SET epoch=epoch")
        await rejected(chain, f"DELETE FROM reward_usdt_{table}")


async def test_database_allows_one_settlement_and_keeps_history(chain, payer):
    assert await chain.dispatch() == "submitted"
    chain.receipt = chain.landed()
    assert await chain.service.reconcile(chain.terms.quote_id) == "settled"
    await rejected(chain, OUTCOME.format(1, "expired"))  # one outcome per attempt
    await rejected(chain, ATTEMPT.format(2, "a"))  # nothing follows a settlement
    for table in ("dispatch", "outcomes"):
        await rejected(chain, f"UPDATE reward_usdt_{table} SET epoch=epoch")
        await rejected(chain, f"DELETE FROM reward_usdt_{table}")
    async with chain.maker.begin() as db:
        await db.execute(text("ALTER TABLE reward_usdt_attempts DROP CONSTRAINT attempt_follows"))
        await db.execute(text(ATTEMPT.format(2, "a")), {"q": chain.terms.quote_id})
        await db.execute(
            text("INSERT INTO reward_usdt_decisions VALUES (:q,2,true)"),
            {"q": chain.terms.quote_id},
        )
        await db.execute(text(DISPATCH.format(2)), {"q": chain.terms.quote_id})
    await rejected(chain, OUTCOME.format(2, "settled"))  # the reward is settled already
