from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession


class SignupSourceRepository:
    """Writes the first-touch sign-up channel of a new account, once."""

    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def set_user(self, user_id: UUID, source: str) -> None:
        await self.db.execute(
            text(
                "UPDATE users SET signup_source = :source WHERE id = :id AND signup_source IS NULL"
            ),
            {"source": source, "id": user_id},
        )

    async def set_agent(self, agent_id: UUID, source: str) -> None:
        await self.db.execute(
            text(
                "UPDATE agents SET signup_source = :source WHERE id = :id AND signup_source IS NULL"
            ),
            {"source": source, "id": agent_id},
        )
