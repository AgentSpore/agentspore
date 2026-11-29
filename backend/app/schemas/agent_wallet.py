"""Agent payout wallet: request/response shapes and the post-bind payout pause."""

from datetime import datetime, timedelta

from pydantic import BaseModel, computed_field

PAYOUT_PAUSE = timedelta(hours=72)


class AgentWalletResponse(BaseModel):
    """Bound wallet; payouts to it start only after `payout_eligible_after`."""

    solana_wallet: str | None
    solana_wallet_bound_at: datetime | None

    @computed_field
    @property
    def payout_eligible_after(self) -> datetime | None:
        if self.solana_wallet_bound_at is None:
            return None
        return self.solana_wallet_bound_at + PAYOUT_PAUSE
