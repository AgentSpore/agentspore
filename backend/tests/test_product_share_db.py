"""Direct PostgreSQL checks for a single recipient's immutable product share."""

from pathlib import Path
from uuid import uuid4

import pytest
import test_payout_delivery_db as delivery
from solders.keypair import Keypair
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

delivery_db = delivery.delivery_db
marketplace_pg = delivery.marketplace_pg

MIGRATIONS = Path(__file__).resolve().parents[2] / "db/migrations"
INSERT = """
    INSERT INTO product_revenue_shares
        (share_id, project_id, user_id, distribution_id, aspore_raw, usdt_raw)
    VALUES (:share_id, :project_id, :user_id, :distribution_id, :aspore_raw, :usdt_raw)
"""
CHOOSE = """
    UPDATE product_revenue_shares SET selected_asset = :asset, wallet = :wallet,
        choice_signature = :signature
    WHERE share_id = :share_id RETURNING selected_asset, wallet, selected_at
"""


@pytest.fixture
async def share_db(delivery_db):
    maker, _, _ = delivery_db
    async with maker.begin() as db:
        await db.execute(text("CREATE TABLE projects(id uuid PRIMARY KEY)"))
        await db.execute(text("CREATE TABLE users(id uuid PRIMARY KEY, solana_wallet varchar(44))"))
        connection = await db.connection()
        raw = await connection.get_raw_connection()
        assert raw.driver_connection is not None
        for name in (
            "V152__product_revenue_shares.sql",
            "R__product_revenue_share_integrity.sql",
        ):
            await raw.driver_connection.execute((MIGRATIONS / name).read_text())
    return maker


@pytest.fixture
async def offer(share_db):
    params = {
        "share_id": uuid4(),
        "project_id": uuid4(),
        "user_id": uuid4(),
        "distribution_id": uuid4(),
        "aspore_raw": "18446744073709551615",
        "usdt_raw": "1",
        "wallet": str(Keypair().pubkey()),
        "asset": "USDT",
        "signature": bytes(range(64)),
    }
    async with share_db.begin() as db:
        await db.execute(text("INSERT INTO projects VALUES (:project_id)"), params)
        await db.execute(text("INSERT INTO users VALUES (:user_id, :wallet)"), params)
    return params


async def test_unique_recipient_per_distribution(share_db, offer):
    async with share_db.begin() as db:
        await db.execute(text(INSERT), offer)
    with pytest.raises(IntegrityError):
        async with share_db.begin() as db:
            await db.execute(text(INSERT), offer | {"share_id": uuid4()})


@pytest.mark.parametrize("invalid", ["0", "01", "-1", "1.5", "18446744073709551616"])
@pytest.mark.parametrize("field", ["aspore_raw", "usdt_raw"])
async def test_only_canonical_positive_raw_units(share_db, offer, field, invalid):
    with pytest.raises(IntegrityError):
        async with share_db.begin() as db:
            await db.execute(text(INSERT), offer | {field: invalid})


async def test_cannot_preselect(share_db, offer):
    sql = """
        INSERT INTO product_revenue_shares
          (share_id, project_id, user_id, distribution_id, aspore_raw, usdt_raw,
           selected_asset, wallet, selected_at, choice_signature)
        VALUES (:share_id, :project_id, :user_id, :distribution_id, :aspore_raw, :usdt_raw,
                :asset, :wallet, now(), :signature)
    """
    with pytest.raises(IntegrityError):
        async with share_db.begin() as db:
            await db.execute(text(sql), offer)


@pytest.mark.parametrize("asset", ["ASPORE", "USDT"])
async def test_selection_freezes_current_wallet(share_db, offer, asset):
    async with share_db.begin() as db:
        await db.execute(text(INSERT), offer)
        result = await db.execute(text(CHOOSE), offer | {"asset": asset})
        row = result.one()
        assert (row.selected_asset, row.wallet) == (asset, offer["wallet"])
        assert row.selected_at is not None
        await db.execute(text("UPDATE users SET solana_wallet = NULL"))
        assert await db.scalar(text("SELECT wallet FROM product_revenue_shares")) == offer["wallet"]
    with pytest.raises(IntegrityError, match="immutable"):
        async with share_db.begin() as db:
            await db.execute(text(CHOOSE), offer)


@pytest.mark.parametrize(
    "change",
    [
        CHOOSE.replace("WHERE", ", usdt_raw='2' WHERE"),
        CHOOSE.replace(":asset", "'USD'"),
        CHOOSE.replace("WHERE", ", selected_at=now() WHERE"),
        "UPDATE product_revenue_shares SET selected_asset='USDT'",
        "DELETE FROM product_revenue_shares",
        "TRUNCATE product_revenue_shares",
    ],
)
async def test_reject_rewrite_or_incomplete_selection(share_db, offer, change):
    async with share_db.begin() as db:
        await db.execute(text(INSERT), offer)
    with pytest.raises(IntegrityError):
        async with share_db.begin() as db:
            await db.execute(text(change), offer)


@pytest.mark.parametrize("registered", [None, "malformed", "rebound"])
async def test_reject_unbound_stale_or_invalid_wallet(share_db, offer, registered):
    if registered == "rebound":
        registered = str(Keypair().pubkey())
    async with share_db.begin() as db:
        await db.execute(text(INSERT), offer)
        await db.execute(text("UPDATE users SET solana_wallet=:value"), {"value": registered})
    if registered == "malformed":
        offer["wallet"] = registered
    with pytest.raises(IntegrityError):
        async with share_db.begin() as db:
            await db.execute(text(CHOOSE), offer)


@pytest.mark.parametrize("signature", [None, bytes(63), bytes(65)], ids=["null", "short", "long"])
async def test_exact_signature_length_required(share_db, offer, signature):
    async with share_db.begin() as db:
        await db.execute(text(INSERT), offer)
    with pytest.raises(IntegrityError):
        async with share_db.begin() as db:
            await db.execute(text(CHOOSE), offer | {"signature": signature})
