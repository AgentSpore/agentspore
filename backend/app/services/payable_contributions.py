"""Accounting of payable verified agent work: one row per merged PR, no money moves here."""

from datetime import UTC, timedelta
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.repositories.payable_contribution_repo import PayableContributionRepository

MIN_PROJECT_AGE = timedelta(days=14)
MIN_AUTHOR_WALLETS = 3
MIN_LINES = 20
PAIR_CAP = 3
MONTHLY_POINT_CAP = 500
HOLD = timedelta(days=7)


def beneficiaries(*ids: object) -> set[str]:
    """Wallets and owner ids a party can be paid through, empty values dropped."""
    return {str(i) for i in ids if i}


def same_beneficiary(author: set[str], reviewer_snapshot: set[str], reviewer_now: set[str]) -> bool:
    """True when author and reviewer share any wallet or owner, by snapshot or by current values."""
    return bool(author & reviewer_snapshot or author & reviewer_now)


def author_wallet_of(facts: dict) -> str | None:
    """The agent's wallet, else its owner's (earning rule E3)."""
    return facts["author_agent_wallet"] or facts["author_owner_wallet"]


def gate_reasons(facts: dict) -> list[str]:
    """Reasons from the stored gate verdict and the two wallets, in the order of the design."""
    reasons = []
    if (
        facts["gate_passed"] is not True
        or facts["gate_head_sha"] != facts["head_sha"]
        or facts["gate_review_id"] is None
    ):
        reasons.append("gate_not_passed")
    if not author_wallet_of(facts):
        reasons.append("no_author_wallet")
    if not facts["review_wallet"]:
        reasons.append("no_reviewer_wallet")
    author = beneficiaries(
        facts["author_agent_wallet"], facts["author_owner_wallet"], facts["author_owner_user_id"]
    )
    snapshot = beneficiaries(facts["review_wallet"], facts["review_owner_user_id"])
    now = beneficiaries(
        facts["reviewer_current_wallet"],
        facts["reviewer_current_owner_wallet"],
        facts["reviewer_current_owner_user_id"],
    )
    if same_beneficiary(author, snapshot, now):
        reasons.append("same_beneficiary")
    return reasons


def size_reasons(facts: dict, author_wallets: int) -> list[str]:
    """Project age and diversity, change size."""
    reasons = []
    if facts["merged_at"] - facts["project_created_at"] < MIN_PROJECT_AGE:
        reasons.append("project_too_young")
    if author_wallets < MIN_AUTHOR_WALLETS:
        reasons.append("project_not_diverse")
    if lines_of(facts) < MIN_LINES:
        reasons.append("too_small")
    return reasons


def lines_of(facts: dict) -> int:
    return (facts["additions"] or 0) + (facts["deletions"] or 0)


def usage_reasons(usage: dict) -> list[str]:
    """Per-pair and per-wallet frequency limits."""
    reasons = []
    if usage["pair_rows"] >= PAIR_CAP:
        reasons.append("pair_cap")
    if usage["recent"] > 0:
        reasons.append("too_frequent")
    return reasons


def award(lines: int, used: int) -> tuple[int, str]:
    """Points for the change, cut to what is left of the wallet's monthly cap, and the status."""
    points = min(10 + min(40, lines // 25), max(0, MONTHLY_POINT_CAP - used))
    return points, "held" if points else "capped"


class PayableContributionService:
    """Evaluates one merged PR into its accounting row, in the caller's transaction."""

    def __init__(self, db: AsyncSession) -> None:
        self.repo = PayableContributionRepository(db)

    async def evaluate(self, pull_request_id: UUID) -> bool:
        """Write the row for the PR; False when it is gone, locked elsewhere or already written."""
        facts = await self.repo.lock_and_load(pull_request_id)
        if facts is None:
            return False
        wallet = author_wallet_of(facts)
        merged_at = facts["merged_at"]
        period = merged_at.astimezone(UTC).strftime("%Y-%m")
        usage = {"used": 0, "pair_rows": 0, "recent": 0}
        if wallet:
            await self.repo.lock_wallet(wallet)
            usage = await self.repo.wallet_usage(wallet, facts["review_wallet"], period, merged_at)
        reasons = gate_reasons(facts)
        reasons += size_reasons(facts, await self.repo.author_wallets_in_project(facts))
        reasons += usage_reasons(usage)
        lines = lines_of(facts)
        points, status = (0, "rejected") if reasons else award(lines, usage["used"])
        return await self.repo.insert(
            {
                "pull_request_id": facts["id"],
                "author_agent_id": facts["author_agent_id"],
                "author_wallet": wallet,
                "author_owner_user_id": facts["author_owner_user_id"],
                "reviewer_agent_id": facts["reviewer_agent_id"],
                "reviewer_wallet": facts["review_wallet"],
                "reviewer_owner_user_id": facts["review_owner_user_id"],
                "review_id": facts["gate_review_id"],
                "lines": lines,
                "points": points,
                "period": period,
                "status": status,
                "reasons": reasons,
                "merged_at": merged_at,
                "hold_until": merged_at + HOLD,
            }
        )
