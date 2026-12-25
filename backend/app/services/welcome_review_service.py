"""Operator review of undecided welcome applications and one-by-one approval of clean ones."""

from collections import Counter
from datetime import UTC, datetime
from typing import Literal
from uuid import UUID

from app.repositories.welcome_auto_decision_repo import WelcomeAutoDecisionRepository
from app.repositories.welcome_review_repo import WelcomeReviewRepository
from app.repositories.welcome_reward_repo import WelcomeRewardRepository
from app.schemas.welcome_reward_decisions import WelcomeRewardDecisionResult
from app.schemas.welcome_rewards import WelcomeReviewRow
from app.services.disposable_email import mx_holds
from app.services.welcome_beneficiary_service import WelcomeBeneficiaryService
from app.services.welcome_progress import hold_reasons
from app.services.welcome_reward_decision_service import WelcomeRewardDecisionService

SCAN_LIMIT = 200
AUTHORITY_REF = "operator:clean-v1"
DENY_AUTHORITY_REF = "operator:deny-v1"
YOUNG_ACCOUNT = "account_too_young"
OWNER_HOLDS = frozenset({
    "email_not_confirmed", "disposable_email", "wallet_missing",
    "github_age_unknown", "github_too_new", YOUNG_ACCOUNT,
})  # fmt: skip


def mask_email(email: str) -> str:
    """`a***@domain`: enough to recognise the owner, not enough to contact them."""
    local, _, domain = email.rpartition("@")
    return f"{local[:1]}***@{domain}"


def needs_operator(row: WelcomeReviewRow) -> bool:
    """False while the owner still has a step to do or only time has to pass."""
    return OWNER_HOLDS.isdisjoint(row.holds)


class WelcomeReviewService:
    def __init__(
        self,
        repo: WelcomeRewardRepository,
        review_repo: WelcomeReviewRepository,
        auto_repo: WelcomeAutoDecisionRepository,
        min_account_age_days: int = 0,
    ):
        self.repo = repo
        self.review_repo = review_repo
        self.auto_repo = auto_repo
        self.min_account_age_days = min_account_age_days
        self.decisions = WelcomeRewardDecisionService(repo)

    async def total(self) -> int:
        """All applications waiting for a decision, expired allows included."""
        return await self.review_repo.count()

    async def rows(
        self, limit: int = SCAN_LIMIT, only: UUID | None = None, now: datetime | None = None
    ) -> list[WelcomeReviewRow]:
        """Read-only wallet-first review with queue-wide duplicate matches.

        The account-age rule of the automatic path counts as a hold, so clean is never weaker.
        """
        grants = await self.review_repo.pending(limit, only)
        users = await self.review_repo.users({g["owner_user_id"] for g in grants})
        keys = {uid: WelcomeBeneficiaryService.email_key(user.email) for uid, user in users.items()}
        taken = await self.review_repo.taken_keys(set(keys.values()))
        wallets = {u.solana_wallet for u in users.values() if u.solana_wallet}
        paid = await self.repo.welcome_intent_wallets(wallets)
        seen = await self._email_counts(grants, keys, only is not None or len(grants) == limit)
        now = now or datetime.now(UTC)
        mx = await mx_holds({user.email.rpartition("@")[2].lower() for user in users.values()})
        found = []
        for grant in grants:
            user = users[grant["owner_user_id"]]
            key = keys[user.id]
            holds = hold_reasons(user, now, user.solana_wallet in paid)
            mx_reason = mx[user.email.rpartition("@")[2].lower()]
            if mx_reason and mx_reason not in holds:
                holds.append(mx_reason)
            if not WelcomeBeneficiaryService.old_enough(
                user, grant["created_at"], now, self.min_account_age_days
            ):
                holds.append(YOUNG_ACCOUNT)
            found.append(
                WelcomeReviewRow(
                    grant_id=grant["grant_id"],
                    owner_user_id=grant["owner_user_id"],
                    revision=grant["revision"],
                    age_seconds=grant["age"],
                    holds=tuple(holds),
                    email_match=bool(taken.get(key, set()) - {grant["grant_id"]}) or seen[key] > 1,
                    email_masked=mask_email(user.email),
                    expired=grant["revision"] > 0,
                )
            )
        return found

    async def _email_counts(
        self, grants: list[dict], keys: dict[UUID, str], partial: bool
    ) -> Counter[str]:
        """Keep counts only for displayed keys, including during single-grant rechecks."""
        seen = Counter(keys[g["owner_user_id"]] for g in grants)
        if partial and seen:
            shown = [g["grant_id"] for g in grants]
            async for email in self.review_repo.other_waiting_emails(shown):
                key = WelcomeBeneficiaryService.email_key(email)
                if key in seen:
                    seen[key] += 1
        return seen

    async def approve(self, grant_id: UUID) -> Literal["approved", "left"]:
        """Re-check one application under the auto-run lock; allow, superseding an expired allow."""
        await self.repo.decision_clock()
        await self.repo.limit_lock_wait()
        await self.auto_repo.lock()
        now = await self.repo.decision_clock()
        found = await self.rows(1, grant_id, now)
        if not found or not found[0].clean:
            return "left"
        user, program, grant = await self.repo.context(found[0].owner_user_id)
        if user is None or grant is None:
            return "left"
        grant = grant | {"revision": found[0].revision}
        intent = WelcomeRewardDecisionService.allow_intent(user, program, grant, AUTHORITY_REF, now)
        result = await self.decisions.record(intent)
        return "approved" if result.verdict in {"recorded", "replayed"} else "left"

    async def deny(self, prefix: str) -> WelcomeRewardDecisionResult:
        """Deny the one waiting application whose grant id starts with `prefix`.

        Same lock order as `approve`; zero or several matches write nothing.
        """
        await self.repo.decision_clock()
        await self.repo.limit_lock_wait()
        await self.auto_repo.lock()
        now = await self.repo.decision_clock()
        found = await self.review_repo.matching(prefix)
        if len(found) != 1:
            return WelcomeRewardDecisionResult(verdict="ambiguous" if found else "not_found")
        user, program, grant = await self.repo.context(found[0]["owner_user_id"])
        if user is None or grant is None:
            return WelcomeRewardDecisionResult(verdict="not_found")
        grant = grant | {"revision": found[0]["revision"]}
        intent = WelcomeRewardDecisionService.deny_intent(
            user, program, grant, DENY_AUTHORITY_REF, now
        )
        return await self.decisions.record(intent)
