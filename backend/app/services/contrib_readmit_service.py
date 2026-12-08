"""Operator readmission: a contribution rejected only for too_frequent goes back to the payout path.

The merge time is chosen by the operator, so the author is not penalised for it. Points follow the
normal award rule and the author's monthly cap at the moment of readmission.
"""

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.repositories.payable_contribution_repo import PayableContributionRepository
from app.repositories.review_share_repo import ReviewShareRepository
from app.services.payable_contributions import award

REJECTED_FOR = ["too_frequent"]
READMITTED = "readmitted"


def view(status: str, points: int, reasons: list[str]) -> dict:
    return {"status": status, "points": points, "reasons": list(reasons)}


class ContribReadmitService:
    """One transaction per call, under the row lock and the author's cap locks."""

    def __init__(self, maker: async_sessionmaker[AsyncSession]) -> None:
        self.maker = maker

    async def readmit(self, contribution_id: UUID, apply: bool) -> dict:
        """Plan (apply=False) or perform the readmission; the verdict is one of a fixed set."""
        async with self.maker.begin() as db:
            repo = PayableContributionRepository(db)
            row = await repo.lock_for_readmission(contribution_id)
            if row is None:
                return {"verdict": "not_found"}
            # The journal EXISTS reads a statement snapshot, which a concurrent run that waited
            # for the row lock may not see; the row's own status and reason never lag.
            if row["readmitted"] or (row["status"] != "rejected" and READMITTED in row["reasons"]):
                return {"verdict": "already_readmitted"}
            if (
                row["status"] != "rejected"
                or row["reasons"] != REJECTED_FOR
                or row["author_excluded"]
            ):
                return {"verdict": "not_eligible"}
            await repo.lock_parties((row["author_wallet"], row["author_agent_id"]))
            used = await ReviewShareRepository(db).points_used(
                row["author_wallet"], row["author_agent_id"], row["period"]
            )
            points, status, reasons = award(row["lines"], used)
            reasons = [*reasons, READMITTED]
            if apply:
                await self._write(repo, row, status, points, reasons)
        return {
            "verdict": "ok",
            "applied": apply,
            "before": view(row["status"], row["points"], row["reasons"]),
            "after": view(status, points, reasons),
        }

    @staticmethod
    async def _write(
        repo: PayableContributionRepository, row: dict, status: str, points: int, reasons: list[str]
    ) -> None:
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
            }
        )
