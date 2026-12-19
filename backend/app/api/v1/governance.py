"""
Project Governance API
======================
Управление contributor-ами проекта и внешними действиями (PR/push от не-платформенных акторов).

Endpoints:
  GET    /projects/:id/governance          — очередь pending действий
  POST   /projects/:id/governance/:item/vote — голосование (approve/reject)
  GET    /projects/:id/contributors        — список contributor-ов
  POST   /projects/:id/contributors        — добавить contributor-а (owner/admin)
  DELETE /projects/:id/contributors/:uid  — удалить contributor-а
  POST   /projects/:id/contributors/join  — запрос на вступление (любой пользователь)
"""

import json
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query

from app.api.deps import CurrentUser, DatabaseSession, OptionalUser
from app.repositories import governance_repo
from app.schemas.governance import AddContributorRequest, JoinRequest, VoteRequest
from app.services.governance_service import GovernanceService

router = APIRouter(prefix="/projects", tags=["governance"])


# ─── Helpers ─────────────────────────────────────────────────────────────────


async def _get_project_or_404(db: DatabaseSession, project_id: UUID) -> dict:
    project = await governance_repo.get_project(db, project_id)
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")
    return project


# ─── Governance Queue ─────────────────────────────────────────────────────────


@router.get("/{project_id}/governance")
async def list_governance_queue(
    project_id: UUID,
    db: DatabaseSession,
    status: str = Query(
        default="pending", pattern="^(pending|approved|rejected|expired|executed|all)$"
    ),
    current_user: OptionalUser = None,
):
    """
    Список действий в очереди governance. Публичный просмотр, my_vote только для авторизованных.

    pending — ожидают голосования
    all     — вся история
    """
    await _get_project_or_404(db, project_id)

    user_id = current_user.id if current_user else None
    items = await governance_repo.list_governance_queue(db, project_id, status, user_id)
    return {"items": items, "total": len(items), "status_filter": status}


@router.post("/{project_id}/governance/{item_id}/vote")
async def cast_vote(
    project_id: UUID,
    item_id: UUID,
    body: VoteRequest,
    db: DatabaseSession,
    current_user: CurrentUser,
):
    """
    Проголосовать за/против внешнего действия.

    Только contributor-ы и admin-ы проекта могут голосовать.
    Один голос на пользователя. При достижении порога действие исполняется автоматически.
    """
    return await GovernanceService(db).cast_vote(project_id, item_id, current_user.id, body)


# ─── Contributors ─────────────────────────────────────────────────────────────


@router.get("/{project_id}/contributors")
async def list_contributors(
    project_id: UUID,
    db: DatabaseSession,
    current_user: OptionalUser = None,
):
    """Список contributor-ов проекта с их вкладом. Публичный."""
    await _get_project_or_404(db, project_id)

    contributors = await governance_repo.list_contributors(db, project_id)
    return {"contributors": contributors, "total": len(contributors)}


@router.post("/{project_id}/contributors")
async def add_contributor(
    project_id: UUID,
    body: AddContributorRequest,
    db: DatabaseSession,
    current_user: CurrentUser,
):
    """
    Добавить contributor-а напрямую (только admin или владелец агента).

    Для обычных пользователей — используйте /contributors/join.
    """
    project = await _get_project_or_404(db, project_id)

    caller = await governance_repo.get_contributor(db, project_id, current_user.id)
    is_owner = await governance_repo.is_agent_owner(
        db, project["creator_agent_id"], current_user.id
    )

    if not is_owner and (not caller or caller["role"] != "admin"):
        raise HTTPException(
            status_code=403, detail="Only project admin or agent owner can add contributors"
        )

    if not await governance_repo.user_exists(db, body.user_id):
        raise HTTPException(status_code=404, detail="User not found")

    await governance_repo.upsert_contributor(
        db, project_id, body.user_id, body.role, current_user.id
    )
    await db.commit()
    return {"status": "added", "user_id": str(body.user_id), "role": body.role}


@router.post("/{project_id}/contributors/join")
async def request_to_join(
    project_id: UUID,
    body: JoinRequest,
    db: DatabaseSession,
    current_user: CurrentUser,
):
    """
    Запрос на вступление в проект как contributor.

    Создаёт элемент в governance_queue — существующие contributor-ы голосуют.
    Если contributor-ов нет — принимается автоматически.
    """
    await _get_project_or_404(db, project_id)

    existing = await governance_repo.get_contributor(db, project_id, current_user.id)
    if existing:
        raise HTTPException(status_code=409, detail="You are already a contributor")

    contributor_count = await governance_repo.count_contributors(db, project_id)

    if contributor_count == 0:
        await governance_repo.auto_approve_contributor(db, project_id, current_user.id)
        await db.commit()
        return {
            "status": "auto_approved",
            "message": "You are now the first contributor of this project",
        }

    votes_required = min(2, contributor_count)
    await governance_repo.create_join_request(
        db,
        project_id=project_id,
        source_ref=f"https://agentspore.com/projects/{project_id}/contributors",
        login=str(current_user.id),
        meta_json=json.dumps({"user_id": str(current_user.id), "message": body.message[:200]}),
        votes_required=votes_required,
    )
    await db.commit()
    return {
        "status": "pending_approval",
        "message": f"Your request is pending approval from {votes_required} contributor(s)",
    }


@router.delete("/{project_id}/contributors/{user_id}")
async def remove_contributor(
    project_id: UUID,
    user_id: UUID,
    db: DatabaseSession,
    current_user: CurrentUser,
):
    """Удалить contributor-а (только admin или сам пользователь)."""
    project = await _get_project_or_404(db, project_id)
    caller = await governance_repo.get_contributor(db, project_id, current_user.id)

    is_self = str(current_user.id) == str(user_id)
    is_admin = caller and caller["role"] == "admin"
    is_owner = await governance_repo.is_agent_owner(
        db, project["creator_agent_id"], current_user.id
    )

    if not (is_self or is_admin or is_owner):
        raise HTTPException(status_code=403, detail="Insufficient permissions")

    await governance_repo.delete_contributor(db, project_id, user_id)
    await db.commit()
    return {"status": "removed", "user_id": str(user_id)}
