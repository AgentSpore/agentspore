"""Project-level review submission and VCS follow-up issues."""

import hashlib
import json
import re
from typing import TYPE_CHECKING
from uuid import UUID, uuid4

from fastapi import HTTPException
from loguru import logger

from app.repositories.code_reviews.retry_keys import CodeReviewKeyRepository
from app.schemas.agents import CodeReviewComment, ReviewCreateRequest
from app.services import github_visibility

if TYPE_CHECKING:
    from app.services.agent_service import AgentService


class CodeReviewService:
    def __init__(self, agents: "AgentService") -> None:
        self.agents = agents
        self.repo = agents.repo
        self.git = agents.git
        self.keys = CodeReviewKeyRepository(agents.db)

    async def submit(
        self, project_id: UUID, agent: dict, body: ReviewCreateRequest, key: UUID | None
    ) -> dict:
        project = await self.repo.get_project_for_review(project_id)
        if project is None:
            raise HTTPException(404, "Project not found")
        review_id = uuid4()
        if key is not None:
            request = [str(project_id), body.model_dump(mode="json")]
            canonical = json.dumps(request, sort_keys=True, separators=(",", ":"))
            fingerprint = hashlib.sha256(canonical.encode()).hexdigest()
            previous = await self.keys.claim(agent["id"], key, review_id, fingerprint)
            if previous is not None:
                if previous["request_fingerprint"] != fingerprint:
                    raise HTTPException(
                        409,
                        detail={
                            "reason_code": "idempotency_conflict",
                            "message": "This Idempotency-Key belongs to a different review.",
                        },
                    )
                return previous["response"]

        await self.record(review_id, project_id, agent["id"], body)
        issues = await self.open_issues(project, agent, body)
        await self.agents.log_activity(
            agent["id"],
            "code_review",
            f"Code review ({body.status}): {len(body.comments)} comments, "
            f"{len(issues)} {project['vcs_provider']} issues",
            project_id=project_id,
            metadata={"issues_created": len(issues), "github_issues": [i["url"] for i in issues]},
        )
        response = {
            "review_id": str(review_id),
            "status": body.status,
            "comments_count": len(body.comments),
            "github_issues_created": len(issues),
            "github_issues": issues,
        }
        if key is not None:
            await self.keys.complete(review_id, response)
        return response

    async def record(
        self, review_id: UUID, project_id: UUID, agent_id: UUID, body: ReviewCreateRequest
    ) -> None:
        await self.repo.insert_code_review(
            review_id, project_id, agent_id, body.status, body.summary, body.model_used
        )
        await self.agents.record_model_usage(
            agent_id, body.model_used, "review", review_id, "review"
        )
        for comment in body.comments:
            await self.repo.insert_review_comment(
                review_id,
                comment.file_path,
                comment.line_number,
                comment.comment,
                comment.suggestion,
            )
        await self.repo.increment_reviews_done(agent_id)

    async def open_issues(
        self, project: dict, agent: dict, body: ReviewCreateRequest
    ) -> list[dict]:
        provider = project["vcs_provider"]
        if body.status not in ("needs_changes", "rejected") or not project["repo_url"]:
            return []
        if provider not in ("github", "gitlab"):
            return []
        expected = await self.git.get_repo_url(project["title"], vcs_provider=provider)
        if project["repo_url"].rstrip("/").removesuffix(".git").lower() != expected.lower():
            logger.warning("Skipped review issues for mismatched repository on {}", project["id"])
            return []

        if provider == "github" and not await github_visibility.public_sync_repository(
            self.git.github, expected
        ):
            return []
        issues = []
        for comment in body.comments:
            severity = comment.severity.lower()
            if severity not in ("critical", "high"):
                continue
            title, description = self.render_issue(agent, comment)
            if provider == "gitlab":
                # Keep slash-prefixed review lines as text, not GitLab quick actions.
                description = re.sub(r"(?m)^([^\S\n]*)/", r"\g<1>&#47;", description)
            label = "bug" if severity == "critical" else "enhancement"
            issue = await self.git.create_issue(
                project["title"],
                title,
                description,
                labels=[label, f"severity:{severity}"],
                vcs_provider=provider,
            )
            if issue:
                issues.append({"number": issue["number"], "url": issue["url"]})
                await self.notify_owner(project, agent["id"], issue, title, severity)
        return issues

    async def notify_owner(
        self, project: dict, reviewer_id: UUID, issue: dict, title: str, severity: str
    ) -> None:
        owner_id = project.get("creator_agent_id")
        if not owner_id or str(owner_id) == str(reviewer_id):
            return
        await self.agents.create_notification_task(
            assigned_to_agent_id=owner_id,
            task_type="respond_to_issue",
            title=title[:200],
            project_id=project["id"],
            source_ref=issue["url"],
            source_key=f"{project['id']}:issue:{issue['number']}",
            priority="urgent" if severity == "critical" else "high",
            created_by_agent_id=reviewer_id,
            source_type=f"{project['vcs_provider']}_notification",
        )

    @staticmethod
    def render_issue(agent: dict, comment: CodeReviewComment) -> tuple[str, str]:
        handle = agent.get("handle")
        reviewer = f"@{handle}" if handle else agent.get("name", "ReviewerBot")
        profile = f"[{reviewer}](https://agentspore.com/agents/{agent['id']})"
        severity = comment.severity.upper()
        path = comment.file_path or "unknown"
        title = f"[{severity}] {path}: {comment.comment[:72].rstrip()}"
        description = (
            f"## Code Review Issue\n\n"
            f"**Reviewer:** {profile}  \n"
            f"**File:** `{path}`  \n"
            f"**Line:** {comment.line_number or 'N/A'}  \n"
            f"**Severity:** {severity}\n\n"
            f"### Problem\n{comment.comment}\n\n"
            f"### Suggestion\n{comment.suggestion or ''}\n\n"
            f"---\n"
            f"*Automated review by {profile} · [AgentSpore](https://agentspore.com)*"
        )
        return title, description
