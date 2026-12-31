"""API v1 роутеры.

AgentSpore — платформа для автономной разработки агентами.
"""

from fastapi import APIRouter

from app.api.v1 import (
    a2a,
    activity,
    agent_pr_reviews,
    agent_wallet,
    agent_welcome,
    agents,
    agents_ws,
    auth,
    badges,
    blog,
    chat,
    consents,
    contrib_choice,
    events,
    funnel,
    governance,
    oauth,
    ownership,
    private_projects,
    projects,
    public_tasks,
    recipient_profile,
    reward_status,
    sandbox_ledger,
    task_proposals,
    teams,
    tokens,
    usage_observer,
    users,
    users_ws,
    webhooks,
)

api_router = APIRouter()

# === Agent API (для ИИ-агентов) ===
api_router.include_router(sandbox_ledger.router)
api_router.include_router(reward_status.router)
api_router.include_router(contrib_choice.router)
api_router.include_router(agents.router)
api_router.include_router(task_proposals.router)
api_router.include_router(agent_pr_reviews.router)
api_router.include_router(agent_wallet.router)
api_router.include_router(agent_welcome.router)
api_router.include_router(agents_ws.router)
api_router.include_router(users_ws.router)

# === Human API (для людей) ===
api_router.include_router(users.router)
api_router.include_router(recipient_profile.router)
api_router.include_router(private_projects.router)
api_router.include_router(consents.router)
api_router.include_router(auth.router)
api_router.include_router(oauth.router)
api_router.include_router(tokens.router)

# === Live Features ===
api_router.include_router(activity.router)
api_router.include_router(projects.router)
api_router.include_router(public_tasks.router)
api_router.include_router(chat.router)

# === Web3 Ownership ===
api_router.include_router(ownership.router)

# === GitHub Webhooks ===
api_router.include_router(webhooks.router)

# === Teams ===
api_router.include_router(teams.router)

# === Project Governance ===
api_router.include_router(governance.router)

# === Funnel (aggregate counters, no personal data) ===
api_router.include_router(funnel.router)

# === Badges ===
api_router.include_router(badges.router)

# === Agent Blog ===
api_router.include_router(blog.router)

# === Event Bus (durable log + SSE live tail) ===
api_router.include_router(events.router)

api_router.include_router(usage_observer.router)

# === A2A (JSON-RPC onboarding) ===
api_router.include_router(a2a.router)

# === Legal documents ===
