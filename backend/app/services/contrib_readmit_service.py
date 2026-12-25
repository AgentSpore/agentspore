"""Operator readmission: a contribution rejected only for too_frequent goes back to the payout path.

The merge time is chosen by the operator, so the author is not penalised for it. The same goes for
a rejection only for pair_cap whose reviewer is a platform agent (rewards_excluded): such reviews
no longer count toward the limit. Points follow the normal award rule and the author's monthly cap
at the moment of readmission.
"""

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.repositories.contrib_payout_repo import ContribPayoutRepository
from app.repositories.payable_contribution_repo import PayableContributionRepository
from app.repositories.review_share_repo import ReviewShareRepository
from app.repositories.reward_reservation_repo import RewardReservationRepository
from app.services.payable_contributions import award

REASON_TIMING = "operator_merge_timing"
REASON_PLATFORM_REVIEWER = "platform_reviewer_pair_cap"
READMITTED = "readmitted"


def readmission_reason(row: dict) -> str | None:
    """Why this rejected row may be readmitted; None when it may not."""
    if row["status"] != "rejected" or row["author_excluded"]:
        return None
    if row["reasons"] == ["too_frequent"]:
        return REASON_TIMING
    if row["reasons"] == ["pair_cap"] and row["reviewer_excluded"]:
        return REASON_PLATFORM_REVIEWER
    return None


def view(status: str, points: int, reasons: list[str]) -> dict:
    return {"status": status, "points": points, "reasons": list(reasons)}


class ContribReadmitService:
    """One transaction per call, under the admission, row and author cap locks."""

    def __init__(self, maker: async_sessionmaker[AsyncSession]) -> None:
        self.maker = maker

    async def readmit(self, contribution_id: UUID, apply: bool) -> dict:
        """Plan (apply=False) or perform the readmission; the verdict is one of a fixed set."""
        async with self.maker.begin() as db:
            # Reservations and approvals hold this lock too. Take it before any row lock, so the
            # reserved month cannot appear between the check below and the write.
            await ContribPayoutRepository(db).lock()
            repo = PayableContributionRepository(db)
            row = await repo.lock_for_readmission(contribution_id)
            if row is None:
                return {"verdict": "not_found"}
            # The journal EXISTS reads a statement snapshot, which a concurrent run that waited
            # for the row lock may not see; the row's own status and reason never lag.
            if row["readmitted"] or (row["status"] != "rejected" and READMITTED in row["reasons"]):
                return {"verdict": "already_readmitted"}
            reason = readmission_reason(row)
            if reason is None:
                return {"verdict": "not_eligible"}
            await repo.lock_parties((row["author_wallet"], row["author_agent_id"]))
            if reason == REASON_PLATFORM_REVIEWER and await self._has_close_neighbour(repo, row):
                return {"verdict": "not_eligible"}
            used = await ReviewShareRepository(db).points_used(
                row["author_wallet"], row["author_agent_id"], row["period"]
            )
            points, status, reasons = award(row["lines"], used)
            reasons = [*reasons, READMITTED]
            # A signed monthly alternative fixes the allocation even with the API turned off.
            if points > 0 and await RewardReservationRepository(db).contribution_terms(
                row["author_agent_id"], row["period"]
            ):
                return {
                    "verdict": "reservation_review",
                    "applied": False,
                    "period": row["period"],
                    "proposed_points": points,
                }
            if apply:
                await self._write(repo, row, (status, points, reasons), reason)
        return {
            "verdict": "ok",
            "applied": apply,
            "before": view(row["status"], row["points"], row["reasons"]),
            "after": view(status, points, reasons),
        }

    @staticmethod
    async def _has_close_neighbour(repo: PayableContributionRepository, row: dict) -> bool:
        """A counted row of the author within the 6-hour window: spacing still applies."""
        facts = {
            "merged_at": row["merged_at"],
            "author_agent_id": row["author_agent_id"],
            "review_wallet": None,
            "reviewer_agent_id": None,
        }
        usage = await repo.author_usage(facts, row["author_wallet"], row["period"])
        return usage["recent"] > 0

    @staticmethod
    async def _write(
        repo: PayableContributionRepository,
        row: dict,
        outcome: tuple[str, int, list[str]],
        reason: str,
    ) -> None:
        status, points, reasons = outcome
        if not await repo.readmit(row["id"], status, points, reasons):
            raise RuntimeError("readmission matched no rejected row")
        await repo.record_readmission(
            {
                "contribution_id": row["id"],
                "previous_status": row["status"],
                "previous_reasons": row["reasons"],
                "previous_points": row["points"],
                "new_status": status,
                "new_points": points,
                "reason": reason,
            }
        )
