"""Validated, immutable values for the private monthly contribution pilot."""

import re
from dataclasses import dataclass, field
from typing import Any, Literal
from uuid import UUID

_USDT_MINT = "Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB"


def require_uuid(value: UUID) -> UUID:
    if not isinstance(value, UUID):
        raise ValueError("Expected a UUID")
    return value


def _identifier(value: object) -> UUID:
    if not isinstance(value, str) or str(UUID(value)) != value:
        raise ValueError("Invalid reward identifier")
    return UUID(value)


def _units(value: object) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[1-9][0-9]{0,19}", value):
        raise ValueError("Expected positive raw token units")
    if int(value) >= 2**64:
        raise ValueError("Token amount out of range")
    return value


def _time(value: object) -> int:
    if type(value) is not int or value < 0:
        raise ValueError("Invalid reward timestamp")
    return value


def _monthly(data: dict[str, Any]) -> None:
    if data.get("program") != "contrib.v1" or data.get("decimals") != 6:
        raise ValueError("Unexpected reward program or precision")


@dataclass(frozen=True)
class RewardQuote:
    quote_id: UUID
    aspore_raw: str
    usdt_raw: str
    expires_at: int

    @classmethod
    def parse(cls, row: object, now: int) -> "RewardQuote":
        if not isinstance(row, dict) or row.get("network") != "solana:mainnet-beta":
            raise ValueError("Unexpected reward network")
        _monthly(row)
        expires = _time(row.get("expires_at"))
        if expires <= now:
            raise ValueError("Expired reward quote")
        return cls(
            _identifier(row.get("quote_id")),
            _units(row.get("aspore_raw")),
            _units(row.get("usdt_raw")),
            expires,
        )


@dataclass(frozen=True)
class RewardPage:
    items: tuple[RewardQuote, ...]
    server_time: int
    next_after: UUID | None

    @classmethod
    def parse(cls, data: dict[str, Any], after: UUID | None) -> "RewardPage":
        rows = data.get("items")
        if not isinstance(rows, list) or len(rows) > 10:
            raise ValueError("Invalid reward page")
        now = _time(data.get("server_time"))
        items = tuple(RewardQuote.parse(row, now) for row in rows)
        previous = after
        for item in items:
            if previous is not None and item.quote_id <= previous:
                raise ValueError("Invalid reward order")
            previous = item.quote_id
        cursor = data.get("next_after")
        if cursor is None:
            return cls(items, now, None)
        if not items or _identifier(cursor) != items[-1].quote_id:
            raise ValueError("Invalid reward cursor")
        return cls(items, now, items[-1].quote_id)


@dataclass(frozen=True)
class UsdtReview:
    quote: RewardQuote
    agent_id: UUID
    wallet: str = field(repr=False)
    period: str
    issued_at: int
    message: bytes = field(repr=False)

    @classmethod
    def verify(
        cls, data: dict[str, Any], quote: RewardQuote, agent_id: UUID, wallet: str
    ) -> "UsdtReview":
        """Rebuild the v1 envelope locally before returning bytes to an external signer."""
        period = data.get("period")
        if not isinstance(period, str) or not re.fullmatch(
            r"20(2[6-9]|[3-9][0-9])-(0[1-9]|1[0-2])", period
        ):
            raise ValueError("Invalid contribution month")
        if not isinstance(wallet, str) or not re.fullmatch(
            r"[1-9A-HJ-NP-Za-km-z]{32,44}", wallet
        ):
            raise ValueError("Invalid wallet")
        issued = _time(data.get("issued_at"))
        if issued >= quote.expires_at:
            raise ValueError("Invalid offer window")
        allocation = f"contrib:{period}:{agent_id}"
        expected = dict(
            program="contrib.v1",
            allocation_id=allocation,
            subject_id=str(agent_id),
            wallet=wallet,
            quote_id=str(quote.quote_id),
            issued_at=issued,
            expires_at=quote.expires_at,
            aspore_raw=quote.aspore_raw,
            usdt_raw=quote.usdt_raw,
        )
        if any(data.get(k) != v for k, v in expected.items()):
            raise ValueError("Reward terms do not match")
        lines = ["AgentSpore reward choice v1", "network:solana:mainnet-beta"]
        lines.extend(f"{key}:{value}" for key, value in expected.items())
        lines.extend(
            [
                "asset:USDT",
                f"mint:{_USDT_MINT}",
                f"raw_amount:{quote.usdt_raw}",
                "decimals:6",
            ]
        )
        message = "\n".join(lines)
        if data.get("message") != message:
            raise ValueError("Reward message does not match")
        return cls(quote, agent_id, wallet, period, issued, message.encode())


@dataclass(frozen=True)
class UsdtReservation:
    quote_id: UUID
    raw_amount: str
    status: Literal["reserved", "settled"] = "reserved"

    @classmethod
    def parse(cls, quote_id: UUID, data: dict[str, Any]) -> "UsdtReservation":
        _monthly(data)
        if data.get("asset") != "USDT" or data.get("status") not in (
            "reserved",
            "settled",
        ):
            raise ValueError("Unexpected reservation receipt")
        return cls(quote_id, _units(data.get("raw_amount")), data["status"])
