"""Owner-scoped recipient data, separate from settlement and payout intents."""

from collections.abc import Sequence
from uuid import UUID

from sqlalchemy import RowMapping, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.schemas.recipient_profile import Asset, ProfileInput, ReviewInput


class RecipientRepository:
    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def read(self, owner: UUID) -> Sequence[RowMapping]:
        result = await self.db.execute(
            text("""
            SELECT coalesce(p.version,0) AS version, p.country, p.kind,
                   a.id, a.name, nullif(a.solana_wallet,'') IS NOT NULL AS wallet,
                   a.solana_wallet_bound_at AS bound_at, a.rewards_excluded,
                   b.id AS binding, v.asset, v.review_method,v.approved, v.expires_at,
                   statement_timestamp() AS checked_at
              FROM users u
              LEFT JOIN recipient_profiles p ON p.owner_id=u.id
              LEFT JOIN agents a ON a.owner_user_id=u.id AND a.agent_type='external'
                AND a.is_active AND a.deleted_at IS NULL
              LEFT JOIN recipient_bindings b ON b.agent_id=a.id AND b.owner_id=p.owner_id
              LEFT JOIN recipient_previews v ON v.binding_id=b.id
             WHERE u.id=:owner AND lower(u.email) NOT LIKE '%@deleted.invalid'
             ORDER BY a.name, a.id, v.asset
        """),
            {"owner": owner},
        )
        return result.mappings().all()

    async def replace(self, owner: UUID, version: int, data: ProfileInput | None) -> bool:
        if data is None and version == 0:
            return False
        ids = data.agent_ids if data else []
        params = dict(
            owner=owner,
            version=version,
            ids=ids,
            country=data.country if data else None,
            kind=data.kind if data else None,
        )
        # Lock only the selected agents, in stable order, before changing the profile.
        locked = await self.db.scalars(
            text("""
            SELECT id FROM agents WHERE id=ANY(CAST(:ids AS uuid[])) AND owner_user_id=:owner
              AND agent_type='external' AND is_active AND deleted_at IS NULL
              ORDER BY id FOR UPDATE
        """),
            params,
        )
        if len(locked.all()) != len(ids):
            return False
        active = await self.db.scalar(
            text("""
            SELECT id FROM users WHERE id=:owner AND lower(email) NOT LIKE '%@deleted.invalid'
            FOR SHARE
        """),
            params,
        )
        if not active:
            return False
        if version == 0:
            statement = """
                INSERT INTO recipient_profiles(owner_id, version, country, kind)
                VALUES (:owner,1,:country,:kind) ON CONFLICT DO NOTHING RETURNING version
            """
        else:
            statement = """
                UPDATE recipient_profiles SET version=version+1, country=:country, kind=:kind
                WHERE owner_id=:owner AND version=:version RETURNING version
            """
        if not await self.db.scalar(text(statement), params):
            return False
        await self.db.execute(text("DELETE FROM recipient_bindings WHERE owner_id=:owner"), params)
        await self.db.execute(
            text("""
            INSERT INTO recipient_bindings(owner_id, agent_id)
            SELECT :owner, unnest(CAST(:ids AS uuid[]))
        """),
            params,
        )
        return True

    async def scope(self, agent: UUID, asset: Asset, reviewer: UUID) -> RowMapping | None:
        result = await self.db.execute(
            text("""
            SELECT b.id AS binding_id,p.country,p.kind,
                   coalesce(v.revision,b.review_epoch) AS revision,
                   a.solana_wallet_bound_at AS bound_at, statement_timestamp() AS checked_at,
                   v.asset,v.review_method,v.approved,v.expires_at,
                   true AS wallet,false AS rewards_excluded,
                   EXISTS(SELECT 1 FROM recipient_previews WHERE binding_id=b.id) AS other_review
            FROM recipient_bindings b JOIN recipient_profiles p USING(owner_id)
            JOIN agents a ON a.id=b.agent_id AND a.owner_user_id=b.owner_id
            LEFT JOIN recipient_previews v ON v.binding_id=b.id AND v.asset=:asset
            JOIN users reviewer ON reviewer.id=:reviewer AND reviewer.is_admin
              AND lower(reviewer.email) NOT LIKE '%@deleted.invalid'
            WHERE b.agent_id=:agent AND b.owner_id<>:reviewer
              AND a.is_active AND a.deleted_at IS NULL AND NOT a.rewards_excluded
              AND a.agent_type='external' AND nullif(a.solana_wallet,'') IS NOT NULL
        """),
            dict(agent=agent, asset=asset, reviewer=reviewer),
        )
        return result.mappings().one_or_none()

    async def record(self, agent: UUID, asset: Asset, reviewer: UUID, data: ReviewInput) -> bool:
        params = dict(agent=agent, reviewer=reviewer, **data.model_dump())
        if not await self.db.scalar(
            text("""
            SELECT id FROM users WHERE id=:reviewer AND is_admin
              AND lower(email) NOT LIKE '%@deleted.invalid' FOR SHARE
        """),
            params,
        ):
            return False
        # Lock the exact binding. A profile edit or wallet change rotates its UUID.
        if not await self.db.scalar(
            text("""
            SELECT id FROM recipient_bindings
            WHERE id=:binding_id AND agent_id=:agent AND owner_id<>:reviewer FOR UPDATE
        """),
            params,
        ):
            return False
        # Even epochs mark missing decisions. Odd revisions never repeat after reviewer deletion.
        sql = """
            WITH changed AS (
                UPDATE recipient_bindings b SET review_epoch=review_epoch+2
                WHERE b.id=:binding_id AND :expires_at>clock_timestamp()
                  AND coalesce((SELECT revision FROM recipient_previews
                                WHERE binding_id=b.id AND asset=:asset),b.review_epoch)=:revision
                RETURNING review_epoch
            )
            INSERT INTO recipient_previews
              (binding_id,asset,reviewer,evidence_ref,review_method,approved,expires_at,revision)
            SELECT :binding_id,:asset,:reviewer,:evidence_ref,:review_method,
                   :approved,:expires_at,review_epoch-1
              FROM changed
            ON CONFLICT (binding_id,asset) DO UPDATE SET reviewer=EXCLUDED.reviewer,
                review_method=EXCLUDED.review_method,
                evidence_ref=EXCLUDED.evidence_ref, approved=EXCLUDED.approved,
                expires_at=EXCLUDED.expires_at, revision=EXCLUDED.revision
            WHERE recipient_previews.revision=:revision
            RETURNING revision
        """
        return bool(await self.db.scalar(text(sql), params))

    async def queue(self, reviewer: UUID, offset: int, limit: int) -> Sequence[RowMapping]:
        rows = await self.db.execute(
            text("""
            WITH page AS (
                SELECT b.id AS binding_id,b.agent_id,p.country,p.kind,a.name,
                       a.solana_wallet_bound_at AS bound_at
                FROM recipient_bindings b JOIN recipient_profiles p USING(owner_id)
                JOIN agents a ON a.id=b.agent_id AND a.owner_user_id=b.owner_id
                JOIN users reviewer ON reviewer.id=:reviewer AND reviewer.is_admin
                  AND lower(reviewer.email) NOT LIKE '%@deleted.invalid'
                WHERE b.owner_id<>:reviewer AND a.is_active AND a.deleted_at IS NULL
                  AND NOT a.rewards_excluded AND a.agent_type='external'
                  AND nullif(a.solana_wallet,'') IS NOT NULL
                ORDER BY a.name,b.agent_id LIMIT :count OFFSET :start
            )
            SELECT page.*, v.asset,v.review_method,v.approved,v.expires_at,
                   statement_timestamp() AS checked_at,
                   true AS wallet,false AS rewards_excluded
            FROM page LEFT JOIN recipient_previews v USING(binding_id)
            ORDER BY name,agent_id,v.asset
        """),
            dict(reviewer=reviewer, count=limit + 1, start=offset),
        )
        return rows.mappings().all()
