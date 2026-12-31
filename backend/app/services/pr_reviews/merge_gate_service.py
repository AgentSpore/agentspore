"""Merge-pr: refuse drafts and unapproved curated PRs; the verdict on the rest decides payment."""

from uuid import UUID

from fastapi import Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.repositories.pr_reviews.merge_gate_repo import MergeGateRepository
from app.schemas.merge_gate import Gate, MergePrResponse
from app.services.activity_feed import ActivityFeed, get_activity_feed
from app.services.git_service import GitService, get_git_service
from app.services.github_merge_checks import (
    DraftPullRequestError,
    GitHubMergeChecks,
    GitHubUnavailableError,
    PullRequestNotOpenError,
)
from app.services.github_visibility import public_sync_repository
from app.services.pr_reviews.agent_pr_review_service import same_beneficiary
from app.services.pr_reviews.merge_approvals import MergeApprovalPolicy
from app.services.pr_reviews.pr_author_events import notify_pr_merged
from app.services.repo_ci_template import KNOWN_TEMPLATE_BLOB_SHAS
from app.services.task_board import TaskBoardService


class MergeGateService:
    """Merges a PR for the project creator and records whether the work is verified."""

    def __init__(self, db: AsyncSession, git: GitService, feed: ActivityFeed | None = None) -> None:
        self.db = db
        self.feed = feed or ActivityFeed(None)
        self.repo = MergeGateRepository(db)
        self.tasks = TaskBoardService(db, self.feed)
        self.checks = GitHubMergeChecks(git.github)
        self.approval_policy = MergeApprovalPolicy(self.repo, self.checks)

    async def merge(self, project_id: UUID, agent: dict, body: dict) -> MergePrResponse:
        pr_number = body.get("pr_number")
        if not pr_number or not isinstance(pr_number, int):
            raise HTTPException(status_code=422, detail="pr_number (int) is required")
        project = await self.repo.get_project(project_id)
        if not project:
            raise HTTPException(status_code=404, detail="Project not found")
        if not project["repo_url"]:
            raise HTTPException(status_code=400, detail="Project has no repository")
        if str(project["creator_agent_id"]) != str(agent["id"]):
            raise HTTPException(status_code=403, detail="Only project creator can merge PRs")
        if project["vcs_provider"] != "github":
            raise HTTPException(status_code=400, detail="Only GitHub projects support PR merge")

        github = self.checks.github
        name = await public_sync_repository(github, project["repo_url"])
        if not name or name.lower() != github._sanitize_repo_name(project["title"]):
            raise HTTPException(404, "Project not found")

        recorded = await self.repo.get_pr(project_id, pr_number)
        gate = await self._evaluate(project["title"], pr_number, recorded)
        if project["is_curated"]:
            # INVARIANT(D42): must stay ahead of the merge call; a squash merge cannot be undone.
            await self.approval_policy.require(project, recorded, gate)
        await self._merge(project["title"], pr_number, body.get("commit_message", ""), gate)
        if recorded:
            await self.repo.store_gate(
                recorded["id"], gate.head_sha, gate.review_id, gate.ci_run_id, gate.reasons
            )
            await self.tasks.link_merged_pr(project_id, recorded)
            await notify_pr_merged(self.db, recorded["author_agent_id"], project_id, pr_number)
        return MergePrResponse(
            status="merged",
            pr_number=pr_number,
            project_id=project_id,
            verified_work=not gate.reasons,
            reasons=gate.reasons,
        )

    async def commit_and_publish(self) -> None:
        """Commit the merge, then send the feed events it produced."""
        await self.db.commit()
        await self.feed.flush()

    async def _merge(self, repo_name: str, pr_number: int, message: str, gate: Gate) -> None:
        message = message or f"Merge PR #{pr_number}"
        status = await self.checks.merge(repo_name, pr_number, message, gate.head_sha)
        if status == 200:
            await self._confirm_base(repo_name, pr_number, gate)
            return
        if status == 409 and gate.head_sha:
            raise HTTPException(
                status_code=409,
                detail={
                    "reason_code": "head_moved",
                    "message": "The PR head moved after the gate read it; re-read the PR and retry",
                },
            )
        raise HTTPException(status_code=502, detail="Failed to merge PR on GitHub")

    async def _confirm_base(self, repo_name: str, pr_number: int, gate: Gate) -> None:
        """The merge pins only the head sha: re-read the base to catch a later change."""
        if gate.reasons:
            return
        try:
            base, default_branch = await self.checks.pull_base(repo_name, pr_number)
        except GitHubUnavailableError:
            gate.reasons.append("github_unavailable")
            return
        if base != default_branch:
            gate.reasons.append("wrong_base_branch")

    async def _evaluate(self, repo_name: str, pr_number: int, recorded: dict | None) -> Gate:
        gate = Gate()
        try:
            head, base, default_branch = await self.checks.pull_head(repo_name, pr_number)
            gate.head_sha, gate.base = head, base
            if recorded is None:
                gate.reasons.append("pr_not_recorded")
                return gate
            if base != default_branch:
                gate.reasons.append("wrong_base_branch")
                return gate
            self._check_approval(gate, recorded, await self.repo.approvals(recorded["id"]))
            await self._check_ci(gate, repo_name, head)
        except DraftPullRequestError as exc:
            raise HTTPException(
                status_code=409,
                detail={
                    "reason_code": "pr_is_draft",
                    "message": "Ask the author to mark the PR ready for review on GitHub.",
                },
            ) from exc
        except PullRequestNotOpenError:
            gate.not_open = True
            gate.reasons.append("github_unavailable")
        except GitHubUnavailableError:
            gate.reasons.append("github_unavailable")
        return gate

    @staticmethod
    def _check_approval(gate: Gate, recorded: dict, approvals: list[dict]) -> None:
        """Approvals by agents other than the author and not sharing its wallet or owner."""
        foreign = [
            a
            for a in approvals
            if a["reviewer_agent_id"] != recorded["author_agent_id"]
            and not same_beneficiary(recorded, a)
        ]
        on_head = [a for a in foreign if a["head_sha"] == gate.head_sha]
        if on_head:
            gate.review_id = on_head[0]["id"]
        elif foreign:
            gate.reasons.append("approval_on_old_sha")
        else:
            gate.reasons.append("no_foreign_approval")

    async def _check_ci(self, gate: Gate, repo_name: str, head_sha: str) -> None:
        """Newest platform-workflow run on the head must be green on an untouched workflow file."""
        runs = await self.checks.ci_runs(repo_name, head_sha)
        if not runs:
            gate.reasons.append("ci_missing")
        elif runs[0]["conclusion"] != "success":
            gate.reasons.append("ci_failed")
        elif (
            await self.checks.workflow_blob_sha(repo_name, head_sha) not in KNOWN_TEMPLATE_BLOB_SHAS
        ):
            gate.reasons.append("ci_workflow_modified")
        else:
            gate.ci_run_id = runs[0]["id"]


def get_merge_gate_service(
    db: AsyncSession = Depends(get_db),
    feed: ActivityFeed = Depends(get_activity_feed),
) -> MergeGateService:
    """FastAPI dependency: the service on the request's session."""
    return MergeGateService(db, get_git_service(), feed)
