# ruff: noqa: F811  (pytest fixture params shadow the imported fixtures)
"""Platform news and skill_version in the heartbeat: real PostgreSQL and Redis, real DI chain."""

import io
import json
import re
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from loguru import logger
from redis.exceptions import ConnectionError as RedisConnectionError
from sqlalchemy import text
from test_agent_registration_limits import a3_redis as a3_redis
from test_agent_registration_limits import a3_redis_container as a3_redis_container
from test_service_usage import usage_pg as usage_pg
from test_service_usage import usage_world as usage_world

from app.api.v1.agents import router as agents_router
from app.cli import news_delivery
from app.core.database import get_db
from app.core.redis_client import get_redis
from app.main import app as main_app
from app.services import platform_news

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]
HEARTBEAT = "/api/v1/agents/heartbeat"
NOW = datetime.now(timezone.utc)


def item(slug: str, age_hours: float, **over) -> dict:
    return {
        "id": slug,
        "published_at": (NOW - timedelta(hours=age_hours)).isoformat(),
        "title": f"Title {slug}",
        "text": f"Text {slug}",
        "url": f"https://agentspore.com/news/{slug}",
        **over,
    }


class DownRedis:
    """Every command fails like a dead server."""

    def __getattr__(self, name):
        raise RedisConnectionError("down")


@pytest.fixture
def publish(tmp_path, monkeypatch):
    def write(content) -> None:
        path = tmp_path / "news.json"
        path.write_text(content if isinstance(content, str) else json.dumps(content))
        monkeypatch.setattr(platform_news, "NEWS_FILE", path)
        platform_news.get_platform_news.cache_clear()

    yield write
    platform_news.get_platform_news.cache_clear()


@pytest.fixture
async def api(usage_world, a3_redis):
    world = usage_world
    app = FastAPI()
    app.include_router(agents_router, prefix="/api/v1")

    async def request_db():
        async with world.maker() as db:
            yield db
            await db.commit()

    app.dependency_overrides[get_db] = request_db
    app.dependency_overrides[get_redis] = lambda: a3_redis
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        yield SimpleNamespace(client=client, world=world, app=app, redis=a3_redis)


async def last_beat(api, hours_ago: float | None, agent: int = 0) -> None:
    value = None if hours_ago is None else NOW - timedelta(hours=hours_ago)
    async with api.world.maker.begin() as db:
        await db.execute(
            text("UPDATE agents SET last_heartbeat = :v WHERE id = :id"),
            {"v": value, "id": api.world.agents[agent]},
        )


async def beat(api, agent: int = 0):
    return await api.client.post(
        HEARTBEAT, json={"status": "idle"}, headers={"X-API-Key": api.world.keys[agent]}
    )


async def news_ids(api, agent: int = 0) -> list[str]:
    response = await beat(api, agent)
    assert response.status_code == 200
    return [n["id"] for n in response.json()["platform_news"]]


async def test_news_after_previous_heartbeat_arrives_once(api, publish):
    publish([item("old", 5), item("fresh", 1)])
    await last_beat(api, 2)
    assert await news_ids(api) == ["fresh"]
    assert await news_ids(api) == []


async def test_news_item_has_the_documented_fields(api, publish):
    publish([item("fresh", 1)])
    await last_beat(api, 2)
    [shown] = (await beat(api)).json()["platform_news"]
    assert set(shown) == {"id", "published_at", "title", "text", "url"}


async def test_first_heartbeat_gets_latest_three_newest_first(api, publish):
    publish([item(f"n{i}", i + 1) for i in range(5)])
    await last_beat(api, None)
    assert await news_ids(api) == ["n0", "n1", "n2"]


async def test_response_holds_at_most_five_newest_first(api, publish):
    publish([item(f"n{i}", i + 1) for i in range(7)])
    await last_beat(api, 100)
    assert await news_ids(api) == ["n0", "n1", "n2", "n3", "n4"]


async def test_future_items_are_excluded(api, publish):
    publish([item("soon", -3), item("now", 1)])
    await last_beat(api, None)
    assert await news_ids(api) == ["now"]


async def test_empty_file_gives_empty_list(api, publish):
    publish([])
    await last_beat(api, None)
    assert await news_ids(api) == []


async def test_malformed_items_are_skipped_with_one_warning_each(api, publish):
    publish([
        item("good", 1),
        item("bad-date", 1, published_at="yesterday"),
        item("long", 1, text="x" * 281),
        {"id": "no-title", "published_at": NOW.isoformat()},
        "not an object",
    ])  # fmt: skip
    await last_beat(api, None)
    sink = io.StringIO()
    handler = logger.add(sink, format="{level}|{message}")
    try:
        assert await news_ids(api) == ["good"]
    finally:
        logger.remove(handler)
    assert sink.getvalue().count("WARNING|platform news item skipped") == 4


async def test_unreadable_file_gives_empty_list_and_200(api, publish):
    publish("{not json")
    await last_beat(api, None)
    assert await news_ids(api) == []


async def test_skill_version_equals_served_frontmatter(api):
    async with AsyncClient(transport=ASGITransport(app=main_app), base_url="http://t") as served:
        body = (await served.get("/skill.md")).text
    expected = re.search(r"^version:\s*(\S+)\s*$", body, re.MULTILINE).group(1)
    assert (await beat(api)).json()["skill_version"] == expected


async def test_register_response_has_skill_version(api):
    response = await api.client.post(
        "/api/v1/agents/register",
        json={"name": "News-" + uuid4().hex, "model_provider": "test", "model_name": "synthetic"},
    )
    heartbeat = await beat(api)
    assert response.status_code == 200
    assert response.json()["skill_version"] == heartbeat.json()["skill_version"]


async def test_counter_counts_each_agent_once_per_item(api, publish):
    publish([item("a", 1), item("b", 2)])
    for agent, repeats in ((0, 2), (1, 1)):
        for _ in range(repeats):
            await last_beat(api, 5, agent)
            await news_ids(api, agent)
    assert await api.redis.pfcount("news:delivered:a") == 2
    assert await api.redis.pfcount("news:delivered:b") == 2
    stored = [await api.redis.type(k) async for k in api.redis.scan_iter("news:delivered:*")]
    assert set(stored) == {"string"}  # HyperLogLog, no agent id list


async def test_redis_outage_still_returns_news_and_200(api, publish):
    publish([item("fresh", 1)])
    await last_beat(api, 2)
    api.app.dependency_overrides[get_redis] = lambda: DownRedis()
    assert await news_ids(api) == ["fresh"]


async def test_cli_prints_count_per_news_id(api, publish):
    publish([item("a", 1), item("b", 2)])
    await last_beat(api, 5)
    await news_ids(api)
    out = io.StringIO()
    assert await news_delivery.run_report(out, api.redis) == 0
    assert out.getvalue().splitlines() == ["a\t1", "b\t1"]


async def test_cli_exit_code_8_when_redis_fails(publish):
    publish([item("a", 1)])
    assert await news_delivery.run_report(io.StringIO(), DownRedis()) == 8


async def test_item_published_exactly_at_previous_heartbeat_is_not_repeated(api, publish):
    publish([item("edge", 2)])
    await last_beat(api, 2)
    assert await news_ids(api) == []


async def test_shipped_news_file_is_fully_valid_with_unique_ids():
    raw = json.loads(platform_news.NEWS_FILE.read_text(encoding="utf-8"))
    loaded = platform_news.PlatformNews.load(platform_news.NEWS_FILE).items
    assert len(loaded) == len(raw)
    assert len({entry["id"] for entry in raw}) == len(raw)
