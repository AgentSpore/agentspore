"""One private ledger, disposable signer, in-memory Solana and Telegram transports."""

from contextlib import redirect_stderr
from importlib import import_module
from io import BytesIO, StringIO
from pathlib import Path
from urllib.parse import parse_qs

import httpx
import pytest
import test_reward_settlement as settlement
from sqlalchemy import event, text
from sqlalchemy.ext.asyncio import async_sessionmaker
from sqlalchemy.orm import sessionmaker

from app.repositories.reward_reservation_repo import RewardReservationRepository
from app.services.reward_attempt_service import RewardAttemptService

pytestmark = pytest.mark.integration
usage_pg = settlement.usage_pg
usage_world = settlement.usage_world
world = settlement.world
funded = settlement.funded
offer = settlement.offer
signer = settlement.signer
treasury = settlement.treasury
payer = settlement.payer
maker = settlement.maker
ROOT = Path(__file__).resolve().parents[2]


def restricted(maker, role):
    sessions = sessionmaker()
    statements = {
        "quote": "SET LOCAL ROLE reward_quote_writer",
        "reserve": "SET LOCAL ROLE reward_reservation_writer",
        "settle": "SET LOCAL ROLE reward_settlement_writer",
    }

    @event.listens_for(sessions, "after_begin")
    def select_role(session, transaction, connection):
        if not transaction.nested:
            connection.exec_driver_sql(statements[role])
            assert not connection.exec_driver_sql(
                "SELECT rolsuper FROM pg_roles WHERE rolname=current_user"
            ).scalar_one()

    return async_sessionmaker(maker.kw["bind"], sync_session_class=sessions, expire_on_commit=False)


def check_alert(verdict, tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "ops/payout-alerts/src"))
    pilot = import_module("payout_orchestrator.pilot")
    parse = import_module("payout_alerts.parse")
    relay = import_module("payout_alerts.relay")
    telegram = import_module("payout_alerts.telegram")
    journal = StringIO()
    with redirect_stderr(journal):
        pilot.report_dispatch("submitted")
        assert not journal.getvalue()
        pilot.report_dispatch(verdict)
    entry = {"_SYSTEMD_UNIT": "payout-orchestrator.service", "MESSAGE": journal.getvalue()}
    body = parse.alert_text(entry)
    assert body == "alert=dispatch_unconfirmed verdict=pending"
    calls = []

    def telegram_stub(request, timeout):
        assert request.host == "api.telegram.org"
        calls.append(parse_qs(request.data.decode()))
        if len(calls) == 1:
            raise TimeoutError("offline")
        return BytesIO(b'{"ok":true}')

    sender = telegram.TelegramSender("offline", "1", "TEST", opener=telegram_stub)
    cursor = tmp_path / "cursor"
    delays = []
    worker = relay.Relay(sender.send, cursor, sleep=delays.append)
    worker.process(("event-1", body))
    worker.process(("event-2", body))
    assert delays == [2]
    assert calls == [{"chat_id": ["1"], "text": [f"TEST {body}"]}] * 2
    assert relay.read_cursor(cursor) == "event-2"


async def test_restricted_payout_rehearsal(
    maker, offer, signer, payer, treasury, tmp_path, monkeypatch
):
    async with maker.begin() as db:
        raw = await (await db.connection()).get_raw_connection()
        await raw.driver_connection.execute((ROOT / "db/permissions/reward_roles.sql").read_text())
    quote = restricted(maker, "quote")
    reserve = restricted(maker, "reserve")
    settle = restricted(maker, "settle")
    assert await settlement.accounting.run(quote, offer, treasury) == "issued"
    assert await settlement.accounting.choose(reserve, offer, signer) == "reserved"
    flow = settlement.flow
    context = flow.request_context(offer)
    network = settlement.accounting.cli.load_network_config("")
    with httpx.Client(transport=flow.review_rpc(offer, treasury, context)) as rpc:
        service = RewardAttemptService(settle, rpc, network)
        preparation = await service.prepare(offer.quote_id, context.worker_id, flow.FUNDED)
        assert not isinstance(preparation, str), preparation
        assert (
            await service.prepare(offer.quote_id, context.worker_id, flow.FUNDED) == "attempt_open"
        )
    signed = await flow.sign_reserved(
        settle, offer, treasury, payer, tmp_path, monkeypatch, context
    )
    pilot = settlement.Pilot(settle, offer, treasury, signed)
    assert pilot.draft == preparation[0]
    with pilot.client:
        pilot.send_failure = httpx.ReadTimeout("simulated lost response")
        pilot.block_height = 10**9
        verdict = await pilot.dispatch()
        assert verdict == "pending"
        check_alert(verdict, tmp_path, monkeypatch)
        assert await pilot.dispatch() == "already_dispatched"
        assert pilot.sent == [pilot.signature]
        pilot.receipt = pilot.landed(received=int(offer.usdt_raw) - 1)
        assert await pilot.service.reconcile(offer.quote_id) == "receipt_mismatch"
        async with settle() as db:
            assert await RewardReservationRepository(db).funding_snapshot() == (0, 5_250_000, 0)
        pilot.receipt = pilot.landed()
        assert await pilot.service.reconcile(offer.quote_id) == "settled"
        assert await pilot.service.reconcile(offer.quote_id) == "settled"
        assert await settlement.count(pilot, "reward_usdt_outcomes") == 1
        async with settle() as db:
            assert await RewardReservationRepository(db).funding_snapshot() == (0, 0, 5_250_000)
        async with maker() as db:
            assert await db.scalar(text("SELECT count(*) FROM payout_delivery_intents")) == 0
