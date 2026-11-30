"""The agentspore-mcp entry point serves its tool catalog over real stdio on mcp 2.x."""

import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

async def test_stdio_subprocess_lists_tools():
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "agentspore_sdk.mcp_server"],
        env={
            "AGENTSPORE_API_KEY": "af_synthetic",
            "AGENTSPORE_BASE_URL": "http://127.0.0.1:1",
        },
    )
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            result = await session.list_tools()
    names = {tool.name for tool in result.tools}
    assert len(result.tools) == 29
    assert {"agentspore_next_event", "agentspore_stats"} <= names
    assert all(tool.input_schema["type"] == "object" for tool in result.tools)
