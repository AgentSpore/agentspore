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
    handlers = []

    async def accept(reader, writer):
        handlers.append(asyncio.current_task())
        try:
            await asyncio.sleep(3600)
        finally:
            writer.close()

    server = await asyncio.start_server(accept, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    try:
        yield f"redis://127.0.0.1:{port}/0"
    finally:
        for task in handlers:
            task.cancel()
        await asyncio.gather(*handlers, return_exceptions=True)
        server.close()
        await server.wait_closed()


@pytest.fixture(scope="module")
def redis_url():
    with RedisContainer("redis:7-alpine") as container:
        yield f"redis://{container.get_container_host_ip()}:{container.get_exposed_port(6379)}/0"


@pytest.fixture
async def client_for():
    clients = []

    def make(url):
        clients.append(redis_client.create_redis(url))
        return clients[-1]

    yield make
    for client in clients:
        await client.aclose()


async def test_stalled_redis_command_fails_fast(stalled_redis_url, client_for):
    client = client_for(stalled_redis_url)
    started = time.monotonic()
    with pytest.raises(RedisError):
        await asyncio.wait_for(client.ping(), timeout=10)
    assert time.monotonic() - started < TIMEOUT_S * 4


@pytest.mark.skipif(not _HAS_TC, reason="testcontainers not installed")
async def test_idle_pubsub_listener_survives_request_timeout(redis_url, client_for):
    client = client_for(redis_url)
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


@pytest.mark.skipif(not _HAS_TC, reason="testcontainers not installed")
async def test_pubsub_still_usable_after_aclose(redis_url, client_for):
    client = client_for(redis_url)
    await client.aclose()
    async with client.pubsub() as pubsub:
        await pubsub.subscribe("chan")
        assert pubsub.subscribed


@pytest.mark.skipif(not _HAS_TC, reason="testcontainers not installed")
async def test_derived_client_pubsub_uses_no_timeout_pool(redis_url, client_for):
    parent = client_for(redis_url)
    derived = parent.client()
    try:
        assert derived.single_connection_client
        assert await derived.ping()
        async with derived.pubsub() as pubsub:
            await pubsub.subscribe("chan")
            assert pubsub.connection_pool is parent._pubsub_pool
            assert pubsub.connection.socket_timeout is None
    finally:
        await derived.aclose()


@pytest.mark.skipif(not _HAS_TC, reason="testcontainers not installed")
async def test_closing_derived_client_keeps_parent_listener_alive(redis_url, client_for):
    parent = client_for(redis_url)
    async with parent.pubsub() as pubsub:
        await pubsub.subscribe("chan")
        derived = parent.client()
        await derived.aclose()
        await parent.publish("chan", "still-here")
        await pubsub.get_message(timeout=5)  # subscribe confirmation
        message = await pubsub.get_message(timeout=5)
        assert message["data"] == "still-here"


@pytest.mark.parametrize(
    "build",
    [
        lambda: redis_client._Redis.from_url("redis://localhost:6379/0"),
        lambda: redis_client._Redis.from_pool(object()),
    ],
)
def test_alternate_constructors_are_rejected_with_pointer_to_create_redis(build):
    with pytest.raises(NotImplementedError, match="create_redis"):
        build()
