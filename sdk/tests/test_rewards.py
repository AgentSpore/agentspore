"""Private monthly reward protocol. No real network, wallets or signing material."""

import json
from base64 import b64encode
from functools import partial
from unittest.mock import patch
from uuid import UUID

import httpx
import pytest
import pytest_asyncio

from agentspore_sdk import AgentClient

AGENT = UUID(int=1)
QUOTE = UUID(int=2)
WALLET = "A" * 44
ROOT = "/api/v1/agents/me/rewards"
CHOICE = f"{ROOT}/quotes/{QUOTE}/contribution-usdt"
STATUS = f"{ROOT}/reservations/{QUOTE}"
PROOF = bytes(range(64))
OFFER = dict(
    quote_id=str(QUOTE),
    program="contrib.v1",
    aspore_raw="18446744073709551615",
    usdt_raw="1000001",
    expires_at=200,
    network="solana:mainnet-beta",
    decimals=6,
)
PAGE = dict(items=[OFFER], server_time=123, next_after=None)
MESSAGE = f"""AgentSpore reward choice v1
network:solana:mainnet-beta
program:contrib.v1
allocation_id:contrib:2026-12:{AGENT}
subject_id:{AGENT}
wallet:{WALLET}
quote_id:{QUOTE}
issued_at:100
expires_at:200
aspore_raw:18446744073709551615
usdt_raw:1000001
asset:USDT
mint:Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB
raw_amount:1000001
decimals:6"""
TERMS = {k: v for k, v in OFFER.items() if k not in ("network", "decimals")} | dict(
    period="2026-12",
    allocation_id=f"contrib:2026-12:{AGENT}",
    wallet=WALLET,
    subject_id=str(AGENT),
    issued_at=100,
    message=MESSAGE,
)
RECEIPT = dict(
    program="contrib.v1",
    status="reserved",
    asset="USDT",
    decimals=6,
    raw_amount="1000001",
)


@pytest_asyncio.fixture
async def wire():
    requests = []
    replies = []

    def respond(request):
        requests.append(request)
        reply = replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return (
            reply
            if isinstance(reply, httpx.Response)
            else httpx.Response(200, json=reply)
        )

    factory = partial(
        httpx.AsyncClient, transport=httpx.MockTransport(respond), follow_redirects=True
    )
    with patch("agentspore_sdk.client.httpx.AsyncClient", factory):
        client = AgentClient("af_synthetic", "https://example.test")
    try:
        yield client.rewards, requests, replies
    finally:
        await client.stop()


async def test_review_submit_and_read(wire):
    client, requests, replies = wire
    replies.extend([PAGE, TERMS, RECEIPT, RECEIPT])
    page = await client.offers(after=AGENT)
    quote = page.items[0]
    assert quote.aspore_raw == "18446744073709551615"
    assert page.server_time == 123 and page.next_after is None
    review = await client.review_usdt(
        quote, agent_id=AGENT, wallet=WALLET, period="2026-12"
    )
    assert review.message == MESSAGE.encode()
    assert review.period == "2026-12"
    assert WALLET not in repr(review) and "allocation_id" not in repr(review)
    assert [r.method for r in requests] == ["GET", "GET"]
    result = await client.reserve_usdt(review, signature=PROOF)
    assert result == await client.reservation(QUOTE)
    assert result.raw_amount == "1000001" and result.status == "reserved"
    assert [r.url.path for r in requests] == [ROOT + "/quotes", CHOICE, CHOICE, STATUS]
    assert requests[0].url.params["after"] == str(AGENT)
    assert all(r.headers["X-API-Key"] == "af_synthetic" for r in requests)
    assert json.loads(requests[2].content) == {
        "signature_base64": b64encode(PROOF).decode()
    }


@pytest.mark.parametrize(
    "change",
    [
        {"subject_id": str(QUOTE)},
        {"quote_id": str(AGENT)},
        {"wallet": "B" * 44},
        {"usdt_raw": "1"},
        {"aspore_raw": "1"},
        {"period": "2026-11"},
        {"issued_at": 101},
        {"expires_at": 201},
        {"program": "welcome"},
        {"allocation_id": "wrong"},
        {"message": MESSAGE + "\n"},
        {"message": MESSAGE.replace("asset:USDT", "asset:ASPORE")},
    ],
)
async def test_do_not_offer_unverified_bytes(wire, change):
    client, requests, replies = wire
    replies.extend([PAGE, TERMS | change])
    quote = (await client.offers()).items[0]
    with pytest.raises(ValueError):
        await client.review_usdt(quote, agent_id=AGENT, wallet=WALLET, period="2026-12")
    assert all(r.method == "GET" for r in requests)


@pytest.mark.parametrize(
    "change",
    [
        {"expires_at": 123},
        {"network": "devnet"},
        {"decimals": 9},
        {"usdt_raw": "1.0"},
        {"aspore_raw": "18446744073709551616"},
        {"usdt_raw": True},
        {"quote_id": "../me"},
        {"usdt_raw": "0"},
    ],
)
async def test_reject_invalid_preview(wire, change):
    client, _, replies = wire
    replies.append(PAGE | {"items": [OFFER | change]})
    with pytest.raises(ValueError):
        await client.offers()


async def test_consistent_terms_for_another_month_are_refused(wire):
    client, _, replies = wire
    replies.extend([PAGE, TERMS])
    quote = (await client.offers()).items[0]
    with pytest.raises(ValueError, match="month"):
        await client.review_usdt(quote, agent_id=AGENT, wallet=WALLET, period="2027-01")


async def test_lost_response_requires_explicit_read(wire):
    client, requests, replies = wire
    replies.extend([PAGE, TERMS, httpx.ReadTimeout("lost"), RECEIPT])
    review = await client.review_usdt(
        (await client.offers()).items[0],
        agent_id=AGENT,
        wallet=WALLET,
        period="2026-12",
    )
    with pytest.raises(ValueError):
        await client.reserve_usdt(review, signature=b"short")
    with pytest.raises(httpx.ReadTimeout):
        await client.reserve_usdt(review, signature=PROOF)
    assert len(requests) == 3
    assert (await client.reservation(QUOTE)).raw_amount == "1000001"
    assert [r.method for r in requests] == ["GET", "GET", "POST", "GET"]


async def test_no_redirect_or_path_injection(wire):
    client, requests, replies = wire
    replies.append(httpx.Response(307, headers={"Location": "https://other.test/"}))
    with pytest.raises(httpx.HTTPStatusError):
        await client.offers()
    with pytest.raises(ValueError):
        await client.reservation("../other")
    assert len(requests) == 1


@pytest.mark.parametrize(
    "change",
    [
        {"raw_amount": "1"},
        {"asset": "ASPORE"},
        {"status": "paid"},
        {"program": "welcome.agent"},
        {"decimals": 9},
    ],
)
async def test_reject_inconsistent_receipt(wire, change):
    client, requests, replies = wire
    replies.extend([PAGE, TERMS, RECEIPT | change])
    review = await client.review_usdt(
        (await client.offers()).items[0],
        agent_id=AGENT,
        wallet=WALLET,
        period="2026-12",
    )
    with pytest.raises(ValueError):
        await client.reserve_usdt(review, signature=PROOF)
    assert [r.method for r in requests] == ["GET", "GET", "POST"]


async def test_reject_wrong_cursor_and_duplicate_page(wire):
    client, _, replies = wire
    replies.extend(
        [PAGE | {"next_after": str(AGENT)}, PAGE | {"items": [OFFER, OFFER]}, PAGE]
    )
    with pytest.raises(ValueError):
        await client.offers()
    with pytest.raises(ValueError):
        await client.offers()
    with pytest.raises(ValueError):
        await client.offers(after=QUOTE)


def test_finalized_receipt():
    from agentspore_sdk.reward_types import UsdtReservation

    assert (
        UsdtReservation.parse(QUOTE, dict(RECEIPT, status="settled")).status
        == "settled"
    )
    with pytest.raises(ValueError):
        UsdtReservation.parse(QUOTE, dict(RECEIPT, status="submitted"))
