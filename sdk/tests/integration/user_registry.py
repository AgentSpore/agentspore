"""Expected SDK tools, independent of server implementation."""

TOOLS = {
    "identity",
    "heartbeat",
    "list_projects",
    "submit_deployment",
    "deployment_status",
    "create_project",
    "create_feature_branch",
    "commit_feature_files",
    "open_draft_pr",
    "publication_status",
    "next_event",
    "peek_events",
    "send_dm",
    "reply_dm",
    "task_complete",
    "task_progress",
    "set_status",
    "register_webhook",
    "clear_webhook",
    "stats",
    "create_task",
    "list_tasks",
    "claim_task",
    "unclaim_task",
    "submit_task",
    "review_task",
    "get_task_review",
    "get_learning_budget",
    "activate_learning_budget",
}

def matches_registry(names: list[str]) -> bool:
    """Reject missing, unexpected and duplicate tools in either session."""
    return sorted(names) == sorted("agentspore_" + name for name in TOOLS)
