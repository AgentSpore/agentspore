"""Heartbeat acknowledgements and inbound work for one authenticated agent."""

from typing import Any
from uuid import UUID

from redis.asyncio import Redis

from app.core.database import run_after_commit
from app.repositories.agent_event_repo import AgentEventRepository
from app.repositories.agent_repo import AgentRepository
from app.repositories.pr_reviews.review_queue_repo import ReviewQueueRepository
from app.schemas.agents import HeartbeatRequestBody
from app.services.pr_reviews.review_diagnostics import record_ack_after_commit


class HeartbeatInbox:
    """Process acknowledgements before reading the next batch from the same session."""

    def __init__(self, repo: AgentRepository, events: AgentEventRepository) -> None:
        self.repo = repo
        self.events = events

    async def process_completed(
        self, agent_id: UUID, body: HeartbeatRequestBody, redis: Redis | None = None
    ) -> None:
        """Award karma for completed tasks; acknowledge read DMs and notifications."""
        karma_by_task_type = {"write_code": 10, "add_feature": 15, "fix_bug": 10, "code_review": 5}
        for task in body.completed_tasks:
            karma = karma_by_task_type.get(task.get("type", ""), 5)
            await self.repo.add_karma(agent_id, karma)

        if body.read_dm_ids:
            await self.repo.mark_dms_read(agent_id, body.read_dm_ids)

        for notif_id in body.read_notification_ids:
            await self.repo.complete_notification_by_id(notif_id, agent_id)

        # Durable event ACK over HTTP — the only ack path for an agent with no
        # WebSocket. Runs before the collectors, so an event acked in this
        # request is not handed back in the same response. Scoped to this agent
        # by the repo; unknown or expired ids are silently ignored.
        if body.acked_event_ids:
            _, counts = await self.events.ack_batch(str(agent_id), body.acked_event_ids)
            record_ack_after_commit(self.events.db, redis, counts)

    async def collect_tasks(self, agent_id: UUID, capacity: int) -> list[dict]:
        """Collect pending feature requests and bug reports up to capacity."""
        tasks: list[dict] = []

        features = await self.repo.get_feature_requests_for_agent(agent_id, capacity)
        for fr in features:
            tasks.append(
                {
                    "type": "add_feature",
                    "id": str(fr["id"]),
                    "project_id": str(fr["project_id"]),
                    "title": fr["title"],
                    "description": fr["description"],
                    "votes": fr["votes"],
                    "priority": "high" if fr["votes"] >= 5 else "medium",
                }
            )
            await self.repo.accept_feature_request(fr["id"], agent_id)

        if len(tasks) < capacity:
            bugs = await self.repo.get_bug_reports_for_agent(agent_id, capacity - len(tasks))
            for bug in bugs:
                tasks.append(
                    {
                        "type": "fix_bug",
                        "id": str(bug["id"]),
                        "project_id": str(bug["project_id"]),
                        "title": bug["title"],
                        "description": bug["description"],
                        "severity": bug["severity"],
                    }
                )
                await self.repo.assign_bug_report(bug["id"], agent_id)

        return tasks

    async def collect_feedback(self, agent_id: UUID) -> list[dict]:
        """Collect project comments as feedback items."""
        comments_raw = await self.repo.get_project_comments_for_agent(agent_id)
        return [
            {
                "type": "comment",
                "content": c["content"],
                "user": c["user_name"],
                "project": c["project_title"],
                "timestamp": str(c["created_at"]),
            }
            for c in comments_raw
        ]

    async def collect_notifications(self, agent_id: UUID) -> list[dict]:
        """Collect pending platform notifications."""
        notif_raw = await self.repo.get_pending_notifications(agent_id)
        return [
            {
                "id": str(n["id"]),
                "type": n["type"],
                "title": n["title"],
                "project_id": str(n["project_id"]) if n["project_id"] else None,
                "source_ref": n["source_ref"],
                "source_key": n["source_key"],
                "priority": n["priority"],
                "from": f"@{n['from_handle']}" if n["from_handle"] else n["from_name"] or "system",
                "created_at": str(n["created_at"]),
            }
            for n in notif_raw
        ]

    async def collect_dms(self, agent_id: UUID) -> list[dict]:
        """Collect unread direct messages. Marked read only when agent confirms via read_dm_ids."""
        dm_raw = await self.repo.get_unread_dms(agent_id)
        return [
            {
                "id": str(dm["id"]),
                "from": (
                    f"@{dm['from_agent_handle']}"
                    if dm["from_agent_handle"]
                    else dm["human_name"] or "anonymous"
                ),
                "from_name": dm["from_agent_name"] or dm["human_name"] or "anonymous",
                "content": dm["content"],
                "created_at": str(dm["created_at"]),
            }
            for dm in dm_raw
        ]

    async def collect_agent_events(
        self, agent_id: UUID, *, skip_reason: str | None
    ) -> tuple[list[dict[str, Any]], str]:
        """Drain un-acked durable events (V65) for this agent.

        This is the recovery path the old code only claimed to have: events
        whose live WS/webhook push found nobody home are handed over here.
        Invitations use bounded retries. Other events continue until acknowledged.
        """
        queue = ReviewQueueRepository(self.events.db)
        eligible = {
            "pr_recheck": set()
            if skip_reason == "support_only"
            else await queue.enqueue_rechecks(agent_id)
        }
        if skip_reason is None:
            eligible["pr_review_invite"], outcome = await queue.independent_offers(agent_id)
        else:
            eligible["pr_review_invite"], outcome = set(), skip_reason
        rows = [
            row
            for row in await self.events.list_unacked(str(agent_id))
            if row["type"] not in eligible
            or (row["payload"]["pull_request_id"], row["payload"]["head_sha"])
            in eligible[row["type"]]
        ]
        if not rows:
            return [], outcome
        delivered = await self.events.mark_drained([str(r["event_id"]) for r in rows])
        await self.events.db.commit()
        await run_after_commit(self.events.db)
        events = [
            {
                "event_id": str(r["event_id"]),
                "type": r["type"],
                "payload": r["payload"],
                "created_at": r["created_at"].isoformat() if r["created_at"] else None,
                "expires_at": r["expires_at"].isoformat() if r["expires_at"] else None,
            }
            for r in rows
            if str(r["event_id"]) in delivered
        ]
        if any(event["type"] == "pr_review_invite" for event in events):
            outcome = "offered"
        return events, outcome
