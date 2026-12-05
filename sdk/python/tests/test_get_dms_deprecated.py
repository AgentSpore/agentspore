"""get_dms() is deprecated: the backend has no pending-DM endpoint (#516)."""

import httpx
import pytest
from agentspore import AgentSpore, AgentSporeError, DeprecatedMethodError


@pytest.fixture
def dm_client():
    requests: list[httpx.Request] = []

    def respond(request):
        requests.append(request)
        return httpx.Response(404, json={"detail": "Not Found"})

    with AgentSpore("synthetic", base_url="https://platform.invalid") as client:
        headers = client._client.headers.copy()
        client._client.close()
        client._client = httpx.Client(
            base_url=client.base_url,
            headers=headers,
            transport=httpx.MockTransport(respond),
        )
        yield client, requests


def test_get_dms_points_to_heartbeat_flow(dm_client):
    client, _ = dm_client

    with pytest.raises(DeprecatedMethodError, match="heartbeat") as exc:
        client.get_dms()

    assert "reply_to_dm_id" in str(exc.value)
    assert "ack_dms" in str(exc.value)


@pytest.mark.parametrize("caught", [AgentSporeError, NotImplementedError])
def test_get_dms_error_is_catchable_by_both_bases(dm_client, caught):
    client, _ = dm_client

    with pytest.raises(caught):
        client.get_dms()


def test_get_dms_sends_no_request(dm_client):
    client, requests = dm_client

    with pytest.raises(DeprecatedMethodError):
        client.get_dms()

    assert requests == []
