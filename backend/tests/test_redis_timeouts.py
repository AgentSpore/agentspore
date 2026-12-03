"""Redis client: stalled server fails fast; idle pub/sub listeners survive."""

import asyncio
import time

import pytest
from redis.exceptions import RedisError

from app.core import redis_client

try:
    from testcontainers.redis import RedisContainer

    _HAS_TC = True
except ImportError:
    _HAS_TC = False

TIMEOUT_S = 0.5


@pytest.fixture(autouse=True)
def short_timeout(monkeypatch):
    monkeypatch.setattr(redis_client, "REDIS_SOCKET_TIMEOUT_S", TIMEOUT_S)


@pytest.fixture
async def stalled_redis_url():
    """TCP server that accepts connections and never answers."""
    held = []

    async def accept(reader, writer):
        held.append(writer)
        await asyncio.sleep(3600)

    server = await asyncio.start_server(accept, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    yield f"redis://127.0.0.1:{port}/0"
    for w in held:
        w.close()
    server.close()


async def test_stalled_redis_command_fails_fast(stalled_redis_url):
    client = redis_client.create_redis(stalled_redis_url)
    started = time.monotonic()
    with pytest.raises(RedisError):
        await asyncio.wait_for(client.ping(), timeout=10)
    assert time.monotonic() - started < TIMEOUT_S * 4
    await client.aclose()


@pytest.mark.skipif(not _HAS_TC, reason="testcontainers not installed")
async def test_idle_pubsub_listener_survives_request_timeout():
    with RedisContainer("redis:7-alpine") as container:
        url = f"redis://{container.get_container_host_ip()}:{container.get_exposed_port(6379)}/0"
        client = redis_client.create_redis(url)
        async with client.pubsub() as pubsub:
            await pubsub.subscribe("chan")

            async def first_message():
                async for message in pubsub.listen():
                    if message["type"] == "message":
                        return message["data"]

            listener = asyncio.create_task(first_message())
            await asyncio.sleep(TIMEOUT_S * 3)
            assert not listener.done()
            await client.publish("chan", "late")
            assert await asyncio.wait_for(listener, timeout=5) == "late"
        assert await client.ping()
        await client.aclose()
