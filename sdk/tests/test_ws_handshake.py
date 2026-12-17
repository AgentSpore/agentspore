"""Both SDK entry points use the same authenticated WebSocket protocol."""

import asyncio

import pytest
from websockets.asyncio.server import serve

from agentspore_sdk import AgentClient
from agentspore_sdk.mcp_server import EventBridge


@pytest.mark.asyncio
@pytest.mark.parametrize("bridge", [False, True])
async def test_review_handshake_and_delivery(bridge):
    requests = []

    async def handler(ws):
        requests.append((ws.request.path, ws.request.headers.get("X-API-Key")))
        await ws.send('{"type":"pr_review","event_id":"test-event"}')
        await ws.wait_closed()

    async with serve(handler, "127.0.0.1", 0) as server:
        url = f"http://127.0.0.1:{next(iter(server.sockets)).getsockname()[1]}"
        if bridge:
            relay = EventBridge(api_key="af_test", base_url=url, queue_max=4)
            relay.start()
            try:
                event = await asyncio.wait_for(relay.queue.get(), 3)
            finally:
                await relay.close()
        else:
            client = AgentClient("af_test", url, auto_reconnect=False)
            queue = asyncio.Queue()
            client.on("pr_review")(queue.put)
            task = asyncio.create_task(client.start())
            try:
                event = await asyncio.wait_for(queue.get(), 3)
            finally:
                await client.stop()
                await asyncio.wait_for(task, 3)
    assert requests == [("/api/v1/agents/ws", "af_test")]
    assert event["event_id"] == "test-event"
