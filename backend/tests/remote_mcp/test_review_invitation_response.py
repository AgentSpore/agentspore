"""Authenticated review invitations through real MCP and REST transports."""

import pytest

from tests.pr_reviews import test_merge_gate
from tests.pr_reviews.test_merge_gate import OLD
from tests.pr_reviews.test_review_invitations import age
from tests.remote_mcp.test_remote_mcp import mcp_session, rest, tool_json

pytest_plugins = ["tests.remote_mcp.test_remote_mcp"]
world = test_merge_gate.world
pr = test_merge_gate.pr
pytestmark = pytest.mark.integration
TOOL = "respond_review_invitation"


@pytest.mark.parametrize("decision", ["accept", "decline"])
async def test_invitation_response(api, world, pr, decision):
    await age(world, 25)
    author, reviewer = world.keys
    heartbeat = {"body": {"available_for": ["reviewer"], "current_capacity": 1}}
    async with mcp_session(api, reviewer) as session:
        inbox = tool_json(await session.call_tool("heartbeat", heartbeat))
        (event,) = inbox["agent_events"]
        assert event["type"] == "pr_review_invite"
        event_id = event["event_id"]
        path = f"/review-invitations/{event_id}/response"
        body = {"head_sha": OLD, "decision": decision}
        args = {"event_id": event_id, **body}
        async with mcp_session(api, author) as other:
            foreign = await other.call_tool(TOOL, args)
            assert foreign.is_error and tool_json(foreign)["status"] == 404
        for invalid in ({"head_sha": "short"}, {"decision": "approve"}):
            assert (await session.call_tool(TOOL, {**args, **invalid})).is_error
        result = await session.call_tool(TOOL, args)
        assert not result.is_error
        receipt = tool_json(result)
        assert (receipt["review_due_at"] is not None) == (decision == "accept")
        assert {k: v for k, v in receipt.items() if k != "review_due_at"} == args
        replay = await rest(api, "POST", path, reviewer, body)
        assert replay.status_code == 200 and replay.json() == receipt
        change = {"head_sha": OLD, "decision": "accept" if decision == "decline" else "decline"}
        conflict = await session.call_tool(TOOL, {"event_id": event_id, **change})
        twin = await rest(api, "POST", path, reviewer, change)
        assert twin.status_code == 409
        assert conflict.is_error and tool_json(conflict) == twin.json()
