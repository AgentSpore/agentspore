"""PostgreSQL boundaries for offline product deliveries, independent of service checks."""

import shutil
from uuid import uuid4

import pytest
import test_deploy_index_migration as flyway
import test_product_share_db as shares
from asyncpg.exceptions import CheckViolationError
from solders.pubkey import Pubkey
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

delivery_db = shares.delivery_db
marketplace_pg = shares.marketplace_pg
share_db = shares.share_db
offer = shares.offer
BASE = (
    "V112__payout_delivery_claims.sql",
    "V113__payout_delivery_attempts.sql",
    "V117__payout_delivery_confirmations.sql",
    "V135__welcome_intent_recipient_unique.sql",
    "V151__solana_usdt_delivery.sql",
    "R__payout_delivery_claim_identity.sql",
    "R__payout_delivery_attempt_identity.sql",
    "R__payout_delivery_confirmation_identity.sql",
)
INDEX = "V153__product_delivery_identity.sql"
GUARD = "R__product_delivery_integrity.sql"
INSERT = text("""
    INSERT INTO payout_delivery_intents
        (producer_namespace, allocation_id, genesis_hash, mint, program, source,
         destination, authority, fee_payer, recipient, decimals, raw_amount)
    VALUES (:ns, :allocation, :genesis, :mint, :program, :source,
            :destination, :payer, :fee_payer, :wallet, :decimals, :amount)
    RETURNING intent_id
""")
CLAIM = text("""
    INSERT INTO payout_delivery_claims(intent_id, epoch, state, worker_id, expires_at)
    VALUES (:id, 1, 'claimed', :worker, clock_timestamp() + interval '1 minute')
""")


async def migrate(maker, *names):
    async with maker.begin() as db:
        raw = await (await db.connection()).get_raw_connection()
        assert raw.driver_connection is not None
        for name in names:
            await raw.driver_connection.execute((shares.MIGRATIONS / name).read_text())


@pytest.fixture
async def indexed_db(share_db):
    await migrate(share_db, *BASE)
    engine = share_db.kw["bind"]
    async with engine.connect() as connection:
        direct = await connection.execution_options(isolation_level="AUTOCOMMIT")
        await direct.execute(text((shares.MIGRATIONS / INDEX).read_text()))
    return share_db


@pytest.fixture
async def intent_db(indexed_db):
    await migrate(indexed_db, GUARD, GUARD)
    return indexed_db


def identity(offer, asset="ASPORE"):
    payer = str(Pubkey.new_unique())
    return {
        "ns": "product.aspore.v1" if asset == "ASPORE" else "product.usdt.v1",
        "allocation": str(offer["share_id"]),
        "genesis": "5eykt4UsFv8P8NJdTREpY1vzqKqZKvdpKuc147dw2N9d",
        "mint": "5ZkjEjfDAPuSg7pRxCRJsJuZ8FByRSyAgAA8SLMMpump"
        if asset == "ASPORE"
        else "Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB",
        "program": "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb"
        if asset == "ASPORE"
        else "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA",
        "payer": payer,
        "fee_payer": payer,
        "wallet": offer["wallet"],
        "source": str(Pubkey.new_unique()),
        "destination": str(Pubkey.new_unique()),
        "decimals": 6,
        "amount": offer["aspore_raw"] if asset == "ASPORE" else offer["usdt_raw"],
    }


async def choose(db, offer, asset):
    await db.execute(text(shares.INSERT), offer)
    await db.execute(text(shares.CHOOSE), offer | {"asset": asset})


@pytest.mark.parametrize("asset", ["ASPORE", "USDT"])
async def test_exact_choice_admitted_but_unclaimable(intent_db, offer, asset):
    async with intent_db.begin() as db:
        await choose(db, offer, asset)
        intent = await db.scalar(INSERT, identity(offer, asset))
    with pytest.raises(IntegrityError, match="offline"):
        async with intent_db.begin() as db:
            await db.execute(CLAIM, {"id": intent, "worker": uuid4()})


@pytest.mark.parametrize(
    "field,value",
    [
        ("amount", "2"),
        ("mint", "1" * 32),
        ("decimals", 9),
        ("wallet", "1" * 32),
        ("genesis", "1" * 32),
        ("fee_payer", "1" * 32),
        ("allocation", "abc"),
        ("program", "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA"),
    ],
)
async def test_mismatch_refused(intent_db, offer, field, value):
    with pytest.raises(IntegrityError):
        async with intent_db.begin() as db:
            await choose(db, offer, "ASPORE")
            await db.execute(INSERT, identity(offer) | {field: value})


@pytest.mark.parametrize("selection", [None, "unselected", "USDT"])
async def test_missing_or_different_choice(intent_db, offer, selection):
    with pytest.raises(IntegrityError):
        async with intent_db.begin() as db:
            if selection == "USDT":
                await choose(db, offer, selection)
            elif selection:
                await db.execute(text(shares.INSERT), offer)
            await db.execute(INSERT, identity(offer))


async def test_scope_and_cross_asset_uniqueness(indexed_db, offer):
    async with indexed_db.begin() as db:
        await choose(db, offer, "ASPORE")
        await db.execute(INSERT, identity(offer))
        ordinary = await db.scalar(INSERT, identity(offer) | {"ns": "welcome"})
    with pytest.raises(IntegrityError, match="product_delivery_share_uidx"):
        async with indexed_db.begin() as db:
            await db.execute(INSERT, identity(offer, "USDT"))
    await migrate(indexed_db, GUARD)
    async with indexed_db.begin() as db:
        await db.execute(CLAIM, {"id": ordinary, "worker": uuid4()})


@pytest.mark.parametrize("claimed", [False, True])
async def test_upgrade_fails_closed(indexed_db, offer, claimed):
    async with indexed_db.begin() as db:
        if claimed:
            await choose(db, offer, "ASPORE")
        intent = await db.scalar(INSERT, identity(offer))
        if claimed:
            await db.execute(CLAIM, {"id": intent, "worker": uuid4()})
    with pytest.raises(CheckViolationError, match="Existing product delivery"):
        await migrate(indexed_db, GUARD)


@pytest.mark.integration
async def test_real_flyway_concurrent_index(share_db, marketplace_pg, tmp_path):
    name = "product_" + uuid4().hex
    await flyway.create_database(share_db.kw["bind"], name)
    (tmp_path / "V1__baseline.sql").write_text(
        "CREATE TABLE projects(id uuid PRIMARY KEY);"
        "CREATE TABLE users(id uuid PRIMARY KEY, solana_wallet varchar(44));"
    )
    for migration in (
        "V111__payout_delivery.sql",
        "R__payout_delivery_identity.sql",
        *BASE,
        "V152__product_revenue_shares.sql",
        "R__product_revenue_share_integrity.sql",
        INDEX,
        GUARD,
    ):
        shutil.copy(shares.MIGRATIONS / migration, tmp_path / migration)
    result = flyway.flyway_migrate(marketplace_pg, name, tmp_path)
    assert result.returncode == 0
    assert "Successfully applied" in result.stdout


@pytest.mark.parametrize(
    "role", ["mint", "other_mint", "wallet", "source", "destination", "program"]
)
async def test_authority_cannot_alias_token_roles(intent_db, offer, role):
    params = identity(offer)
    key = identity(offer, "USDT")["mint"] if role == "other_mint" else params[role]
    async with intent_db.begin() as db:
        await choose(db, offer, "ASPORE")
    with pytest.raises(IntegrityError, match="selected share"):
        async with intent_db.begin() as db:
            await db.execute(INSERT, params | {"payer": key, "fee_payer": key})


@pytest.mark.parametrize("asset", ["ASPORE", "USDT"])
@pytest.mark.parametrize("namespace", ["welcome", "welcome.agent", "contrib.v1"])
async def test_held_share_does_not_block_reward(intent_db, offer, asset, namespace):
    """The same recipient can still receive rewards with a one-row worker queue."""
    from app.repositories.payout_delivery_repo import PayoutDeliveryRepository
    from app.schemas.payout_delivery import ClaimRequest
    from app.services.payout_delivery_service import manage_claim

    async with intent_db.begin() as db:
        await choose(db, offer, asset)
        held = await db.scalar(INSERT, identity(offer, asset))
        # Force the reward to sort after the held share, independent of UUID generation.
        await db.execute(
            text(
                "ALTER TABLE payout_delivery_intents ALTER COLUMN intent_id "
                "SET DEFAULT 'ffffffff-ffff-ffff-ffff-ffffffffffff'::uuid"
            )
        )
        reward = await db.scalar(INSERT, identity(offer, "ASPORE") | {"ns": namespace})
        assert held < reward

    async with intent_db.begin() as db:
        repo = PayoutDeliveryRepository(db)
        assert await repo.list_phases(1) == [{"intent_id": reward, "phase": "unclaimed"}]
        worker = uuid4()
        for intent, verdict in [(held, "not_found"), (reward, "claimed")]:
            request = ClaimRequest(intent_id=intent, worker_id=worker, ttl_seconds=60)
            assert (await manage_claim(repo, "claim", request))["verdict"] == verdict
        assert await repo.list_phases(2) == [{"intent_id": reward, "phase": "claimed"}]


def test_product_migrations_have_exclusive_version_numbers():
    for name in (*BASE, INDEX, "V152__product_revenue_shares.sql"):
        if name.startswith("V"):
            version = name.split("__", 1)[0]
            assert sorted(p.name for p in shares.MIGRATIONS.glob(f"{version}__*.sql")) == [name]
