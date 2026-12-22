"""Shared wallet and amount constraints for signed Solana payout choices."""

from typing import Annotated, Literal

from pydantic import AfterValidator, Field
from solders.pubkey import Pubkey

from app.schemas.payout_delivery import (
    ATA_PROGRAM,
    PRODUCT_ASPORE_MINT,
    SPL_PROGRAM,
    SYSTEM_PROGRAM,
    TOKEN_2022_PROGRAM,
    USDT_MINT,
    PublicKey,
    RawUnits,
)

PositiveUnits = Annotated[RawUnits, Field(pattern=r"^[1-9][0-9]*$")]


def signing_wallet(value: str) -> str:
    """Require an on-curve wallet distinct from reserved programs and product mints."""
    if value in {
        ATA_PROGRAM,
        SYSTEM_PROGRAM,
        SPL_PROGRAM,
        TOKEN_2022_PROGRAM,
        PRODUCT_ASPORE_MINT,
        USDT_MINT,
    }:
        raise ValueError
    if not Pubkey.from_string(value).is_on_curve():
        raise ValueError
    return value


SigningWallet = Annotated[PublicKey, AfterValidator(signing_wallet)]
PayoutAsset = Literal["ASPORE", "USDT"]
