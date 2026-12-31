"""Private Solana contribution preview. No payment instructions."""

from datetime import datetime
from typing import Literal, Self
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, field_validator, model_validator

ReviewMethod = Literal["manual", "persona_sandbox"]
Kind = Literal["individual", "sole_trader", "business"]
Asset = Literal["ASPORE", "USDT"]
Status = Literal[
    "not_selected",
    "verification_required",
    "review_expired",
    "policy_required",
    "restricted",
    "wallet_missing",
    "wallet_paused",
    "eligible_preview",
]
# ISO 3166-1 alpha-2, from tzdata iso3166.tab. Inclusion never grants eligibility.
COUNTRIES = frozenset(
    """
AD AE AF AG AI AL AM AO AQ AR AS AT AU AW AX AZ BA BB BD BE BF BG BH BI BJ BL BM BN BO BQ
BR BS BT BV BW BY BZ CA CC CD CF CG CH CI CK CL CM CN CO CR CU CV CW CX CY CZ DE DJ DK DM
DO DZ EC EE EG EH ER ES ET FI FJ FK FM FO FR GA GB GD GE GF GG GH GI GL GM GN GP GQ GR GS
GT GU GW GY HK HM HN HR HT HU ID IE IL IM IN IO IQ IR IS IT JE JM JO JP KE KG KH KI KM KN
KP KR KW KY KZ LA LB LC LI LK LR LS LT LU LV LY MA MC MD ME MF MG MH MK ML MM MN MO MP MQ
MR MS MT MU MV MW MX MY MZ NA NC NE NF NG NI NL NO NP NR NU NZ OM PA PE PF PG PH PK PL PM
PN PR PS PT PW PY QA RE RO RS RU RW SA SB SC SD SE SG SH SI SJ SK SL SM SN SO SR SS ST SV
SX SY SZ TC TD TF TG TH TJ TK TL TM TN TO TR TT TV TW TZ UA UG UM US UY UZ VA VC VE VG VI
VN VU WF WS YE YT ZA ZM ZW
""".split()
)


class ProfileInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: int = Field(strict=True, ge=0, le=2**53 - 1)
    country: str
    kind: Kind
    agent_ids: list[UUID] = Field(max_length=100)

    @field_validator("country")
    @classmethod
    def known(cls, value: str) -> str:
        if value not in COUNTRIES:
            raise ValueError("Invalid country")
        return value

    @field_validator("agent_ids")
    @classmethod
    def unique(cls, value: list[UUID]) -> list[UUID]:
        if len(set(value)) != len(value):
            raise ValueError("Duplicate agent")
        return value


class AgentPreview(BaseModel):
    id: UUID
    name: str
    selected: bool
    ASPORE: Status
    USDT: Status

    @model_validator(mode="after")
    def consistent_selection(self) -> Self:
        if any((status == "not_selected") == self.selected for status in (self.ASPORE, self.USDT)):
            raise ValueError("Inconsistent recipient binding")
        return self


class RecipientProfile(BaseModel):
    version: int
    country: str | None
    kind: Kind | None
    agents: list[AgentPreview]


class ReviewInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    asset: Asset
    binding_id: UUID
    revision: int = Field(strict=True, ge=0, le=2**53 - 1)
    review_method: ReviewMethod = "persona_sandbox"
    evidence_ref: UUID

    approved: bool = Field(strict=True)
    expires_at: AwareDatetime

    @field_validator("evidence_ref")
    @classmethod
    def nonempty(cls, value: UUID) -> UUID:
        if not value.int:
            raise ValueError("Evidence required")
        return value


class ReviewScope(BaseModel):
    review_method: ReviewMethod
    asset: Asset
    binding_id: UUID
    country: str
    kind: Kind
    revision: int
    bound_at: datetime | None
    checked_at: datetime
    status: Status
    expires_at: datetime | None


class ReviewItem(BaseModel):
    agent_id: UUID
    name: str
    country: str
    kind: Kind
    ASPORE: Status
    USDT: Status


class ReviewQueue(BaseModel):
    items: list[ReviewItem]
    more: bool


class ReservePreview(BaseModel):
    model_config = ConfigDict(extra="forbid")
    quote_id: UUID
    agent_id: UUID
    asset: Asset


class PreviewReceipt(BaseModel):
    status: Literal["reserved_preview"] = "reserved_preview"
    asset: Asset
    amount_raw: str
