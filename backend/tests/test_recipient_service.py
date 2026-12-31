"""One approval must never spread across an owner's agents or across assets."""

from datetime import timedelta
from uuid import uuid4

import pytest
from sqlalchemy import text

from app.repositories.recipient_profile_repo import RecipientRepository
from app.schemas.recipient_profile import ProfileInput, ReviewInput
from app.services.recipient_profile import RecipientService
from tests.test_service_usage import usage_pg as usage_pg
from tests.test_service_usage import usage_world as usage_world

pytestmark = pytest.mark.integration


async def test_two_agents_share_profile_only(
    usage_world,  # noqa: F811 - pytest injects the imported world fixture by name
):
    world = usage_world
    reviewer = uuid4()
    first, second = world.agents
    async with world.maker.begin() as db:
        await db.execute(
            text("""
            INSERT INTO users (id,name,email,hashed_password,is_admin)
            VALUES (:reviewer,'Staff','staff@example.invalid','synthetic',true)
        """),
            {"reviewer": reviewer},
        )
        await db.execute(
            text("""
            UPDATE agents SET owner_user_id=:owner, solana_wallet=replace(id::text,'-',''),
                solana_wallet_bound_at=now()-interval '4 days'
        """),
            {"owner": world.owner},
        )
        service = RecipientService(RecipientRepository(db))
        data = ProfileInput(version=0, country="AM", kind="business", agent_ids=[first, second])
        await service.replace(world.owner, 0, data)
        scope = await service.scope(first, "USDT", reviewer)
        assert scope.bound_at and scope.bound_at < scope.checked_at
        await service.review(
            first,
            "USDT",
            reviewer,
            ReviewInput(
                binding_id=scope.binding_id,
                asset="USDT",
                revision=0,
                evidence_ref=uuid4(),
                approved=True,
                expires_at=scope.checked_at + timedelta(days=1),
            ),
        )
        agents = {a.id: a for a in (await service.read(world.owner)).agents}
        assert agents[first].selected and agents[second].selected
        assert agents[first].ASPORE == "policy_required"
        assert agents[first].USDT == "eligible_preview"
        assert agents[second].ASPORE == agents[second].USDT == "verification_required"
