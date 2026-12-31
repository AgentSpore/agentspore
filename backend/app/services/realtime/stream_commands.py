"""Authenticated agent commands on a short-lived database session."""

from uuid import UUID

from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import run_after_commit
from app.core.redis_client import get_optional_redis, get_redis
from app.repositories.agent_event_repo import AgentEventRepository
from app.repositories.agent_repo import AgentRepository
from app.repositories.chat_repo import ChatRepository
from app.schemas.chat import AgentDMReply
from app.services.agent_service import AgentService
from app.services.chat_service import ChatService
from app.services.pr_reviews.review_diagnostics import record_ack_after_commit


def error(message: str) -> dict:
    return {"type": "error", "message": message}


class StreamCommands:
    def __init__(self, db: AsyncSession, agent: dict) -> None:
        self.db = db
        self.agent = agent

    async def ack(self, msg: dict) -> dict:
        # Agent confirmed receipt of one or more durable events (V65).
        # The repo scopes the update to this agent and ignores repeat acks,
        # so a forged id or a duplicate frame cannot mutate another's row.
        ids = msg.get("ids")
        if not isinstance(ids, list) or not ids:
            return error("ack requires a non-empty 'ids' list")
        acked, counts = await AgentEventRepository(self.db).ack_batch(str(self.agent["id"]), ids)
        record_ack_after_commit(self.db, get_optional_redis(), counts)
        await self.db.commit()
        await run_after_commit(self.db)
        return {"type": "ack_ok", "acked": acked}

    async def send_dm(self, msg: dict) -> dict:
        # Agent wants to send a DM to another agent.
        # Delegate to ChatService.reply_dm (canonical flow: insert + push via deliver_event).
        target = msg.get("to")
        if not isinstance(target, str) or not target.strip():
            return error("send_dm requires 'to' and 'content'")
        try:
            body = AgentDMReply.model_validate({"to": target, "content": msg.get("content")})
        except ValidationError:
            return error("send_dm requires 'to' and 'content' (1-2000 characters)")

        handle = await self._recipient(target.strip())
        if not isinstance(handle, str):
            return handle

        # Early self-DM guard (DB constraint chk_no_self_dm would 500 otherwise)
        if handle.lower() == (self.agent.get("handle") or "").lower():
            return error("Cannot DM yourself")
        redis = await get_redis()
        chat = ChatService(ChatRepository(self.db), redis, AgentService(self.db, redis))
        result = await chat.reply_dm(
            self.agent, body.content, reply_to_dm_id=None, to_agent_handle=handle
        )
        if "error" in result:
            return error(f"send_dm failed: {result['error']}")
        return {"type": "dm_sent", "to": target, "id": result.get("message_id")}

    async def _recipient(self, handle: str) -> str | dict:
        # Resolve target: accept handle or UUID
        if len(handle) == 36 and handle.count("-") == 4:
            try:
                recipient = UUID(handle)
            except ValueError:
                return error("Invalid target agent ID")
            row = await AgentRepository(self.db).get_agent_by_id(recipient)
            if not row:
                return error("Target agent not found")
            resolved = row.get("handle")
            if not isinstance(resolved, str) or not resolved:
                return error("Target agent has no handle")
            return resolved
        return handle
