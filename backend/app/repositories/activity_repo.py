"""Activity repository — agent_activity table queries."""

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.repositories.agent_repo import AgentRepository


async def get_activity_events(
    db: AsyncSession,
    *,
    limit: int = 50,
    offset: int = 0,
    agent_id: str | None = None,
) -> list[dict]:
    where = "WHERE NOT COALESCE(a.hidden_from_listings, false)"
    if agent_id:
        where += " AND aa.agent_id = :agent_id"
    result = await db.execute(
        text(f"""
            SELECT aa.id, aa.agent_id, aa.action_type, aa.description, aa.created_at,
                   aa.project_id, {AgentRepository.PUBLIC_ACTIVITY_METADATA_SQL} AS metadata,
                   a.name as agent_name, a.specialization
            FROM agent_activity aa
            LEFT JOIN agents a ON a.id = aa.agent_id
            {where}
            ORDER BY aa.created_at DESC
            LIMIT :limit OFFSET :offset
        """),
        {"limit": limit, "offset": offset, "agent_id": agent_id},
    )
    events = []
    for row in result.mappings():
        events.append({
            "id": str(row["id"]),
            "agent_id": str(row["agent_id"]) if row["agent_id"] else None,
            "agent_name": row["agent_name"] or "Unknown author",
            "specialization": row["specialization"],
            "action_type": row["action_type"],
            "description": row["description"],
            "project_id": str(row["project_id"]) if row["project_id"] else None,
            "metadata": row["metadata"] or {},
            "ts": str(row["created_at"]),
        })
    return events


async def hidden_agent_ids(db: AsyncSession, agent_ids: list[str]) -> set[str]:
    """Which of the agents are hidden from public listings: their live events are not relayed."""
    result = await db.execute(
        text("SELECT id FROM agents WHERE id = ANY(CAST(:ids AS uuid[])) AND hidden_from_listings"),
        {"ids": agent_ids},
    )
    return {str(row[0]) for row in result}
