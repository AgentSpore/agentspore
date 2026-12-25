"""One disposable reservation through the review journal and offline USDT signer."""

import hashlib
import json
import time
from datetime import UTC, datetime
from importlib import import_module
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
import test_reward_accounting as accounting
from solders.hash import Hash
from solders.pubkey import Pubkey
from spl.token.instructions import get_associated_token_address
from sqlalchemy import text

from app.repositories.reward_reservation_repo import RewardReservationRepository
from app.schemas.payout_delivery import USDT_MINT, CompileRequest, SignedEnvelope
from app.schemas.reward_choice import RewardSelection
from app.services.contrib_choice_service import ContribChoiceService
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

    def cli(self, module, args, data):
        assert module == "payout_delivery"
        assert json.loads(data) == {"intent_id": self.context["intent_id"]}
        if args == ["attempt-show"]:
            return {"verdict": "not_found"}
        assert args == ["lease-show"]
        return {
            **self.context,
            "verdict": "found",
            "state": "claimed",
            "expires_at": datetime.fromtimestamp(self.end, UTC).isoformat(),
        }

    def block_height(self):
        return 950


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
    import_module("payout_signer.verified").approve(*paths)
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


async def test_invalid_stored_proof_stops_review(maker, offer, treasury):
    assert await accounting.run(maker, offer, treasury) == "issued"
    network = accounting.cli.load_network_config("")
    async with maker.begin() as db:
        assert await RewardReservationRepository(db).insert(offer, bytes(64))
    with httpx.Client(
        transport=httpx.MockTransport(lambda _: pytest.fail("unexpected RPC"))
    ) as client:
        async with maker.begin() as db:
            assert await compile_review(db, client, network, request_context(offer), FUNDED) is None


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
            value = {
                "owner": accounting.SPL_PROGRAM,
                "executable": False,
                "data": {"parsed": {"type": "account", "info": info}},
            }
            result = {
                "context": {"slot": 16 if problem == "lag" else 17},
                "value": None if problem == "missing" else value,
            }
        elif body["method"] == "isBlockhashValid":
            assert params == [context.recent_blockhash, options]
            result = {"context": {"slot": 17}, "value": problem != "hash"}
        elif body["method"] == "getBlockHeight":
            assert params == [options]
            result = 1000 if problem == "expired" else 950
        else:
            return base.handle_request(request)
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, "result": result})

    return httpx.MockTransport(respond)


async def test_review_checks_chain_before_handoff(maker, offer, treasury, signer):
    assert await accounting.run(maker, offer, treasury) == "issued"
    network = accounting.cli.load_network_config("")
    context = request_context(offer)
    selection = RewardSelection(
        quote_id=offer.quote_id,
        asset="USDT",
        signature=bytes(signer.sign_message(offer.message("USDT"))),
    )
    async with maker.begin() as db:
        chosen = await ContribChoiceService(db).select(offer.subject_id, selection, agent=True)
        assert chosen == "reserved"
    async with maker.begin() as db:
        await db.execute(text("SET TRANSACTION READ ONLY"))
        for problem in ("missing", "lag", "owner", "frozen", "hash", "expired", "rpc"):
            with httpx.Client(transport=review_rpc(offer, treasury, context, problem)) as client:
                assert await compile_review(db, client, network, context, FUNDED) is None, problem
    assert await accounting.scalar(maker, "SELECT count(*) FROM reward_routes") == 1
    assert await accounting.scalar(maker, "SELECT count(*) FROM payout_delivery_intents") == 0


async def exercise(maker, terms, treasury, signer, payer, tmp_path, monkeypatch):
    for package in ("payout-signer", "payout-orchestrator"):
        monkeypatch.syspath_prepend(
            str(Path(__file__).resolve().parents[2] / "ops" / package / "src")
        )
    assert await accounting.run(maker, terms, treasury) == "issued"
    network = accounting.cli.load_network_config("")
    context = request_context(terms)
    selection = RewardSelection(
        quote_id=terms.quote_id,
        asset="USDT",
        signature=bytes(signer.sign_message(terms.message("USDT"))),
    )
    with httpx.Client(transport=review_rpc(terms, treasury, context)) as client:
        async with maker.begin() as db:
            assert await compile_review(db, client, network, context, FUNDED) is None
            chosen = await ContribChoiceService(db).select(terms.subject_id, selection, agent=True)
            assert chosen == "reserved"
        async with maker.begin() as db:
            await db.execute(text("SET TRANSACTION READ ONLY"))
            assert await compile_review(db, client, network, context, FUNDED + 1) is None
            draft = await compile_review(db, client, network, context, FUNDED)
            assert draft is not None
            available, reserved = await RewardReservationRepository(db).pool_snapshot()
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
        result="matched",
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
