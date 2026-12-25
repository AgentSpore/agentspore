"""Private USDT settlement against a disposable ledger and an in-memory RPC."""

import asyncio
import base64
import hashlib
import json
import time
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
import test_reward_review_flow as flow
from solders.hash import Hash
from solders.instruction import CompiledInstruction
from solders.keypair import Keypair
from solders.message import Message
from solders.signature import Signature
from solders.transaction import Transaction
from sqlalchemy import text

from app.repositories.contrib_payout_repo import ContribPayoutRepository
from app.repositories.reward_reservation_repo import RewardReservationRepository
from app.repositories.reward_settlement_repo import RewardSettlementRepository
from app.services import reward_settlement_service as settlement
from app.services.reward_accounting import audit
from app.services.reward_review_service import compile_review
from app.services.reward_settlement_service import RewardSettlementService
from app.services.reward_status_service import RewardStatusService
from app.services.reward_treasury import TreasuryBalance

pytestmark = pytest.mark.integration
accounting = flow.accounting
signer = flow.signer
treasury = flow.treasury
payer = flow.payer
usage_pg = flow.usage_pg
usage_world = flow.usage_world
world = flow.world
funded = flow.funded
offer = flow.offer
maker = flow.maker


class Pilot:
    """A signed reservation plus a chain that records every send."""

    def __init__(self, maker, terms, treasury, signed):
        self.network, context, self.draft, self.envelope, _ = signed
        self.terms = terms
        self.treasury = treasury
        self.sessions = flow.ShortSessions(maker)
        self.maker = maker
        self.base = flow.review_rpc(terms, treasury, context)
        self.wire = self.envelope.signed_transaction_base64
        candidate = flow.parse_signed_candidate(self.wire)
        self.signature = str(Signature.from_bytes(candidate.first_signature))
        self.message = Message.from_bytes(candidate.message_bytes)
        self.sent = []
        self.receipt = None
        self.send_failure = None
        self.lost = 0  # first packets that never reach the node
        self.confirm_after = 1  # accepted packets before a status shows the signature
        self.accepted = []
        self.shown_status = "confirmed"
        self.block_height = 0
        self.tip_slot = 18
        self.concurrent = False
        self.client = httpx.Client(transport=httpx.MockTransport(self.respond))
        self.service = RewardSettlementService(self.sessions, self.client, self.network)

    def respond(self, request):
        assert self.concurrent or self.sessions.open == 0
        body = json.loads(request.content)
        if body["method"] == "sendTransaction":
            options = dict(
                encoding="base64",
                skipPreflight=False,
                preflightCommitment="finalized",
                maxRetries=0,
            )
            assert body["params"] == [self.wire, options]
            self.sent.append(self.signature)
            if self.send_failure:
                raise self.send_failure
            if len(self.sent) <= self.lost:
                raise httpx.ReadTimeout("lost")
            self.accepted.append(self.signature)
            return httpx.Response(200, json=dict(jsonrpc="2.0", id=1, result=self.signature))
        if body["method"] == "getSignatureStatuses" and len(body["params"]) == 1:
            assert body["params"] == [[self.signature]]
            shown = self.confirm_after is not None
            shown = shown and self.accepted.count(self.signature) >= self.confirm_after
            value = [{"confirmationStatus": self.shown_status} if shown else None]
            result = dict(context=dict(slot=18), value=value)
            return httpx.Response(200, json=dict(jsonrpc="2.0", id=1, result=result))
        if body["method"] == "getBlockHeight" and body["params"] == [{"commitment": "confirmed"}]:
            return httpx.Response(200, json=dict(jsonrpc="2.0", id=1, result=self.block_height))
        if body["method"] == "getSlot":
            assert body["params"] == [{"commitment": "finalized"}]
            return httpx.Response(200, json=dict(jsonrpc="2.0", id=1, result=self.tip_slot))
        if body["method"] == "getTransaction":
            options = dict(
                encoding="base64", commitment="finalized", maxSupportedTransactionVersion=0
            )
            assert body["params"] == [self.signature, options]
            if self.receipt == "unreachable":
                return httpx.Response(503)
            return httpx.Response(200, json=dict(jsonrpc="2.0", id=1, result=self.receipt))
        return self.base.handle_request(request)

    async def dispatch(self, **changes):
        args = dict(envelope=self.envelope, expected=flow.FUNDED) | changes
        return await self.service.dispatch(self.draft, **args)

    def landed(self, spent=None, received=None, **changed):
        amount = int(self.terms.usdt_raw)
        spent = amount if spent is None else spent
        received = amount if received is None else received
        accounts = self.message.instructions[0].accounts

        def balances(source, destination):
            rows = [
                (accounts[0], self.network.signer_pubkey, source),
                (accounts[2], self.terms.wallet, destination),
            ]
            return [
                dict(
                    accountIndex=index,
                    mint=changed.get("mint", flow.USDT_MINT),
                    owner=changed.get("owner", owner) if index == accounts[2] else owner,
                    programId=accounting.SPL_PROGRAM,
                    uiTokenAmount=dict(amount=str(units), decimals=6),
                )
                for index, owner, units in rows
            ]

        meta = dict(
            err=changed.get("err"),
            preTokenBalances=balances(amount, 0),
            postTokenBalances=balances(amount - spent, received),
        )
        return dict(slot=18, transaction=[changed.get("wire", self.wire), "base64"], meta=meta)


async def record_attempt(maker, draft):
    digest = hashlib.sha256(draft.model_dump_json().encode()).hexdigest()
    async with maker.begin() as db:
        assert await RewardSettlementRepository(db).record(
            (draft.intent_id, draft.epoch), digest, int(draft.last_valid_block_height)
        )


@pytest.fixture
async def pilot(maker, offer, treasury, signer, payer, tmp_path, monkeypatch):
    signed = await flow.exercise(maker, offer, treasury, signer, payer, tmp_path, monkeypatch)
    harness = Pilot(maker, offer, treasury, signed)
    await record_attempt(maker, harness.draft)
    with harness.client:
        yield harness


def resigned(pilot, payer, blockhash=None, amount=None):
    """The approved transfer with another blockhash or amount, validly signed by the payer."""
    old = pilot.message
    blockhash = blockhash or Hash.new_unique()
    transfer = old.instructions[0]
    if amount is not None:
        data = transfer.data[:1] + amount.to_bytes(8, "little") + transfer.data[9:]
        transfer = CompiledInstruction(transfer.program_id_index, data, transfer.accounts)
    header = old.header
    message = Message.new_with_compiled_instructions(
        header.num_required_signatures,
        header.num_readonly_signed_accounts,
        header.num_readonly_unsigned_accounts,
        old.account_keys,
        blockhash,
        [transfer],
    )
    return base64.b64encode(bytes(Transaction([payer], message, blockhash))).decode()


async def count(pilot, table):
    return await accounting.scalar(pilot.maker, f"SELECT count(*) FROM {table}")


async def status_of(pilot):
    async with pilot.maker.begin() as db:
        receipt = await RewardStatusService(db).status(pilot.terms.subject_id, pilot.terms.quote_id)
    assert receipt is not None
    return receipt.status


async def test_refusals_before_claim_stay_retryable(pilot, monkeypatch):
    foreign = bytearray(base64.b64decode(pilot.wire))
    foreign[1:65] = bytes(Keypair().sign_message(bytes(pilot.message)))
    forged = pilot.envelope.model_copy(
        update={"signed_transaction_base64": base64.b64encode(foreign).decode()}
    )
    other_epoch = pilot.envelope.model_copy(update={"epoch": pilot.envelope.epoch + 1})
    assert await pilot.dispatch(envelope=forged) == "invalid_envelope"
    assert await pilot.dispatch(envelope=other_epoch) == "request_mismatch"
    assert await pilot.dispatch(expected=flow.FUNDED + 1) == "unverified"
    with monkeypatch.context() as patch:
        patch.setattr(RewardSettlementService, "review_seconds", 0)
        assert await pilot.dispatch() == "review_timeout"
    agent = dict(a=pilot.terms.subject_id)
    switch = text("UPDATE agents SET is_active=:on WHERE id=:a")
    async with pilot.maker.begin() as db:
        await db.execute(switch, agent | {"on": False})
    assert await pilot.dispatch() == "ineligible"
    async with pilot.maker.begin() as db:
        await db.execute(switch, agent | {"on": True})
    assert not pilot.sent and await count(pilot, "reward_usdt_dispatch") == 0
    assert await pilot.service.reconcile(pilot.terms.quote_id) == "not_sent"
    assert await pilot.dispatch() == "submitted"
    assert pilot.sent == [pilot.signature]


async def test_signed_bytes_must_be_the_approved_transfer(pilot, payer):
    more = int(pilot.terms.usdt_raw) + 1
    wire = resigned(pilot, payer, pilot.message.recent_blockhash, more)
    swapped = pilot.envelope.model_copy(update={"signed_transaction_base64": wire})
    assert await pilot.dispatch(envelope=swapped) == "request_mismatch"
    assert not pilot.sent and await count(pilot, "reward_usdt_dispatch") == 0


async def test_spent_aspore_funding_does_not_block_reserved_usdt(pilot, monkeypatch):
    monkeypatch.setattr(ContribPayoutRepository, "free_funding", AsyncMock(return_value=0))
    assert await pilot.dispatch() == "submitted"


async def test_late_claim_is_refused(pilot, monkeypatch):
    """The database clock decides whether the claim window is over."""
    monkeypatch.setattr(RewardSettlementService, "claim_seconds", 0)
    assert await pilot.dispatch() == "claim_refused"
    assert not pilot.sent and await count(pilot, "reward_usdt_dispatch") == 0
    assert await count(pilot, "reward_usdt_decisions") == 0


async def test_lapsed_attempt_is_not_dispatched(pilot):
    async with pilot.maker.begin() as db:
        await db.execute(text("ALTER TABLE reward_usdt_attempts DISABLE TRIGGER USER"))
        await db.execute(text("UPDATE reward_usdt_attempts SET expires_at=clock_timestamp()"))
    assert await pilot.dispatch() == "lease_expired"
    assert not pilot.sent and await count(pilot, "reward_usdt_dispatch") == 0


async def test_dispatch_needs_a_recorded_attempt(pilot):
    async with pilot.maker.begin() as db:
        await db.execute(text("ALTER TABLE reward_usdt_attempts DISABLE TRIGGER USER"))
        await db.execute(text("DELETE FROM reward_usdt_attempts"))
    assert await pilot.dispatch() == "no_attempt"
    assert not pilot.sent


async def test_nothing_is_sent_after_the_lease_ends(pilot, monkeypatch):
    clock = SimpleNamespace(time=time.time)
    monkeypatch.setattr(settlement, "time", clock)
    claim = pilot.service._claim

    async def outlast(*args):
        refusal = await claim(*args)
        clock.time = lambda: args[2] + 200
        return refusal

    monkeypatch.setattr(pilot.service, "_claim", outlast)
    assert await pilot.dispatch() == "pending"
    assert not pilot.sent and await count(pilot, "reward_usdt_dispatch") == 1


async def test_lost_commit_reply_never_sends(pilot):
    @asynccontextmanager
    async def lossy():
        async with pilot.sessions() as db:
            yield db
        if await count(pilot, "reward_usdt_dispatch"):
            raise ConnectionResetError

    pilot.service.sessions = lossy
    assert await pilot.dispatch() == "ledger_unavailable"
    assert not pilot.sent and await count(pilot, "reward_usdt_dispatch") == 1
    pilot.service.sessions = pilot.sessions
    assert await pilot.dispatch() == "already_dispatched"
    assert not pilot.sent


async def test_unreachable_or_busy_ledger_stays_retryable(pilot):
    def refused():
        raise ConnectionRefusedError

    pilot.service.sessions = refused
    assert await pilot.dispatch() == "ledger_unavailable"
    pilot.service.sessions = pilot.sessions
    async with pilot.maker.begin() as db:
        await ContribPayoutRepository(db).lock()
        async with asyncio.timeout(8):
            assert await pilot.dispatch() == "ledger_unavailable"
    assert not pilot.sent and await count(pilot, "reward_usdt_dispatch") == 0
    assert await pilot.dispatch() == "submitted"


async def test_concurrent_dispatch_claims_once(pilot):
    pilot.concurrent = True  # the other caller may legitimately hold a session
    results = await asyncio.gather(pilot.dispatch(), pilot.dispatch())
    assert sorted(results) == ["already_dispatched", "submitted"]
    assert pilot.sent == [pilot.signature]
    assert await count(pilot, "reward_usdt_dispatch") == 1


@pytest.mark.parametrize("failure", [httpx.ReadTimeout("lost"), RuntimeError("crash")])
async def test_claim_is_never_resent(pilot, failure):
    pilot.send_failure = failure
    pilot.block_height = 10**9
    if isinstance(failure, RuntimeError):
        with pytest.raises(RuntimeError):
            await pilot.dispatch()
    else:
        assert await pilot.dispatch() == "pending"
    pilot.send_failure = None
    assert await pilot.dispatch() == "already_dispatched"
    context = flow.request_context(pilot.terms)
    again = await compile_review(pilot.sessions, pilot.client, pilot.network, context, flow.FUNDED)
    assert again == "already_dispatched"
    assert pilot.sent == [pilot.signature]
    assert await status_of(pilot) == "reserved"


async def test_only_exact_finalized_receipt_settles(pilot, payer):
    assert await pilot.dispatch() == "submitted"
    quote = pilot.terms.quote_id
    reconcile = pilot.service.reconcile
    assert await reconcile(quote) == "not_finalized"
    mainnet = pilot.treasury["genesis"]
    pilot.treasury["genesis"] = str(Hash.new_unique())
    assert await reconcile(quote) == "wrong_network"
    pilot.treasury["genesis"] = mainnet
    short = int(pilot.terms.usdt_raw) - 1
    cases = [
        (pilot.landed(err="failure", wire=resigned(pilot, payer)), "receipt_mismatch"),
        (pilot.landed(spent=short), "receipt_mismatch"),
        (pilot.landed(received=short), "receipt_mismatch"),
        (pilot.landed(mint=str(Keypair().pubkey())), "receipt_mismatch"),
        (pilot.landed(owner=str(Keypair().pubkey())), "receipt_mismatch"),
        (pilot.landed(wire=resigned(pilot, payer)), "receipt_mismatch"),
        (pilot.landed(wire="AAAA"), "receipt_mismatch"),
        ({"slot": 18}, "receipt_mismatch"),
        ("unreachable", "rpc_unverified"),
    ]
    for receipt, reason in cases:
        pilot.receipt = receipt
        assert await reconcile(quote) == reason
    assert await count(pilot, "reward_usdt_outcomes") == 0
    pilot.receipt = pilot.landed()
    pilot.concurrent = True
    assert await asyncio.gather(reconcile(quote), reconcile(quote)) == ["settled"] * 2
    assert await pilot.dispatch() == "already_dispatched"
    assert await status_of(pilot) == "settled"
    assert await count(pilot, "reward_usdt_outcomes") == 1
    paid = int(pilot.terms.usdt_raw)
    left = flow.FUNDED - paid
    async with pilot.maker.begin() as db:
        repo = RewardReservationRepository(db)
        assert await repo.funding_snapshot() == (left, 0, paid)
        now = int(time.time())
        assert await audit(db, flow.FUNDED, TreasuryBalance(left, now, 18)) == "matched"
        stale = TreasuryBalance(flow.FUNDED, now, 18)
        assert await audit(db, flow.FUNDED, stale) == "unverified"
        # Equal totals prove nothing when the settlement is newer than the balance.
        older = TreasuryBalance(left, now, 17)
        assert await audit(db, flow.FUNDED, older) == "unverified"


async def test_reads_without_settlement_tables(maker, offer, treasury, signer):
    await flow.reserve(maker, offer, treasury, signer)
    async with maker.begin() as db:
        await db.execute(
            text(
                "DROP TABLE reward_usdt_outcomes, reward_usdt_dispatch,"
                " reward_usdt_decisions, reward_usdt_attempts"
            )
        )
    paid = int(offer.usdt_raw)
    async with maker.begin() as db:
        receipt = await RewardStatusService(db).status(offer.subject_id, offer.quote_id)
        assert receipt is not None
        assert receipt.status == "reserved" and receipt.raw_amount == offer.usdt_raw
        repo = RewardReservationRepository(db)
        assert await repo.funding_snapshot() == (flow.FUNDED - paid, paid, 0)
        assert await repo.dispatched(offer.quote_id) is False
