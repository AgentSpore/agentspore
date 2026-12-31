"""One disposable reservation through the review journal and offline USDT signer."""

import hashlib
import json
import time
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from importlib import import_module
from pathlib import Path
from uuid import UUID, uuid4

import httpx
import pytest
import test_reward_accounting as accounting
from solders.hash import Hash
from solders.pubkey import Pubkey
from spl.token.instructions import get_associated_token_address

from app.repositories.reward_reservation_repo import RewardReservationRepository
from app.schemas.payout_delivery import USDT_MINT, CompileRequest, SignedEnvelope, SigningRequest
from app.services.payout_transaction import parse_signed_candidate
from app.services.reward_review_service import compile_review

pytestmark = pytest.mark.integration
signer = accounting.signer
treasury = accounting.treasury
payer = accounting.payer
usage_pg = accounting.usage_pg
usage_world = accounting.usage_world
world = accounting.world
funded = accounting.funded
offer = accounting.offer
maker = accounting.maker
FUNDED = int(accounting.TOTAL)


class Lease:
    def __init__(self, context):
        self.context = context
        self.end = int(time.time()) + 90

    def cli(self, module, args, stdin=""):
        assert module == "payout_delivery"
        assert json.loads(stdin) == {"intent_id": self.context["intent_id"]}
        if args == ["attempt-show"]:
            return {"verdict": "not_found"}
        assert args == ["lease-show"]
        return {
            **self.context,
            "verdict": "found",
            "state": "claimed",
            "expires_at": datetime.fromtimestamp(self.end, UTC).isoformat(),
        }

    def fetch(self, container_path, host_path):
        raise AssertionError("Review must not fetch files")

    def drop(self, container_path):
        raise AssertionError("Review must not remove files")

    def sign(self, instance):
        raise AssertionError("Review must not start a signer")

    def stop(self, instance):
        raise AssertionError("Review must not stop a signer")

    def block_height(self):
        return 900


def staged(root, request, context):
    cfg = import_module("payout_orchestrator.config").Config(
        "unused",
        context["worker_id"],
        root,
        root / "journal",
        root / "pause",
        1,
        review_only=True,
    )
    journal = import_module("payout_orchestrator.journal").Journal(cfg.journal_path)
    intent = context["intent_id"]
    path = root / f"{intent}.1.request.json"
    path.write_text(request.model_dump_json())
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    journal.queue(intent, 1, 1000, digest, time.time())
    lease = Lease(context)
    rows = import_module("payout_orchestrator.review").snapshot(cfg, lease, journal)
    assert len(rows) == 1 and rows[0]["status"] == "review"
    return path, rows[0], lease


def exercise_signer(root, payer, paths, monkeypatch):
    core = import_module("payout_signer.signer")
    config = core.Config(
        "unused",
        Pubkey.from_string(USDT_MINT),
        6,
        root / "pause",
        root / "ledger",
        FUNDED,
        FUNDED,
        FUNDED,
        1,
        0,
        asset="usdt-solana",
        approval_dir=paths[0],
    )
    monkeypatch.setattr(core, "load_config", lambda _: config)
    monkeypatch.setattr(core, "load_keypair", lambda _: payer)
    output = root / "envelope"
    assert core.sign_request(root, paths[3], output) is core.Verdict.REJECTED
    assert not output.exists()
    verified = import_module("payout_signer.verified")
    with pytest.raises(ValueError, match="terms not approved"):
        verified.approve(*paths)
    import_module("payout_signer.term_approvals").approve_terms(paths[0], paths[1])
    verified.approve(*paths)
    assert core.sign_request(root, paths[3], output) is core.Verdict.SIGNED
    return SignedEnvelope.model_validate_json(output.read_bytes())


async def test_monthly_to_offline_signature(
    maker, offer, treasury, signer, payer, tmp_path, monkeypatch
):
    await exercise(maker, offer, treasury, signer, payer, tmp_path, monkeypatch)


def request_context(terms):
    return CompileRequest(
        intent_id=terms.quote_id,
        worker_id=uuid4(),
        epoch=1,
        genesis_hash=accounting.GENESIS,
        recent_blockhash=str(Hash.new_unique()),
        last_valid_block_height="1000",
    )


def no_network():
    return httpx.Client(transport=httpx.MockTransport(lambda _: pytest.fail("unexpected RPC")))


class ShortSessions:
    """Count open sessions, so the transport can prove that none waits for the network."""

    def __init__(self, maker):
        self.maker = maker
        self.open = 0

    @asynccontextmanager
    async def __call__(self):
        async with self.maker() as db:
            self.open += 1
            try:
                yield db
            finally:
                self.open -= 1


async def test_invalid_stored_proof_stops_review(maker, offer, treasury):
    assert await accounting.run(maker, offer, treasury) == "issued"
    network = accounting.cli.load_network_config("")
    async with maker.begin() as db:
        assert await RewardReservationRepository(db).insert(offer, bytes(64), bonus=False)
    with no_network() as client:
        result = await compile_review(maker, client, network, request_context(offer), FUNDED)
    assert result == "invalid_proof"


async def reserve(maker, offer, treasury, signer):
    assert await accounting.run(maker, offer, treasury) == "issued"
    assert await accounting.choose(maker, offer, signer) == "reserved"
    return accounting.cli.load_network_config(""), request_context(offer)


async def test_unsafe_request_never_reaches_network(maker, offer, treasury, signer):
    network, context = await reserve(maker, offer, treasury, signer)
    cases = [
        (network.model_copy(update={"create_recipient_ata": True}), context, FUNDED),
        (network.model_copy(update={"signer_pubkey": offer.wallet}), context, FUNDED),
        (network, context.model_copy(update={"genesis_hash": str(Hash.new_unique())}), FUNDED),
        (network, context.model_copy(update={"worker_id": UUID(int=0)}), FUNDED),
        (network, context.model_copy(update={"intent_id": UUID(int=0)}), FUNDED),
        (network, context.model_copy(update={"last_valid_block_height": "0"}), FUNDED),
        (network, context, 0),
        (network, context, True),
    ]
    with no_network() as client:
        for case in cases:
            assert await compile_review(maker, client, *case) == "invalid_request"


def review_rpc(terms, treasury, context, problem=None):
    base = accounting.rpc_transport(terms, treasury)
    dest = get_associated_token_address(
        Pubkey.from_string(terms.wallet), Pubkey.from_string(USDT_MINT)
    )
    options = {"commitment": "finalized", "minContextSlot": 17}

    def respond(request):
        body = json.loads(request.content)
        params = body["params"]
        if problem == "rpc" and body["method"] == "isBlockhashValid":
            return httpx.Response(503)
        if body["method"] == "getAccountInfo" and params[0] == str(dest):
            assert params[1] == dict(options, encoding="jsonParsed")
            info = dict(treasury["info"], owner=terms.wallet)
            if problem == "owner":
                info["owner"] = treasury["info"]["owner"]
            if problem == "frozen":
                info["state"] = "frozen"
            if problem in {"delegate", "closeAuthority"}:
                info[problem] = treasury["info"]["owner"]
            value = {
                "owner": accounting.SPL_PROGRAM,
                "executable": False,
                "data": {"parsed": {"type": "account", "info": info}},
            }
            result = {
                "context": {"slot": 16 if problem == "lag" else 17},
                "value": None if problem == "missing" else value,
            }
        elif body["method"] == "getLatestBlockhash":
            value = dict(
                blockhash=context.recent_blockhash,
                lastValidBlockHeight=int(context.last_valid_block_height),
            )
            result = {"context": {"slot": 17}, "value": value}
        elif body["method"] == "isBlockhashValid":
            assert params == [context.recent_blockhash, options]
            slot = 16 if problem == "hash_lag" else 17
            result = {"context": {"slot": slot}, "value": problem != "hash"}
        elif body["method"] == "getBlockHeight":
            assert params == [options]
            result = {"expired": 1000, "closing": 940}.get(problem, 939)
        else:
            return base.handle_request(request)
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, "result": result})

    return httpx.MockTransport(respond)


async def test_review_checks_chain_before_handoff(maker, offer, treasury, signer):
    network, context = await reserve(maker, offer, treasury, signer)
    reasons = {
        "missing": "recipient_not_ready",
        "owner": "recipient_not_ready",
        "frozen": "recipient_not_ready",
        "lag": "rpc_unverified",
        "hash_lag": "rpc_unverified",
        "rpc": "rpc_unverified",
        "hash": "expired",
        "expired": "expired",
        "closing": "expired",
    }
    sessions = ShortSessions(maker)
    for problem in (*reasons, None, "delegate", "closeAuthority"):
        chain = review_rpc(offer, treasury, context, problem)

        def respond(request, chain=chain):
            assert sessions.open == 0
            return chain.handle_request(request)

        with httpx.Client(transport=httpx.MockTransport(respond)) as client:
            result = await compile_review(sessions, client, network, context, FUNDED)
        if problem in reasons:
            assert result == reasons[problem], problem
        else:
            assert isinstance(result, SigningRequest), problem
    assert await accounting.scalar(maker, "SELECT count(*) FROM reward_routes") == 1
    assert await accounting.scalar(maker, "SELECT count(*) FROM payout_delivery_intents") == 0


async def exercise(maker, terms, treasury, signer, payer, tmp_path, monkeypatch):
    network = accounting.cli.load_network_config("")
    with no_network() as client:
        early = await compile_review(maker, client, network, request_context(terms), FUNDED)
        assert early == "not_reserved"
    _, context = await reserve(maker, terms, treasury, signer)
    return await sign_reserved(maker, terms, treasury, payer, tmp_path, monkeypatch, context)


async def sign_reserved(maker, terms, treasury, payer, tmp_path, monkeypatch, context):
    network = accounting.cli.load_network_config("")
    for package in ("payout-signer", "payout-orchestrator"):
        monkeypatch.syspath_prepend(
            str(Path(__file__).resolve().parents[2] / "ops" / package / "src")
        )
    with httpx.Client(transport=review_rpc(terms, treasury, context)) as client:
        wrong = await compile_review(maker, client, network, context, FUNDED + 1)
        assert wrong == "unverified"
        draft = await compile_review(maker, client, network, context, FUNDED)
    assert isinstance(draft, SigningRequest)
    async with maker() as db:
        available, reserved, paid = await RewardReservationRepository(db).funding_snapshot()
    ids = {k: v for k, v in context.model_dump(mode="json").items() if k != "genesis_hash"}
    request, item, lease = staged(tmp_path, draft, ids)
    quote = str(terms.quote_id)
    row = dict(quote_id=quote, wallet=terms.wallet, usdt_raw=terms.usdt_raw)
    link = dict(
        **ids, quote_id=quote, payer=str(payer.pubkey()), asset="usdt-solana", creates_ata=False
    )
    proof = dict(
        **row,
        **{k: link[k] for k in ("intent_id", "worker_id", "epoch", "payer")},
        request_sha256=item["request_sha256"],
        status=item["status"],
        checked_at=int(time.time()),
        lease_expires_at=lease.end,
        height=lease.block_height(),
        prior_outcome=None,
        result="matched",
        paid_raw=str(paid),
        reserved_raw=str(reserved),
        available_raw=str(available),
        expected_usdt_raw=accounting.TOTAL,
        treasury_usdt_raw=treasury["info"]["tokenAmount"]["amount"],
    )
    decisions = tmp_path / "decisions"
    decisions.mkdir(mode=0o700)
    paths = (decisions, tmp_path / "reservation", tmp_path / "binding", request, tmp_path / "proof")
    for pos, value in ((1, row), (2, link), (4, proof)):
        paths[pos].write_text(json.dumps(value))
    envelope = exercise_signer(tmp_path, payer, paths, monkeypatch)
    assert envelope.intent_id == terms.quote_id
    candidate = parse_signed_candidate(envelope.signed_transaction_base64)
    assert hashlib.sha256(candidate.message_bytes).hexdigest() == draft.message_digest
    assert await accounting.scalar(maker, "SELECT count(*) FROM reward_routes") == 1
    assert await accounting.scalar(maker, "SELECT count(*) FROM payout_delivery_intents") == 0
    return network, context, draft, envelope, lease.end
