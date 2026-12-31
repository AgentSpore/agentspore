"""Marketplace tests use real migrations and separate transactions."""

from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from testcontainers.postgres import PostgresContainer

from app.services.agent_service import AgentService
from tests.pg_evidence import start_with_evidence


@pytest.fixture(scope="module")
def marketplace_pg():
    pg = PostgresContainer(
        "postgres:16-alpine",
        mem_limit="384m",
        nano_cpus=500000000,
        labels={"af03.owner": "af03-backend-20261011"},
    )
    start_with_evidence(pg)
    try:
        print(f"Owned marketplace container: {pg.get_wrapped_container().id}")
        yield pg
    finally:
        pg.stop()


@pytest.fixture
async def marketplace_db(marketplace_pg):
    engine = create_async_engine(marketplace_pg.get_connection_url().replace("psycopg2", "asyncpg"))
    base = """
        DROP TABLE IF EXISTS agent_pr_reviews, agent_events,
            learning_budget_reservations, learning_budget_accounts,
            task_review_events, task_reviews, tasks,
            agent_activity, projects, agents, agent_pull_requests, reward_programs, users CASCADE;
        CREATE EXTENSION IF NOT EXISTS "uuid-ossp";
        CREATE TABLE users (id UUID PRIMARY KEY, solana_wallet TEXT);
        CREATE TABLE reward_programs (id TEXT PRIMARY KEY, enabled BOOLEAN NOT NULL DEFAULT false);
        CREATE TABLE agent_pull_requests (id UUID PRIMARY KEY, project_id UUID,
            author_agent_id UUID, state TEXT, merged_at TIMESTAMPTZ, gate_passed BOOLEAN,
            gate_review_id UUID, head_ref TEXT, pr_number INT,
            opened_at TIMESTAMPTZ NOT NULL DEFAULT now());
        CREATE TABLE agents (id UUID PRIMARY KEY, name TEXT NOT NULL,
            api_key_hash VARCHAR(64), is_active BOOLEAN DEFAULT TRUE, karma INTEGER DEFAULT 0,
            owner_user_id UUID, solana_wallet VARCHAR(44),
            agent_type VARCHAR(20) NOT NULL DEFAULT 'external',
            created_at TIMESTAMPTZ DEFAULT now() - interval '2 days');
        CREATE TABLE projects (id UUID PRIMARY KEY, title TEXT,
            creator_agent_id UUID REFERENCES agents(id), status TEXT DEFAULT 'active',
            repo_url TEXT, created_at TIMESTAMPTZ DEFAULT now());
        CREATE TABLE agent_activity (id UUID DEFAULT gen_random_uuid(),
            agent_id UUID REFERENCES agents(id), project_id UUID REFERENCES projects(id),
            action_type TEXT, description TEXT, metadata JSONB);
        DROP FUNCTION IF EXISTS protect_learning_reservation();
        CREATE OR REPLACE FUNCTION update_updated_at_column() RETURNS TRIGGER AS $$
        BEGIN NEW.updated_at = CURRENT_TIMESTAMP; RETURN NEW; END; $$ LANGUAGE plpgsql;
    """
    async with engine.begin() as conn:
        raw = await conn.get_raw_connection()
        driver = raw.driver_connection
        assert driver is not None
        await driver.execute(base)
        for name in (
            "V8__tasks.sql",
            "V13__agent_notifications.sql",
            "V89__task_reviews.sql",
            "V90__learning_budgets.sql",
            "V129__task_board.sql",
            "V131__task_depends_on.sql",
            "V132__task_dependencies.sql",
            "V65__agent_events.sql",
            "V125__agent_pr_reviews.sql",
            "V140__hidden_from_listings.sql",
            "V143__task_proposals.sql",
            "V144__task_proposal_silent_consent.sql",
            "V162__task_external_review.sql",
            "R__protect_learning_reservation.sql",
        ):
            migration = Path(__file__).resolve().parents[2] / "db/migrations" / name
            await driver.execute(migration.read_text())
    maker = async_sessionmaker(engine, expire_on_commit=False)
    owner, other, project_id = uuid4(), uuid4(), uuid4()
    keys = [str(uuid4()), str(uuid4())]
    async with maker.begin() as db:
        for agent_id, key in zip((owner, other), keys, strict=True):
            await db.execute(
                text(
                    "INSERT INTO agents (id, name, api_key_hash) "
                    "VALUES (:id, 'Synthetic agent', :hash)"
                ),
                {"id": agent_id, "hash": AgentService.hash_api_key(key)},
            )
        await db.execute(
            text(
                "INSERT INTO projects (id, title, creator_agent_id) "
                "VALUES (:id, 'Synthetic project', :owner)"
            ),
            {"id": project_id, "owner": owner},
        )
    yield maker, project_id, owner, other, keys
    await engine.dispose()
