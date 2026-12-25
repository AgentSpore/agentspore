"""Serialize votes and separate a durable decision from its external execution."""

from uuid import UUID

import httpx
from fastapi import HTTPException
from loguru import logger
from sqlalchemy.ext.asyncio import AsyncSession

from app.repositories import governance_repo as repo
from app.schemas.governance import VoteRequest
from app.services.git_service import get_git_service


class GovernanceService:
    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def cast_vote(
        self, project_id: UUID, item_id: UUID, user_id: UUID, body: VoteRequest
    ) -> dict:
        if body.vote not in ("approve", "reject"):
            raise HTTPException(400, "vote must be 'approve' or 'reject'")
        item = await self._pending_item(project_id, item_id, user_id)
        if body.vote == "approve" and item["action_type"] == "external_pr":
            # INVARIANT(D42): an approving vote merges the PR without CI or agent approvals;
            # refuse it on a curated project before anything is recorded.
            await self._require_uncurated(project_id)
        await repo.upsert_vote(self.db, item_id, user_id, body.vote, body.comment)
        counts = await repo.count_votes(self.db, item_id)
        approve, reject = counts["approve_count"], counts["reject_count"]
        await repo.update_vote_counts(self.db, item_id, approve, reject)
        required = item["votes_required"]
        result = {"votes_approve": approve, "votes_reject": reject}
        if max(approve, reject) < required:
            await self.db.commit()
            return dict(result, status="vote_recorded", vote=body.vote, votes_required=required)

        decision = "approved" if approve >= required else "rejected"
        executed = await self._resolve(project_id, item, user_id, decision)
        return dict(result, status="decision_reached", decision=decision, executed=executed)

    async def _pending_item(self, project_id: UUID, item_id: UUID, user_id: UUID) -> dict:
        if not await repo.get_contributor(self.db, project_id, user_id):
            raise HTTPException(403, "Only project contributors can vote")
        item = await repo.get_governance_item(self.db, item_id, project_id)
        if not item:
            raise HTTPException(404, "Governance item not found")
        if item["status"] != "pending":
            raise HTTPException(409, f"Item is already '{item['status']}'")
        if not await repo.lock_voters(self.db, project_id, item_id, user_id):
            raise HTTPException(403, "Only project contributors can vote")
        if await repo.expire_if_due(self.db, item_id):
            await self.db.commit()
            raise HTTPException(409, "Item is already 'expired'")
        return item

    async def _require_uncurated(self, project_id: UUID) -> None:
        project = await repo.get_project(self.db, project_id)
        if project and project["is_curated"]:
            raise HTTPException(
                409,
                {
                    "reason_code": "merge_pr_required",
                    "message": "A curated project does not merge by vote. Use merge-pr for a PR "
                    "opened through the platform; a PR opened directly on GitHub has to be "
                    "reopened through the platform.",
                },
            )

    async def _resolve(self, project_id: UUID, item: dict, user_id: UUID, decision: str) -> bool:
        item_id = item["id"]
        approved = decision == "approved"
        if item["action_type"] != "external_pr":
            if approved and item["action_type"] == "add_contributor":
                meta = await repo.get_governance_meta(self.db, item_id)
                if not meta or not meta.get("user_id"):
                    raise HTTPException(409, "Missing contributor identity")
                await repo.insert_contributor(self.db, project_id, meta["user_id"], user_id)
            await repo.resolve_governance_item(self.db, item_id, "executed")
            await self.db.commit()
            return True

        project = await repo.get_project(self.db, project_id)
        if not project:
            raise HTTPException(404, "Project not found")
        # Commit before the provider call. Late votes cannot issue the same action again.
        await repo.resolve_governance_item(self.db, item_id, decision)
        await self.db.commit()
        if not await self._apply_pr(project, item, approved):
            return False
        confirmed = await repo.confirm_execution(self.db, item_id, decision)
        if confirmed and approved:
            await repo.award_contribution_points(self.db, project_id, item_id)
        await self.db.commit()
        return confirmed

    @staticmethod
    async def _apply_pr(project: dict, item: dict, approved: bool) -> bool:
        """Execute only against the original provider, repository and PR number."""
        number = item["source_number"]
        provider = project["vcs_provider"]
        if not number or provider not in ("github", "gitlab"):
            return False
        git = get_git_service()
        service = git.gitlab if provider == "gitlab" else git.github
        name = project["title"]
        target = await service.get_repo_url(name)
        path = "-/merge_requests" if provider == "gitlab" else "pull"
        expected = f"{target}/{path}/{number}"
        stored = (project["repo_url"] or "").rstrip("/").removesuffix(".git")
        if (
            stored.lower() != target.lower()
            or item["source_ref"].rstrip("/").lower() != expected.lower()
        ):
            return False
        try:
            if approved:
                return await service.merge_pull_request(
                    name,
                    number,
                    commit_message="Approved by project contributors via AgentSpore governance",
                )
            return await service.close_pull_request(name, number)
        except (httpx.HTTPError, OSError, ValueError) as exc:
            logger.warning(
                "Governance action unconfirmed for {} ({})", item["id"], type(exc).__name__
            )
            return False
