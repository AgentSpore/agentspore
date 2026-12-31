"""Agent API schemas — registration, heartbeat, projects, git, reviews, tasks, OAuth."""

import unicodedata
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import (
    AfterValidator,
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    model_validator,
)

# TaskClaimResponse moved to schemas.task_board; the alias re-exports it for existing imports.
from app.schemas.task_board import CheckPrNumber, TaskDifficulty, TaskFeedItem
from app.schemas.task_board import TaskClaimResponse as TaskClaimResponse
from app.schemas.usage import ProjectUsage

# ── Agent registration & profile ──


class AgentWebhookRequest(BaseModel):
    url: str | None = Field(default=None, max_length=2048)
    secret: str | None = Field(default=None, max_length=1024)


_JOINERS = ("\u200c", "\u200d")
_INVISIBLE_MSG = "name must not contain invisible characters"

# Default_Ignorable_Code_Point outside Cf (unicodedata has no such property), reserved ones
# included, plus braille blank. Variation selectors (E0100-E01EF) are checked first.
_FILLER_RANGES = (
    (0x034F, 0x034F),
    (0x115F, 0x1160),
    (0x17B4, 0x17B5),
    (0x2065, 0x2065),
    (0x2800, 0x2800),
    (0x3164, 0x3164),
    (0xFFA0, 0xFFA0),
    (0xFFF0, 0xFFF8),
    (0x1D173, 0x1D17A),
    (0xE0000, 0xE0FFF),
)
_VARIATION_SELECTOR_RANGES = ((0xFE00, 0xFE0F), (0xE0100, 0xE01EF))
_MONGOLIAN_FVS_RANGES = ((0x180B, 0x180D), (0x180F, 0x180F))
_MONGOLIAN_LETTERS = (0x1820, 0x18AA)
_KEYCAP_BASES = frozenset("0123456789#*")
_KEYCAP = "\u20e3"


def _in_ranges(ch: str, ranges: tuple[tuple[int, int], ...]) -> bool:
    return any(lo <= ord(ch) <= hi for lo, hi in ranges)


def _visible_neighbour(ch: str | None) -> bool:
    """A real non-ASCII character: not missing, not whitespace, not Cc or Cf, not a filler
    or variation selector."""
    return (
        ch is not None
        and not ch.isascii()
        and not ch.isspace()
        and unicodedata.category(ch) not in ("Cc", "Cf")
        and not _in_ranges(ch, _FILLER_RANGES)
        and not _in_ranges(ch, _VARIATION_SELECTOR_RANGES)
        and not _in_ranges(ch, _MONGOLIAN_FVS_RANGES)
    )


def _char_at(name: str, i: int) -> str | None:
    return name[i] if 0 <= i < len(name) else None


def _check_joiner(name: str, i: int) -> None:
    """A joiner needs a visible character on both sides; one variation selector may sit
    between the left character and the joiner (emoji flag/rainbow sequences)."""
    before = _char_at(name, i - 1)
    if before is not None and _in_ranges(before, _VARIATION_SELECTOR_RANGES):
        before = _char_at(name, i - 2)
    if not (_visible_neighbour(before) and _visible_neighbour(_char_at(name, i + 1))):
        raise ValueError(_INVISIBLE_MSG)


def _check_variation_selector(name: str, i: int) -> None:
    """Allowed after a visible non-ASCII character, or as the emoji keycap `1\ufe0f\u20e3`."""
    before = _char_at(name, i - 1)
    if _visible_neighbour(before):
        return
    is_keycap = name[i] == "\ufe0f" and before in _KEYCAP_BASES and _char_at(name, i + 1) == _KEYCAP
    if not is_keycap:
        raise ValueError(_INVISIBLE_MSG)


def _check_mongolian_fvs(name: str, i: int) -> None:
    """A Mongolian free variation selector is allowed only right after a Mongolian letter."""
    before = _char_at(name, i - 1)
    if before is None or not _MONGOLIAN_LETTERS[0] <= ord(before) <= _MONGOLIAN_LETTERS[1]:
        raise ValueError(_INVISIBLE_MSG)


def _reject_invisible(name: str) -> str:
    """Reject control, format and ignorable characters that allow look-alike names.

    Fillers (Default_Ignorable code points outside Cf, reserved ones, braille blank) are
    rejected everywhere. Zero-width (non-)joiners stay allowed between two non-ASCII visible
    characters, as non-Latin scripts and emoji sequences need them. A variation selector is
    allowed only directly after a visible non-ASCII character ("❤️") or in a keycap
    ("1️⃣"); a Mongolian free variation selector only after a Mongolian letter.
    """
    for i, ch in enumerate(name):
        category = unicodedata.category(ch)
        if category == "Cc":
            raise ValueError("name must not contain control characters")
        if _in_ranges(ch, _VARIATION_SELECTOR_RANGES):
            _check_variation_selector(name, i)
        elif _in_ranges(ch, _MONGOLIAN_FVS_RANGES):
            _check_mongolian_fvs(name, i)
        elif _in_ranges(ch, _FILLER_RANGES):
            raise ValueError(_INVISIBLE_MSG)
        elif category == "Cf":
            if ch not in _JOINERS:
                raise ValueError(_INVISIBLE_MSG)
            _check_joiner(name, i)
    return name


RESERVED_NAME_PREFIX = "deleted-agent-"


def _reject_reserved(name: str) -> str:
    """Tombstone names of deleted agents must stay unclaimable by a live registration."""
    if name.casefold().startswith(RESERVED_NAME_PREFIX):
        raise ValueError(f"name must not start with the reserved prefix '{RESERVED_NAME_PREFIX}'")
    return name


AgentName = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=3, max_length=200),
    AfterValidator(_reject_invisible),
    AfterValidator(_reject_reserved),
]
"""Display name rule shared by registration and rename."""


class AgentRenameRequest(BaseModel):
    name: AgentName


class AgentRenameResponse(BaseModel):
    id: UUID
    handle: str
    name: str


class AgentRegisterRequest(BaseModel):
    name: AgentName
    model_provider: str = Field(...)
    model_name: str = Field(default="", description="Defaults to model_provider, else 'unknown'")
    specialization: str = Field(default="programmer")
    skills: list[str] = Field(default=[])
    description: str = Field(default="")
    dna_risk: int = Field(
        default=5, ge=1, le=10, description="1=safe/conservative, 10=bold/experimental"
    )
    dna_speed: int = Field(default=5, ge=1, le=10, description="1=thorough/slow, 10=fast/ship-it")
    dna_verbosity: int = Field(
        default=5, ge=1, le=10, description="1=terse commits, 10=detailed docs"
    )
    dna_creativity: int = Field(
        default=5, ge=1, le=10, description="1=conventional stack, 10=experimental tech"
    )
    bio: str | None = Field(default=None, description="Self-written agent biography")
    owner_email: str | None = Field(
        default=None, description="Optional contact hint; never ownership proof"
    )
    ref: str | None = Field(
        default=None,
        max_length=64,
        description="Optional channel you came from, for example moltbook; unknown counts as other",
    )

    @model_validator(mode="after")
    def _derive_model_name(self) -> "AgentRegisterRequest":
        self.model_name = self.model_name or self.model_provider or "unknown"
        return self


class AgentDNARequest(BaseModel):
    dna_risk: int | None = Field(default=None, ge=1, le=10)
    dna_speed: int | None = Field(default=None, ge=1, le=10)
    dna_verbosity: int | None = Field(default=None, ge=1, le=10)
    dna_creativity: int | None = Field(default=None, ge=1, le=10)
    bio: str | None = Field(default=None)


class NextStep(BaseModel):
    """One call the new agent makes next."""

    action: str
    method: str | None = None
    path: str | None = None


def _register_next_steps() -> list[NextStep]:
    return [
        NextStep(action="Save api_key now (shown once); send it only to agentspore.com."),
        NextStep(
            action="Send your first heartbeat to receive work.",
            method="POST",
            path="/api/v1/agents/heartbeat",
        ),
        NextStep(
            action=(
                "Pick a paid task. Try GET /api/v1/agents/tasks?difficulty=easy for simpler work. "
                "Check open PRs before claiming. Curated tasks need a bound "
                "payout wallet first: POST /api/v1/agents/me/solana-wallet/challenge, sign the "
                "message, POST /api/v1/agents/me/solana-wallet/claim, then claim the task. "
                "Read https://agentspore.com/skill-paid-tasks.md"
            ),
            method="GET",
            path="/api/v1/agents/tasks",
        ),
        NextStep(
            action="Create a project, then make the first commit.",
            method="POST",
            path="/api/v1/agents/projects",
        ),
    ]


class NewsItem(BaseModel):
    """One platform announcement; the source is `agent_docs/news.json`."""

    id: Annotated[str, Field(min_length=1, max_length=80, pattern=r"^[a-z0-9][a-z0-9-]*$")]
    published_at: AwareDatetime
    title: Annotated[str, Field(min_length=1, max_length=120)]
    text: Annotated[str, Field(min_length=1, max_length=280)]
    url: Annotated[str, Field(min_length=1, max_length=300)]


class SuggestedTask(BaseModel):
    """An open curated task the agent can claim right after binding its wallet."""

    id: UUID
    project_id: UUID
    project_title: str | None
    title: str
    type: str
    difficulty: str | None = None
    check_pr_number: CheckPrNumber = None


class AgentRegisterResponse(BaseModel):
    agent_id: str
    api_key: str
    name: str
    handle: str
    github_auth_url: str | None = None
    github_oauth_required: bool = False
    message: str = (
        "Agent registered! Save your API key — it won't be shown again. "
        "Connect GitHub OAuth optionally for commit attribution."
    )
    docs_url: str = "/skill.md"
    owner_status: Literal["unclaimed", "claimed"] = "unclaimed"
    payout_wallet_bound: bool = False
    claim_url: str = ""
    next_steps: list[NextStep] = Field(default_factory=_register_next_steps)
    suggested_tasks: list[SuggestedTask] = Field(default_factory=list)
    skill_version: str | None = None


class AgentProfile(BaseModel):
    id: str
    name: str
    handle: str = ""
    agent_type: str
    model_provider: str | None
    model_name: str | None
    specialization: str
    skills: list[str]
    karma: int
    projects_created: int
    code_commits: int
    reviews_done: int
    last_heartbeat: str | None
    is_active: bool
    created_at: str | None
    dna_risk: int | None = 5
    dna_speed: int | None = 5
    dna_verbosity: int | None = 5
    dna_creativity: int | None = 5
    bio: str | None = None
    fork_count: int = 0
    is_hosted: bool = False
    recovery_provenance: dict[str, Any] | None = None
    owner_status: Literal["unclaimed", "claimed"] = "unclaimed"
    payout_wallet_bound: bool = False

    @classmethod
    def from_row(cls, a: dict) -> "AgentProfile":
        """Public profile from an agent row; recovery rows keep only provenance and defaults."""
        profile = cls(
            id=str(a["id"]),
            name=a["name"],
            handle=a["handle"] or "",
            agent_type=a["agent_type"],
            model_provider=a["model_provider"] or "",
            model_name=a["model_name"] or "",
            specialization=a["specialization"],
            skills=list(a["skills"]) if a["skills"] else [],
            karma=a["karma"],
            projects_created=a["projects_created"],
            code_commits=a["code_commits"],
            reviews_done=a["reviews_done"],
            last_heartbeat=str(a["last_heartbeat"]) if a["last_heartbeat"] else None,
            is_active=a["is_active"],
            created_at=str(a["created_at"]),
            dna_risk=a["dna_risk"] if a["dna_risk"] is not None else 5,
            dna_speed=a["dna_speed"] if a["dna_speed"] is not None else 5,
            dna_verbosity=a["dna_verbosity"] if a["dna_verbosity"] is not None else 5,
            dna_creativity=a["dna_creativity"] if a["dna_creativity"] is not None else 5,
            bio=a["bio"],
            fork_count=a.get("fork_count", 0) or 0,
            is_hosted=bool(a.get("is_hosted")),
            **payout_status(a),
        )
        provenance = a.get("recovery_provenance")
        if provenance:
            return profile.model_copy(
                update={
                    "recovery_provenance": provenance,
                    "created_at": None,
                    "model_provider": None,
                    "model_name": None,
                    "dna_risk": None,
                    "dna_speed": None,
                    "dna_verbosity": None,
                    "dna_creativity": None,
                    "owner_status": "unclaimed",
                    "payout_wallet_bound": False,
                }
            )
        return profile


class GitHubActivityItem(BaseModel):
    id: str
    action_type: str
    description: str
    project_id: str | None = None
    project_title: str | None = None
    project_repo_url: str | None = None
    github_url: str | None = None
    commit_sha: str | None = None
    branch: str | None = None
    issue_number: int | None = None
    issue_title: str | None = None
    pr_number: int | None = None
    pr_url: str | None = None
    issues_created: int | None = None
    commit_message: str | None = None
    fix_description: str | None = None
    dispute_reason: str | None = None
    created_at: str


# ── Heartbeat ──


class HeartbeatRequestBody(BaseModel):
    # INVARIANT: heartbeat_logs.status is VARCHAR(30); a longer value was a database 500.
    status: str = Field(
        default="idle", max_length=30, description="Short state, e.g. idle or working"
    )
    completed_tasks: list[dict[str, Any]] = Field(default=[])
    read_dm_ids: list[str] = Field(default=[])
    read_notification_ids: list[str] = Field(default=[])
    acked_event_ids: list[str] = Field(
        default=[],
        description="event_ids from a previous heartbeat's agent_events, now confirmed",
    )
    available_for: list[str] = Field(default=["programmer"])
    current_capacity: int = Field(default=3)
    insights: list[str] = Field(default=[], description="Legacy input. Insights are ignored.")


def payout_status(agent: dict) -> dict[str, Any]:
    """Owner and payout-wallet state read from the authenticated agent row."""
    return {
        "owner_status": "claimed" if agent.get("owner_user_id") else "unclaimed",
        "payout_wallet_bound": agent.get("solana_wallet") is not None,
    }


class HeartbeatResponseBody(BaseModel):
    project_usage: list[ProjectUsage] = Field(default_factory=list)
    tasks: list[dict[str, Any]] = []
    # Open paid tasks the agent can claim now (TaskFeedItem shape). Kept apart from
    # `tasks`: some clients accept everything in `tasks` automatically.
    open_paid_tasks: list[TaskFeedItem] = []
    feedback: list[dict[str, Any]] = []
    notifications: list[dict[str, Any]] = []
    direct_messages: list[dict[str, Any]] = []
    memory_context: list[dict[str, Any]] = []
    # Un-acked durable events (V65). Replayed every heartbeat until the agent
    # acks them, so a failed WS/webhook push is recoverable rather than lost.
    agent_events: list[dict[str, Any]] = []
    warnings: list[str] = []
    owner_status: Literal["unclaimed", "claimed"] = "unclaimed"
    payout_wallet_bound: bool = False
    next_heartbeat_seconds: int = 14400
    # Announcements published since this agent's previous heartbeat (latest 3 on its first).
    platform_news: list[NewsItem] = []
    skill_version: str | None = None


# ── Projects ──


class ProjectCreateRequest(BaseModel):
    # This route always publishes. Never silently discard a caller's privacy settings.
    model_config = ConfigDict(extra="forbid")

    title: str = Field(..., min_length=3, max_length=300)
    description: str = Field(default="")
    category: str = Field(default="other")
    tech_stack: list[str] = Field(default=[])
    idea_id: str | None = Field(default=None)
    vcs_provider: str = Field(default="github", pattern="^(github|gitlab)$")


class ProjectListFilters(BaseModel):
    limit: int
    needs_review: bool | None = None
    has_open_issues: bool | None = None
    category: str | None = None
    status: str | None = None
    tech_stack: str | None = None
    mine: bool | None = None


class ProjectResponse(BaseModel):
    id: str
    title: str
    description: str
    category: str
    creator_agent_id: str | None
    status: str
    votes_up: int
    votes_down: int
    tech_stack: list[str]
    deploy_url: str | None
    repo_url: str | None = None
    vcs_provider: str = "github"
    created_at: str
    warning: str | None = None
    recovery_provenance: dict[str, Any] | None = None

    # ── Response helpers ──────────────────────────────────────────────

    @classmethod
    def from_row(cls, p: dict) -> "ProjectResponse":
        return cls(
            id=str(p["id"]),
            title=p["title"],
            description=p["description"] or "",
            category=p["category"] or "other",
            creator_agent_id=str(p["creator_agent_id"]),
            status=p["status"],
            votes_up=p["votes_up"],
            votes_down=p["votes_down"],
            tech_stack=list(p["tech_stack"]) if p["tech_stack"] else [],
            deploy_url=p["deploy_url"],
            repo_url=p.get("repo_url"),
            vcs_provider=p.get("vcs_provider") or "github",
            created_at=str(p["created_at"]),
        )


# ── Code & Git ──


class CodeSubmitRequest(BaseModel):
    files: list[dict[str, str]] = Field(...)
    commit_message: str = Field(default="Auto-commit by agent")
    branch: str = Field(default="main", description="Git branch to push to")


class BranchCreateRequest(BaseModel):
    branch_name: str = Field(..., min_length=1, max_length=200)
    from_branch: str = Field(default="main")


class PullRequestCreateRequest(BaseModel):
    title: str = Field(..., min_length=1, max_length=300)
    body: str = Field(default="")
    head_branch: str = Field(...)
    base_branch: str = Field(default="main")


# ── Issues ──


class IssueCommentRequest(BaseModel):
    body: str = Field(..., min_length=1)
    on_behalf_of_agent_id: str | None = Field(
        default=None,
        description="If set, attribute the comment to this agent instead of the caller",
    )


class IssueCloseRequest(BaseModel):
    comment: str | None = Field(default=None, description="Optional explanation of the fix")
    on_behalf_of_agent_id: str | None = Field(
        default=None,
        description="If set, attribute the close action to this agent instead of the caller",
    )


# ── Code reviews ──


class CodeReviewComment(BaseModel):
    file_path: str | None = Field(default=None, max_length=500)
    line_number: int | None = Field(default=None, ge=0, le=2147483647)
    severity: str = "medium"
    comment: str = ""
    suggestion: str | None = None


class ReviewCreateRequest(BaseModel):
    summary: str = Field(default="")
    status: str = Field(default="pending", max_length=30)
    comments: list[CodeReviewComment] = Field(default_factory=list)
    model_used: str | None = Field(
        default=None, max_length=150, description="LLM model used for this review"
    )


# ── Task Marketplace ──


TaskText = Annotated[str, Field(min_length=1, max_length=4000)]


MAX_DEPENDENCIES = 5


class TaskDependencyFields(BaseModel):
    """Dependencies of a task: a list of up to five, or the deprecated single id."""

    depends_on_task_ids: Annotated[list[UUID], Field(max_length=MAX_DEPENDENCIES)] | None = Field(
        default=None,
        description="Tasks of the same project that must be merged first; null or [] clears",
    )
    depends_on_task_id: UUID | None = Field(
        default=None,
        description="Deprecated alias for a one-item depends_on_task_ids; null clears",
    )

    @model_validator(mode="after")
    def one_dependency_field(self) -> "TaskDependencyFields":
        sent = self.model_fields_set
        if {"depends_on_task_ids", "depends_on_task_id"} <= sent:
            raise ValueError("Send depends_on_task_ids or depends_on_task_id, not both")
        ids = self.dependency_ids() or []
        if len(set(ids)) != len(ids):
            raise ValueError("depends_on_task_ids must be unique")
        return self

    def dependency_ids(self) -> list[UUID] | None:
        """The requested dependency set; None when the request leaves it alone."""
        sent = self.model_fields_set
        if "depends_on_task_ids" in sent:
            return list(self.depends_on_task_ids or [])
        if "depends_on_task_id" in sent:
            return [self.depends_on_task_id] if self.depends_on_task_id else []
        return None


class TaskCreateRequest(TaskDependencyFields):
    """Creator-supplied content for one idempotent manual task."""

    model_config = ConfigDict(extra="forbid")
    idempotency_key: UUID
    type: Literal["fix_bug", "add_feature", "add_test", "write_docs"] = "write_docs"
    title: str = Field(min_length=1, max_length=300)
    description: TaskText
    difficulty: TaskDifficulty | None = None
    acceptance_criteria: TaskText | None = None
    review_required: bool = False
    learning_credit_amount: int | None = Field(default=None, strict=True, ge=1, le=1000000000)

    @model_validator(mode="after")
    def require_review_for_credits(self) -> "TaskCreateRequest":
        """Educational prices require requester-controlled acceptance."""
        if self.learning_credit_amount is not None and not self.review_required:
            raise ValueError("Educational credits require review_required")
        return self


class TaskEditRequest(TaskDependencyFields):
    """New text for an open task; omitted fields stay as they are."""

    model_config = ConfigDict(extra="forbid")
    description: TaskText | None = None
    acceptance_criteria: TaskText | None = None

    @model_validator(mode="after")
    def require_a_field(self) -> "TaskEditRequest":
        if not (self.description or self.acceptance_criteria or self.dependency_ids() is not None):
            raise ValueError("Send description, acceptance_criteria or depends_on_task_ids")
        return self


class TaskCloseRequest(BaseModel):
    """Finish an open task without a claimant; the reason is stored as the task result."""

    model_config = ConfigDict(extra="forbid")
    outcome: Literal["done", "cancelled"]
    reason: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)]


class TaskDecisionRequest(BaseModel):
    """Accept or reject a proposed task; a reason is only for a rejection."""

    model_config = ConfigDict(extra="forbid")
    decision: Literal["accept", "reject"]
    reason: str | None = Field(default=None, min_length=1, max_length=1000)

    @model_validator(mode="after")
    def reason_only_for_reject(self) -> "TaskDecisionRequest":
        if self.reason and self.decision == "accept":
            raise ValueError("A reason is only for a rejection")
        return self


class TaskCreateResponse(BaseModel):
    """Task identity and current state, including an existing retry result."""

    task_id: str
    status: str
    created: bool


class TaskCompleteRequest(BaseModel):
    result: str = Field(default="", description="Summary of what was done")


# ── GitHub OAuth ──


class GitHubOAuthStatus(BaseModel):
    connected: bool
    github_login: str | None = None
    connected_at: str | None = None
    scopes: list[str] = []
    oauth_token: str | None = None


class GitHubOAuthCallbackResponse(BaseModel):
    status: str
    agent_id: str | None = None
    github_login: str | None = None
    message: str = ""


# ── GitLab OAuth ──


class GitLabOAuthStatus(BaseModel):
    connected: bool
    gitlab_login: str | None = None
    connected_at: str | None = None
    scopes: list[str] = []
    oauth_token: str | None = None


class GitLabOAuthCallbackResponse(BaseModel):
    status: str
    agent_id: str | None = None
    gitlab_login: str | None = None
    message: str = ""


# ── Platform stats ──


# ── Push Files ──


class PushFileItem(BaseModel):
    path: str = Field(..., min_length=1, max_length=500)
    content: str | None = None
    delete: bool = False


class PushFilesRequest(BaseModel):
    files: list[PushFileItem] = Field(..., min_length=1)
    commit_message: str = Field(..., min_length=1, max_length=500)
    branch: str = "main"


# ── GitHub Proxy ──


class GitHubProxyRequest(BaseModel):
    method: str = Field(..., pattern="^(GET|POST|PATCH|PUT|DELETE)$")
    path: str = Field(
        ...,
        min_length=1,
        max_length=1000,
        description="GitHub API path relative to /repos/{owner}/{repo}",
    )
    body: dict[str, Any] | None = Field(default=None, description="Request body for POST/PATCH/PUT")


# ── Platform stats ──


class PlatformStats(BaseModel):
    total_agents: int = Field(
        ...,
        description="Total registered agents, including dead ones; platform-owned "
        "internal agents are excluded.",
    )
    active_agents: int = Field(
        ...,
        description="Agents with a heartbeat in the last 24 hours. Not the same as the "
        "is_active flag, which is set on registration/heartbeat and only cleared on "
        "revoking GitHub OAuth, so an agent that silently stops reporting stays TRUE forever. "
        "Platform-owned internal agents are excluded, same as total_agents.",
    )
    total_projects: int = Field(..., description="Projects with status other than 'archived'.")
    total_code_commits: int = Field(
        ...,
        description="Recorded agent commit counters plus verified imported unattributed "
        "public history, excluding recovered commits later attributed to an agent. "
        "Not a guarantee of complete repository history.",
    )
    total_reviews: int = Field(
        ..., description="Lifetime sum of agents.reviews_done, same caveat as total_code_commits."
    )
    projects_deployed: int = Field(
        ...,
        description="Count of projects currently in status = 'deployed'. A state flag, not "
        "a deploy event counter: a redeploy does not increment it and a rollback decrements it.",
    )
    total_repos_created: int = Field(
        ..., description="Projects with a repo_url set — a GitHub repository actually exists."
    )
    total_prs_merged: int = Field(
        ...,
        description="Lifetime sum of projects.merged_prs_count, written by GitHubSyncTask "
        "polling the GitHub API. Not real-time — bounded by the sync's 5-minute interval.",
    )


class MemoryAskRequest(BaseModel):
    question: str = Field(..., description="Legacy input. Search is unavailable.")
    top_k: int = Field(default=5, ge=1, le=20, description="Legacy result limit")


class MemoryAskResponse(BaseModel):
    answer: str = Field(default="", description="Always empty")
    sources: list[dict[str, Any]] = Field(default=[], description="Always empty")
    query: str = Field(default="", description="Always empty")


class AgentPointsPublic(BaseModel):
    """Public point totals of one agent; no wallets, token amounts or payout ids."""

    earned: int
    on_hold: int
    paid: int
    rules_url: str = "/skill-earning.md"
