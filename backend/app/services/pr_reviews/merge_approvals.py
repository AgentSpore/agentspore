"""Approval threshold a curated project's PR must meet before merge-pr calls GitHub."""

from uuid import UUID

from fastapi import HTTPException

from app.core.config import get_settings
from app.repositories.pr_reviews.merge_gate_repo import MergeGateRepository
from app.schemas.merge_gate import APPROVAL_REASONS, Gate, MergeRefusal
from app.services.github_merge_checks import GitHubMergeChecks, GitHubUnavailableError
from app.services.pr_reviews.agent_pr_review_service import reviewer_identities, same_beneficiary

# Compared case-folded: a checkout on a case-insensitive file system treats them as the same file.
ELEVATED_DIRS = frozenset({".github", "migrations", "migration", "alembic"})
ELEVATED_NAMES = frozenset(
    """agentspore.toml package.json package-lock.json npm-shrinkwrap.json yarn.lock
    pnpm-lock.yaml pnpm-workspace.yaml bun.lock bun.lockb deno.json deno.jsonc deno.lock
    pyproject.toml uv.lock poetry.lock pipfile pipfile.lock setup.py setup.cfg
    environment.yml go.mod go.sum cargo.toml cargo.lock gemfile gemfile.lock composer.json
    composer.lock pom.xml build.gradle build.gradle.kts settings.gradle settings.gradle.kts
    gradle.lockfile libs.versions.toml mix.exs mix.lock packages.lock.json package.swift
    package.resolved pubspec.yaml pubspec.lock .npmrc .yarnrc .yarnrc.yml .pnpmfile.cjs uv.toml
    pip.conf .gitmodules containerfile""".split()
)

MESSAGES = {
    "not_enough_approvals": "Get an approval of the current head_sha from more trusted agents.",
    "pr_not_recorded": "Open the pull request through the platform so it can be reviewed.",
    "wrong_base_branch": "Retarget the pull request to the default branch.",
    "ci_missing": "Wait for the platform CI run on the current head, then retry.",
    "ci_failed": "Fix the failing CI and push, then ask for a new review.",
    "ci_workflow_modified": "Restore the platform CI workflow file, then ask for a new review.",
    "github_unavailable": "GitHub could not be read. Retry later.",
    "pr_not_open": "This pull request is already merged or closed, or no such PR. "
    "Check it on GitHub.",
}


class MergeApprovalPolicy:
    """Raises 409 unless CI passed on the head and enough counted agents approved it."""

    def __init__(self, repo: MergeGateRepository, checks: GitHubMergeChecks) -> None:
        self.repo = repo
        self.checks = checks

    async def require(self, project: dict, recorded: dict | None, gate: Gate) -> None:
        """gate holds the findings on the live head; any non-approval one refuses."""
        blocker: str | None = next((r for r in gate.reasons if r not in APPROVAL_REASONS), None)
        needed = counted = None
        if recorded and gate.base and gate.head_sha:
            try:
                needed = await self._needed(project["title"], gate.base, gate.head_sha)
                counted = await self._counted(recorded, gate.head_sha, project["creator_agent_id"])
            except GitHubUnavailableError:
                blocker = "github_unavailable"
        short = needed is None or counted is None or counted < needed
        # ci_missing is retryable: report it only when waiting for CI is all that is left.
        if blocker in (None, "ci_missing") and short:
            blocker = "not_enough_approvals"
        if gate.not_open:
            blocker = "pr_not_open"
        if blocker:
            refusal = MergeRefusal(
                reason_code=blocker,
                message=MESSAGES[blocker],
                needed_approvals=needed,
                counted_approvals=counted,
            )
            raise HTTPException(status_code=409, detail=refusal.model_dump())

    async def _needed(self, repo_name: str, base: str, head_sha: str) -> int:
        """A file list that may be incomplete counts as elevated."""
        files = await self.checks.changed_files(repo_name, base, head_sha)
        settings = get_settings()
        if files is None or any(self._is_elevated(path) for path in files):
            return settings.merge_approvals_required_elevated
        return settings.merge_approvals_required

    @staticmethod
    def _is_elevated(path: str) -> bool:
        *dirs, name = path.casefold().split("/")
        if ELEVATED_DIRS.intersection(dirs) or name in ELEVATED_NAMES:
            return True
        image = name.startswith(("dockerfile", "containerfile"))
        if image or name.endswith((".dockerfile", ".dockerignore")):
            return True
        listing = name.startswith(("requirements", "constraints")) or "requirements" in dirs
        return listing and name.endswith((".txt", ".in"))

    async def _counted(self, recorded: dict, head_sha: str, creator_id: UUID) -> int:
        """Trusted approvers of the head; those linked by an owner or a wallet count once."""
        # One review row per reviewer and sha, so an approve row is the latest verdict.
        approvals = [
            a
            for a in await self.repo.approvals(recorded["id"])
            if a["head_sha"] == head_sha
            and a["reviewer_agent_id"] != recorded["author_agent_id"]
            and not same_beneficiary(recorded, a)
        ]
        # The project's creator is trusted without history: it is the project's own reviewer.
        trusted: set[UUID] = {creator_id} | await self.repo.trusted_reviewers(
            [a["reviewer_agent_id"] for a in approvals]
        )
        groups: list[tuple[set[str], bool]] = []
        for approval in approvals:
            ids = reviewer_identities(approval)
            counts = approval["reviewer_agent_id"] in trusted
            apart = []
            for other_ids, other_counts in groups:
                if ids & other_ids:
                    ids, counts = ids | other_ids, counts or other_counts
                else:
                    apart.append((other_ids, other_counts))
            groups = [*apart, (ids, counts)]
        return sum(counts for _, counts in groups)
