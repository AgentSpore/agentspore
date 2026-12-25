"""Solana reward alternatives supplied by trusted accounting, never by a recipient."""

import re
from typing import Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator
from solders.pubkey import Pubkey
from solders.signature import Signature

from app.schemas.payout_delivery import PRODUCT_ASPORE_MINT, USDT_MINT, AllocationId
from app.schemas.solana_choice import PayoutAsset, PositiveUnits, SigningWallet

RewardProgram = Literal["welcome", "welcome.agent", "contrib.v1"]


class RewardKey(BaseModel):
    model_config = ConfigDict(strict=True, frozen=True, extra="forbid")
    program: RewardProgram
    allocation_id: AllocationId
    subject_id: UUID
    wallet: SigningWallet


class RewardOffer(RewardKey):
    """Both alternatives in millionths. Times are UTC Unix seconds."""

    quote_id: UUID
    aspore_raw: PositiveUnits
    usdt_raw: PositiveUnits
    issued_at: int = Field(ge=0)
    expires_at: int = Field(gt=0)

    @model_validator(mode="after")
    def check_window(self) -> Self:
        if self.expires_at <= self.issued_at:
            raise ValueError("empty reward choice window")
        return self

    def contribution_period(self) -> str | None:
        """Bind the accounting month to this agent using the worker's allocation format."""
        prefix, _, suffix = self.allocation_id.partition(":")
        period, _, identity = suffix.partition(":")
        if (
            self.program == "contrib.v1"
            and prefix == "contrib"
            and identity == str(self.subject_id)
            and re.fullmatch(CONTRIBUTION_PERIOD, period)
        ):
            return period
        return None

    def message(self, asset: PayoutAsset) -> bytes:
        mint = {"ASPORE": PRODUCT_ASPORE_MINT, "USDT": USDT_MINT}[asset]
        amount = self.aspore_raw if asset == "ASPORE" else self.usdt_raw
        return (
            "AgentSpore reward choice v1\nnetwork:solana:mainnet-beta\n"
            f"program:{self.program}\nallocation_id:{self.allocation_id}\n"
            f"subject_id:{self.subject_id}\nwallet:{self.wallet}\nquote_id:{self.quote_id}\n"
            f"issued_at:{self.issued_at}\nexpires_at:{self.expires_at}\n"
            f"aspore_raw:{self.aspore_raw}\nusdt_raw:{self.usdt_raw}\n"
            f"asset:{asset}\nmint:{mint}\nraw_amount:{amount}\ndecimals:6"
        ).encode()


class ComputedOffer(BaseModel):
    """An offer built from the accounting records, with the points behind its amounts."""

    model_config = ConfigDict(strict=True, frozen=True, extra="forbid")
    offer: RewardOffer
    points: int

    def summary(self) -> dict:
        """What the operator is shown; the wallet stays private."""
        shown = {"quote_id", "usdt_raw", "aspore_raw", "expires_at"}
        return self.offer.model_dump(mode="json", include=shown) | {"points": self.points}


class RewardSelection(BaseModel):
    """The client cannot set the amount, wallet, network or funding source."""

    model_config = ConfigDict(strict=True, frozen=True, extra="forbid")
    quote_id: UUID
    asset: PayoutAsset
    signature: bytes = Field(min_length=64, max_length=64, repr=False)

    def verifies(self, offer: RewardOffer) -> bool:
        """Bind the detached signature to the authoritative quote and wallet."""
        return self.quote_id == offer.quote_id and Signature.from_bytes(self.signature).verify(
            Pubkey.from_string(offer.wallet), offer.message(self.asset)
        )


CONTRIBUTION_PERIOD = r"^20(2[6-9]|[3-9][0-9])-(0[1-9]|1[0-2])$"


class RewardQuotePreview(BaseModel):
    """Display terms only. Never construct a signing message from this projection."""

    model_config = ConfigDict(strict=True, frozen=True, extra="forbid")
    quote_id: UUID
    program: Literal["contrib.v1"] = "contrib.v1"
    aspore_raw: PositiveUnits
    usdt_raw: PositiveUnits
    expires_at: int
    decimals: Literal[6] = 6
    network: Literal["solana:mainnet-beta"] = "solana:mainnet-beta"


class RewardQuotePage(BaseModel):
    model_config = ConfigDict(strict=True, frozen=True, extra="forbid")
    items: list[RewardQuotePreview]
    server_time: int
    next_after: UUID | None


class RewardReservationStatus(BaseModel):
    """Settled requires verified finalized transfer evidence."""

    model_config = ConfigDict(strict=True, frozen=True, extra="forbid")
    program: Literal["contrib.v1"] = "contrib.v1"
    status: Literal["reserved", "settled"] = "reserved"
    asset: Literal["USDT"] = "USDT"
    raw_amount: PositiveUnits
    decimals: Literal[6] = 6
