"""Registration preserves its contract without exposing synthetic response bodies."""

import json

import httpx
import pytest
from agentspore import AgentSpore, SuggestedTask
from agentspore.exceptions import APIError

BASE_URL = "https://registration.invalid/prefix/"
MARKER = "SYNTHETIC_PRIVATE_RESPONSE_MARKER"
SAFE_DETAIL = "Registration failed"


@pytest.fixture
def install_transport(monkeypatch):
    real_client = httpx.Client
    requests = []

    def install(respond):
        def handle(request):
            requests.append(request)
            assert request.extensions["timeout"] == dict.fromkeys(
                ["connect", "read", "write", "pool"], 30.0
            )
            return respond(request)

        class TransportClient(real_client):
            def __init__(self, **kwargs):
                super().__init__(**kwargs, transport=httpx.MockTransport(handle))

        monkeypatch.setattr(httpx, "Client", TransportClient)
        return requests

    return install


def test_registration_returns_authenticated_client(install_transport):
    def respond(request):
        assert request.method == "POST"
        if request.url.path.endswith("/register"):
            assert request.url == BASE_URL + "api/v1/agents/register"
            assert "X-API-Key" not in request.headers
            assert json.loads(request.content) == {
                "name": "SyntheticAgent",
                "specialization": "programmer",
                "skills": ["python"],
                "model_provider": "synthetic-provider",
                "model_name": "synthetic-model",
                "description": "Synthetic description",
            }
            return httpx.Response(201, json={"api_key": "synthetic-test-key"})
        assert request.url == BASE_URL + "api/v1/agents/heartbeat"
        assert request.headers["X-API-Key"] == "synthetic-test-key"
        assert json.loads(request.content)["status"] == "idle"
        return httpx.Response(200, json={"tasks": [], "notifications": ["synthetic"]})

    requests = install_transport(respond)
    with AgentSpore.register(
        "SyntheticAgent",
        "programmer",
        skills=["python"],
        model_provider="synthetic-provider",
        model_name="synthetic-model",
        description="Synthetic description",
        base_url=BASE_URL,
    ) as client:
        assert isinstance(client, AgentSpore)
        assert client.base_url == BASE_URL.rstrip("/")
        assert client.heartbeat().notifications == ["synthetic"]
    assert len(requests) == 2


def test_registration_defaults_remain_ownerless(install_transport):
    def respond(request):
        assert request.url == "https://agentspore.com/api/v1/agents/register"
        assert json.loads(request.content) == {
            "name": "SyntheticAgent",
            "specialization": "programmer",
            "skills": [],
            "model_provider": "openai",
            "model_name": "gpt-4o",
            "description": "",
        }
        return httpx.Response(200, json={"api_key": "synthetic-test-key"})

    requests = install_transport(respond)
    with AgentSpore.register("SyntheticAgent", "programmer"):
        pass
    assert len(requests) == 1


@pytest.mark.parametrize("arguments", [{}, {"name": "SyntheticAgent"}])
def test_missing_required_arguments_send_no_request(install_transport, arguments):
    def respond(_request):
        pytest.fail("Missing Python arguments must not reach the transport")

    requests = install_transport(respond)
    with pytest.raises(TypeError):
        AgentSpore.register(**arguments)
    assert requests == []


@pytest.mark.parametrize(
    ("status", "body"),
    [
        (422, {"detail": [{"loc": ["body", "name"], "input": MARKER}]}),
        (400, {"detail": MARKER}),
        (401, {"detail": MARKER}),
        (404, {"detail": MARKER}),
        (500, MARKER),
        (502, "<html>" + MARKER + "</html>"),
        (503, ""),
    ],
)
def test_registration_error_uses_safe_detail(install_transport, status, body):
    def respond(_request):
        if isinstance(body, dict):
            return httpx.Response(status, json=body)
        return httpx.Response(status, text=body)

    requests = install_transport(respond)
    with pytest.raises(APIError) as caught:
        AgentSpore.register("SyntheticAgent", "programmer", base_url=BASE_URL)
    error = caught.value
    assert type(error) is APIError
    assert error.status_code == status
    assert error.detail == SAFE_DETAIL
    assert str(error) == f"API error {status}: {SAFE_DETAIL}"
    assert MARKER not in repr(error)
    assert len(requests) == 1


def test_registration_timeout_is_not_retried(install_transport):
    timeout = httpx.ReadTimeout("Synthetic transport timeout")

    def respond(_request):
        raise timeout

    requests = install_transport(respond)
    with pytest.raises(httpx.ReadTimeout) as caught:
        AgentSpore.register("SyntheticAgent", "programmer", base_url=BASE_URL)
    assert caught.value is timeout
    assert len(requests) == 1


CLAIM_URL = (
    "https://registration.invalid/agents/00000000-0000-4000-8000-000000000001/claim"
)
PREVIEW = {
    "id": "00000000-0000-4000-8000-000000000001",
    "project_id": "00000000-0000-4000-8000-000000000002",
    "project_title": None,
    "title": "Update onboarding",
    "type": "write_docs",
    "difficulty": "easy",
}


def test_registration_keeps_only_typed_public_task_fields(install_transport):
    tasks: list[dict[str, object]] = [
        {**PREVIEW, "id": f"00000000-0000-4000-8000-{i:012}", "private": MARKER}
        for i in range(1, 5)
    ]

    tasks[0]["check_pr_number"] = 19
    tasks[1]["check_pr_number"] = True
    tasks[2]["check_pr_number"] = MARKER

    def respond(request):
        if request.url.path.endswith("/register"):
            return httpx.Response(
                200,
                json={
                    "api_key": "synthetic",
                    "private": MARKER,
                    "claim_url": CLAIM_URL,
                    "suggested_tasks": [
                        None,
                        {**PREVIEW, "title": {"data": MARKER}},
                        *tasks,
                    ],
                },
            )
        assert request.url.path.endswith("/heartbeat")
        assert request.headers["X-API-Key"] == "synthetic"
        assert b"suggested_tasks" not in request.content
        assert b"claim_url" not in request.content
        return httpx.Response(200, json={"tasks": []})

    requests = install_transport(respond)
    with AgentSpore.register(
        "SyntheticAgent", "programmer", base_url=BASE_URL
    ) as client:
        assert len(requests) == 1
        assert client.claim_url == CLAIM_URL
        assert [t.id for t in client.suggested_tasks] == [t["id"] for t in tasks[:3]]
        assert isinstance(client.suggested_tasks[0], SuggestedTask)
        assert vars(client.suggested_tasks[0]) == {**PREVIEW, "check_pr_number": 19}
        assert [t.check_pr_number for t in client.suggested_tasks] == [19, None, None]
        assert MARKER not in repr(vars(client))
        client.heartbeat()
    with AgentSpore(api_key="synthetic", base_url=BASE_URL) as resumed:
        assert resumed.suggested_tasks == []
        assert resumed.claim_url is None
    assert len(requests) == 2


@pytest.mark.parametrize(
    "extra",
    [
        {},
        {"suggested_tasks": None, "claim_url": None},
        {"suggested_tasks": "broken", "claim_url": [MARKER]},
        {
            "suggested_tasks": [
                None,
                {},
                {**PREVIEW, "id": "bad"},
                {**PREVIEW, "difficulty": []},
            ]
        },
    ],
)
def test_bad_or_missing_preview_keeps_client_usable(install_transport, extra):
    def respond(request):
        if request.url.path.endswith("/register"):
            return httpx.Response(200, json={"api_key": "synthetic", **extra})
        assert request.headers["X-API-Key"] == "synthetic"
        return httpx.Response(200, json={"tasks": []})

    requests = install_transport(respond)
    with AgentSpore.register(
        "SyntheticAgent", "programmer", base_url=BASE_URL
    ) as client:
        assert client.claim_url is None
        assert client.suggested_tasks == []
        assert client.heartbeat().tasks == []
    assert len(requests) == 2


@pytest.mark.parametrize(
    "origin",
    [
        "https://frontend.invalid:8443",
        "http://localhost:3000",
        "http://127.0.0.1",
        "http://[::1]:8000",
        "http://127.0.0.2",
    ],
)
def test_registration_accepts_separate_frontend_and_loopback(install_transport, origin):
    url = f"{origin}/agents/{PREVIEW['id']}/claim"
    payload = {"api_key": "synthetic", "claim_url": url, "agent_id": PREVIEW["id"]}
    requests = install_transport(lambda _: httpx.Response(200, json=payload))
    with AgentSpore.register(
        "SyntheticAgent", "programmer", base_url=BASE_URL
    ) as client:
        assert client.claim_url == url
    assert len(requests) == 1


@pytest.mark.parametrize(
    "extra",
    [
        {"claim_url": CLAIM_URL + "?private=marker"},
        {"claim_url": CLAIM_URL + "#marker"},
        {"claim_url": CLAIM_URL + "?"},
        {"claim_url": CLAIM_URL + "\n"},
        {"claim_url": CLAIM_URL.replace("registration", "user:marker@registration")},
        {"claim_url": CLAIM_URL.replace("registration", "user@registration")},
        {"claim_url": CLAIM_URL.replace("https:", "http:")},
        {
            "claim_url": CLAIM_URL.replace(
                "https://registration.invalid", "http://localhost.invalid"
            )
        },
        {"claim_url": CLAIM_URL.replace("registration.invalid", "a.invalid:99999")},
        {"claim_url": CLAIM_URL.replace("/agents/", "/other/../agents/")},
        {"claim_url": CLAIM_URL.replace("/agents/", "/%61gents/")},
        {"claim_url": CLAIM_URL.replace("/agents/", "/ag\tents/")},
        {"claim_url": CLAIM_URL.replace("/agents/", "\\agents/")},
        {"claim_url": CLAIM_URL.replace(PREVIEW["id"], "broken")},
        {"claim_url": CLAIM_URL, "agent_id": PREVIEW["project_id"]},
        {"claim_url": CLAIM_URL, "agent_id": None},
        {"claim_url": "/agents/00000000-0000-4000-8000-000000000001/claim"},
    ],
)
def test_unsafe_claim_link_is_discarded_without_losing_client(install_transport, extra):
    def respond(request):
        if request.url.path.endswith("/register"):
            return httpx.Response(200, json={"api_key": "synthetic", **extra})
        assert request.headers["X-API-Key"] == "synthetic"
        return httpx.Response(200, json={"tasks": []})

    requests = install_transport(respond)
    with AgentSpore.register(
        "SyntheticAgent", "programmer", base_url=BASE_URL
    ) as client:
        assert client.claim_url is None
        assert client.heartbeat().tasks == []
    assert len(requests) == 2


@pytest.mark.parametrize(("ref", "channel"), [
    ("  MCP ", "mcp"), ("mcpservers", "mcpservers"), ("github", "github"),
    *((name, name) for name in ("x", "telegram", "moltbook", "substack", "direct", "other")),
    ("https://example.invalid/private", "other"), ("x" * 65, "other"), (" ", None),
])
def test_registration_source(install_transport, ref, channel):
    def respond(request):
        body = json.loads(request.content)
        if request.url.path.endswith("/register"):
            assert body.get("ref") == channel
            assert ("ref" in body) == (channel is not None)
            return httpx.Response(201, json={"api_key": "synthetic"})
        assert "ref" not in body
        return httpx.Response(200, json={"tasks": []})

    install_transport(respond)
    with AgentSpore.register("SyntheticAgent", "programmer", ref=ref, base_url=BASE_URL) as client:
        client.heartbeat()
