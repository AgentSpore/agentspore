"""Remote MCP usage counter: aggregate-only Redis hash per UTC day, over a real Redis."""

import asyncio
import io
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
import pytest_asyncio
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from redis.asyncio import Redis
from testcontainers.redis import RedisContainer

from app.cli import mcp_usage
from app.core.config import get_settings
from app.remote_mcp.auth import BearerKeyGuard
from app.remote_mcp.server import RemoteMcp
from app.remote_mcp.usage import UsageCounter
from tests.remote_mcp.test_remote_mcp import CALL, INIT, JSON_HEADERS, LIST, raw_post

pytest_plugins = ["tests.test_service_usage"]  # PostgreSQL template + seeded agents
pytestmark = [pytest.mark.integration, pytest.mark.asyncio]
NINETY_DAYS = 90 * 24 * 3600


def day_key(offset: int = 0) -> str:
    day = datetime.now(timezone.utc) - timedelta(days=offset)
    return f"mcp:usage:{day:%Y-%m-%d}"


def call(name: str) -> dict:
    return {**CALL, "params": {"name": name}}


@pytest.fixture(scope="module")
def redis_container():
    with RedisContainer("redis:7-alpine", mem_limit="64m", nano_cpus=100000000) as c:
        yield c


@pytest_asyncio.fixture
async def redis(redis_container):
    client = Redis(
        host=redis_container.get_container_host_ip(),
        port=int(redis_container.get_exposed_port(6379)),
        decode_responses=True,
    )
    await client.flushdb()
    yield client
    await client.aclose()


async def serve(maker, provider, monkeypatch):
    monkeypatch.setattr(get_settings(), "debug", False)
    remote = RemoteMcp(maker, provider)
    app = FastAPI()
    app.router.routes.append(remote.route)
    stop, started = asyncio.Event(), asyncio.Event()

    async def run():
        async with remote.session_manager.run():
            started.set()
            await stop.wait()

    task = asyncio.create_task(run())
    await started.wait()
    return SimpleNamespace(app=app, remote=remote, stop=stop, task=task)


@pytest_asyncio.fixture
async def world(usage_world, redis, monkeypatch):
    async def provider():
        return redis

    served = await serve(usage_world.maker, provider, monkeypatch)
    yield SimpleNamespace(app=served.app, remote=served.remote, key=usage_world.keys[0])
    served.stop.set()
    await served.task


async def post(world, payload, key=None):
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    response = await raw_post(world.app, headers, payload)
    await asyncio.gather(*world.remote.usage.pending)
    return response


async def counts(redis, offset: int = 0) -> dict[str, str]:
    return await redis.hgetall(day_key(offset))


async def test_t1_public_methods_count_with_auth_none(world, redis):
    await post(world, INIT)
    await post(world, LIST)
    assert await counts(redis) == {"initialize|-|none": "1", "tools/list|-|none": "1"}


async def test_t2_keyless_tool_call_is_401_and_counted_by_tool(world, redis):
    assert (await post(world, call("claim_task"))).status_code == 401
    assert await counts(redis) == {"tools/call|claim_task|none": "1"}


async def test_t3_invalid_key_and_unknown_tool(world, redis):
    assert (await post(world, call("list_tasks"), key="not-a-real-key")).status_code == 401
    await post(world, call("secret_tool_name"), key=world.key)
    assert await counts(redis) == {
        "tools/call|list_tasks|invalid": "1",
        "tools/call|other|valid": "1",
    }


async def test_t4_batch_counts_each_message(world, redis):
    await post(world, [LIST, {"jsonrpc": "2.0", "id": 6, "method": "ping"}])
    assert await counts(redis) == {"tools/list|-|none": "1", "ping|-|none": "1"}


async def test_t4_not_json_is_unparsed(world, redis):
    async with AsyncClient(
        transport=ASGITransport(app=world.app), base_url="http://agentspore.com"
    ) as c:
        await c.post("/api/v1/mcp", content=b"{not json", headers=JSON_HEADERS)
    await asyncio.gather(*world.remote.usage.pending)
    assert await counts(redis) == {"unparsed|-|none": "1"}


async def test_t5_unknown_method_is_other(world, redis):
    await post(world, {"jsonrpc": "2.0", "id": 5, "method": "evil/" + "x" * 50}, key=world.key)
    await post(world, {"jsonrpc": "2.0", "id": 6, "method": {}})
    assert await counts(redis) == {"other|-|valid": "1", "other|-|none": "1"}


class BrokenRedis:
    def pipeline(self, *args, **kwargs):
        raise ConnectionError("redis is down")


@pytest.mark.parametrize("broken", ["pipeline", "provider"])
async def test_t6_redis_failure_keeps_the_response(usage_world, monkeypatch, redis, broken):
    async def provider():
        if broken == "provider":
            raise ConnectionError("redis is down")
        return BrokenRedis()

    async def healthy():
        return None

    down = await serve(usage_world.maker, provider, monkeypatch)
    base = await serve(usage_world.maker, healthy, monkeypatch)
    try:
        failing = SimpleNamespace(app=down.app, remote=down.remote)
        reference = SimpleNamespace(app=base.app, remote=base.remote)
        for payload, key in [(LIST, None), (call("claim_task"), None), (LIST, usage_world.keys[0])]:
            got = await post(failing, payload, key)
            want = await post(reference, payload, key)
            assert (got.status_code, got.content) == (want.status_code, want.content)
    finally:
        for served in (down, base):
            served.stop.set()
            await served.task


async def test_t7_key_expires_within_ninety_days(world, redis):
    await post(world, LIST)
    assert 0 < await redis.ttl(day_key()) <= NINETY_DAYS


async def test_t8_cli_prints_days_fields_counts(redis):
    await redis.hset(day_key(), mapping={"tools/list|-|none": 3, "tools/call|other|valid": 1})
    await redis.hset(day_key(2), mapping={"initialize|-|none": 5})
    await redis.hset(day_key(9), mapping={"ping|-|none": 7})
    out = io.StringIO()
    assert await mcp_usage.run_report(out, 7, redis) == 0
    lines = out.getvalue().splitlines()
    today = day_key()[-10:]
    assert f"{today}\ttools/list|-|none\t3" in lines
    assert f"{today}\ttools/call|other|valid\t1" in lines
    assert f"{day_key(2)[-10:]}\tinitialize|-|none\t5" in lines
    assert not any("ping|-|none" in line for line in lines)


async def test_t8_cli_storage_failure_exits_8():
    out = io.StringIO()
    assert await mcp_usage.run_report(out, 1, BrokenReadRedis()) == 8


class BrokenReadRedis:
    async def hgetall(self, key):
        raise ConnectionError("down")


async def test_t8_cli_rejects_bad_days():
    assert mcp_usage.main(["--days", "0"], io.StringIO()) == 5


async def test_oversized_keyless_body_is_413_and_counted_unparsed(world, redis):
    async with AsyncClient(
        transport=ASGITransport(app=world.app), base_url="http://agentspore.com"
    ) as c:
        response = await c.post(
            "/api/v1/mcp", content=b" " * (BearerKeyGuard.MAX_PEEK_BYTES + 1), headers=JSON_HEADERS
        )
    await asyncio.gather(*world.remote.usage.pending)
    assert response.status_code == 413
    assert await counts(redis) == {"unparsed|-|none": "1"}


class AcceptingVerifier:
    async def verify_token(self, token):
        return SimpleNamespace(token=token)


async def test_valid_key_body_over_peek_limit_reaches_the_app_intact(redis):
    padding = "a" * (BearerKeyGuard.MAX_PEEK_BYTES + 60000)
    body = (
        b'{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"list_tasks",'
        b'"arguments":{"x":"' + padding.encode() + b'"}}}'
    )
    chunks = [body[i : i + 20000] for i in range(0, len(body), 20000)]
    incoming = iter(
        {"type": "http.request", "body": c, "more_body": i < len(chunks) - 1}
        for i, c in enumerate(chunks)
    )
    received = bytearray()

    async def inner(scope, receive, send):
        more = True
        while more:
            message = await receive()
            received.extend(message["body"])
            more = message["more_body"]

    async def provider():
        return redis

    async def receive():
        return next(incoming)

    async def send(message):
        raise AssertionError("the guard must not answer a valid key")

    usage = UsageCounter(provider, ["list_tasks"])
    guard = BearerKeyGuard(inner, AcceptingVerifier(), usage)
    scope = {"type": "http", "method": "POST", "headers": [(b"authorization", b"Bearer k")]}
    await guard(scope, receive, send)
    await asyncio.gather(*usage.pending)
    assert bytes(received) == body
    assert await counts(redis) == {"unparsed|-|valid": "1"}


@pytest.mark.parametrize("days", ["91", "800000", "0"])
async def test_t8_cli_caps_days_at_retention(days):
    assert mcp_usage.main(["--days", days], io.StringIO()) == 5
