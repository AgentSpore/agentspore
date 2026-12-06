"""Accounting of payable verified agent work: one row per merged PR, no money moves here."""

from datetime import UTC, datetime, timedelta
from uuid import UUID

from loguru import logger
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.repositories.payable_contribution_repo import PayableContributionRepository
from app.repositories.review_share_repo import ReviewShareRepository

MIN_PROJECT_AGE = timedelta(days=14)
MIN_AUTHOR_WALLETS = 3
MIN_LINES = 20
BASE_POINTS = 10
MAX_BONUS_POINTS = 40
LINES_PER_BONUS_POINT = 25
PAIR_CAP = 3
MONTHLY_POINT_CAP = 500
HOLD = timedelta(days=7)
# Earning rule E6: PRs merged before this moment never earn.
D8_ENABLED_AT = datetime(2026, 12, 1, tzinfo=UTC)
BATCH = 200
REVIEW_SHARE_PERCENT = 20
# Reviewer share applies only to merges at or after this moment. G-13 superseded: it equals the D8
# start because no contribution row predates the accrual release, so none was evaluated without it.
REVIEW_SHARE_ENABLED_AT = D8_ENABLED_AT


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
    if facts["author_excluded"]:
        reasons.append("rewards_excluded")
    return reasons


def standing_reasons(curated: bool, project_age: timedelta, author_wallets: int) -> list[str]:
    """Project age and author diversity; the feed forecast and the evaluation share this rule.

    INVARIANT(G3): a curated project skips exactly these two rules (T-1) and nothing else.
    """
    if curated:
        return []
    reasons = []
    if project_age < MIN_PROJECT_AGE:
        reasons.append("project_too_young")
    if author_wallets < MIN_AUTHOR_WALLETS:
        reasons.append("project_not_diverse")
    return reasons


def size_reasons(facts: dict) -> list[str]:
    """Change size."""
    return ["too_small"] if lines_of(facts) < MIN_LINES else []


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


def award(lines: int, used: int) -> tuple[int, str, list[str]]:
    """Points cut to what is left of the wallet's monthly cap, the status and the cap reason."""
    base = BASE_POINTS + min(MAX_BONUS_POINTS, lines // LINES_PER_BONUS_POINT)
    points = min(base, max(0, MONTHLY_POINT_CAP - used))
    if not points:
        return 0, "capped", ["monthly_cap"]
    return points, "held", ["monthly_cap_partial"] if points < base else []


def share_award(author_points: int, used: int) -> tuple[int, str, list[str]] | None:
    """Reviewer share on top of the author's points, cut to what is left of the monthly cap.

    None when the share rounds to zero: nothing to hold, and no cap reason applies.
    """
    share = author_points * REVIEW_SHARE_PERCENT // 100
    if not share:
        return None
    points = min(share, max(0, MONTHLY_POINT_CAP - used))
    if not points:
        return 0, "capped", ["monthly_cap"]
    return points, "held", ["monthly_cap_partial"] if points < share else []


class PayableContributionService:
    """Evaluates one merged PR into its accounting row, in the caller's transaction."""

    def __init__(self, db: AsyncSession) -> None:
        self.repo = PayableContributionRepository(db)
        self.shares = ReviewShareRepository(db)

    async def evaluate(self, pull_request_id: UUID) -> bool:
        """Write the row for the PR; False when it is gone, locked elsewhere or already written."""
        facts = await self.repo.lock_and_load(pull_request_id)
        if facts is None:
            return False
        wallet = author_wallet_of(facts)
        merged_at = facts["merged_at"]
        period = merged_at.astimezone(UTC).strftime("%Y-%m")
        usage = {"used": 0, "pair_rows": 0, "recent": 0}
        parties = [(wallet, facts["author_agent_id"])]
        if facts["reviewer_agent_id"]:
            parties.append((facts["review_wallet"], facts["reviewer_agent_id"]))
        await self.repo.lock_parties(*parties)
        if wallet:
            usage = await self.repo.author_usage(facts, wallet, period)
            usage["used"] = await self.shares.points_used(wallet, facts["author_agent_id"], period)
        reasons = gate_reasons(facts)
        reasons += standing_reasons(
            facts["is_curated"],
            merged_at - facts["project_created_at"],
            await self.repo.author_wallets_in_project(facts),
        )
        reasons += size_reasons(facts)
        reasons += usage_reasons(usage)
        lines = lines_of(facts)
        points, status = 0, "rejected"
        if not reasons:
            points, status, reasons = award(lines, usage["used"])
        contribution_id = await self.repo.insert(
            {
                "pull_request_id": facts["id"],
                "project_id": facts["project_id"],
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
        if contribution_id and status == "held":
            await self._write_share(contribution_id, facts, points)
        return contribution_id is not None

    async def _write_share(self, contribution_id: UUID, facts: dict, author_points: int) -> None:
        """The reviewer's share of a held author row, in the same transaction.

        INVARIANT(G-staked-review): written with the author row under lock_parties, never later
        and apart; otherwise the share and the author row can diverge and the cap reads stale.
        """
        merged_at = facts["merged_at"]
        if merged_at < REVIEW_SHARE_ENABLED_AT or not facts["review_wallet"]:
            return
        period = merged_at.astimezone(UTC).strftime("%Y-%m")
        agent_id = facts["reviewer_agent_id"]
        if facts["reviewer_excluded"]:
            awarded = (0, "rejected", ["rewards_excluded"])
        else:
            used = await self.shares.points_used(facts["review_wallet"], agent_id, period)
            awarded = share_award(author_points, used)
        if awarded is None:
            return
        points, status, reasons = awarded
        stored = await self.shares.insert(
            {
                "contribution_id": contribution_id,
                "reviewer_agent_id": agent_id,
                "reviewer_wallet": facts["review_wallet"],
                "reviewer_owner_user_id": facts["review_owner_user_id"],
                "review_id": facts["gate_review_id"],
                "points": points,
                "period": period,
                "status": status,
                "reasons": reasons,
                "merged_at": merged_at,
                "hold_until": merged_at + HOLD,
            }
        )
        if not stored:
            logger.warning("review share already exists for contribution_id={}", contribution_id)


async def evaluate_new_prs(maker: async_sessionmaker[AsyncSession]) -> int:
    """Evaluate merged PRs that have no row, oldest merge first, one transaction per PR.

    An error stops the run so later PRs never overtake an earlier one (the caps depend on order).
    """
    async with maker() as db:
        ids = await PayableContributionRepository(db).unevaluated_ids(D8_ENABLED_AT, BATCH)
    written = 0
    for pull_request_id in ids:
        try:
            async with maker() as db, db.begin():
                written += await PayableContributionService(db).evaluate(pull_request_id)
        except Exception:
            logger.exception("payable evaluation failed for pull_request_id={}", pull_request_id)
            raise
    if written:
        logger.info("Payable contributions: evaluated {} PRs", written)
    return written
