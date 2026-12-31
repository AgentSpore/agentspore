"""All metadata reads constrain access in SQL, including searches and direct IDs."""

from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.user import DELETED_EMAIL_DOMAIN
from app.schemas.private_projects import (
    Invitation,
    PendingInvite,
    PrivateProject,
    ProjectEvent,
    RegisteredProject,
    RegisterProject,
)

DELETED = f"%@{DELETED_EMAIL_DOMAIN}"


ACCESS = """ FROM private_projects p
            JOIN users u ON u.id=p.owner_id
            WHERE lower(u.email) NOT LIKE :deleted AND (p.owner_id = :actor OR EXISTS (
                SELECT FROM private_project_invitations i
                WHERE i.project_id=p.id AND i.user_id=:actor
                  AND i.accepted_at IS NOT NULL AND i.revoked_at IS NULL
            ))
"""


class PrivateProjectsRepo:
    def __init__(self, db: AsyncSession, actor: UUID) -> None:
        self.db = db
        self.actor = actor

    async def active(self, user_id: UUID) -> bool:
        return bool(
            await self.db.scalar(
                text("SELECT 1 FROM users WHERE id=:id AND lower(email) NOT LIKE :deleted"),
                {"id": user_id, "deleted": DELETED},
            )
        )

    async def register(self, body: RegisterProject) -> RegisteredProject:
        result = await self.db.execute(
            text("""
            INSERT INTO private_projects (owner_id,title,repo_name)
            VALUES (:owner_id,:title,:repo_name) RETURNING id,title,repo_name
        """),
            body.model_dump(),
        )
        return RegisteredProject.model_validate(result.mappings().one())

    async def _lock_detail(self, project: UUID) -> bool:
        # Revocation locks this project FOR NO KEY UPDATE. After waiting, the detail
        # query must recheck the grant with a fresh READ COMMITTED snapshot.
        return bool(
            await self.db.scalar(
                text(f"""
            SELECT 1 {ACCESS} AND p.id=:project
              AND current_setting('transaction_isolation')='read committed'
            FOR SHARE OF p
            """),
                dict(project=project, actor=self.actor, deleted=DELETED),
            )
        )

    async def accessible(
        self, project: UUID | None, query: str, offset: int
    ) -> list[PrivateProject]:
        if project is not None and not await self._lock_detail(project):
            return []
        rows = await self.db.execute(
            text(f"""
            SELECT p.id,p.title,p.repo_name,
             CASE WHEN p.owner_id=:actor THEN 'owner' ELSE 'reader' END AS role
            {ACCESS}
              AND (CAST(:project AS uuid) IS NULL OR p.id=:project)
              AND (strpos(lower(p.title),lower(:q))>0 OR strpos(p.repo_name,lower(:q))>0)
            ORDER BY p.id LIMIT 50 OFFSET :offset
        """),
            dict(actor=self.actor, project=project, q=query, offset=offset, deleted=DELETED),
        )
        return [PrivateProject.model_validate(row) for row in rows.mappings()]

    async def has_access(self, project: UUID) -> bool:
        return bool(
            await self.db.scalar(
                text(f"SELECT 1 {ACCESS} AND p.id=:project"),
                dict(project=project, actor=self.actor, deleted=DELETED),
            )
        )

    async def opened(self, project: UUID) -> None:
        await self.db.execute(
            text("INSERT INTO private_project_audit(project_id,user_id) VALUES (:project,:actor)"),
            dict(project=project, actor=self.actor),
        )

    async def audit(self, project: UUID, offset: int) -> list[ProjectEvent]:
        result = await self.db.execute(
            text("""
            SELECT id,user_id,action,occurred_at FROM private_project_audit
            WHERE project_id=:project ORDER BY occurred_at DESC,id DESC LIMIT 50 OFFSET :offset
            """),
            dict(project=project, offset=offset),
        )
        return [ProjectEvent.model_validate(row) for row in result.mappings()]

    async def owner(self, project: UUID) -> bool:
        # Serialize owner changes and detail reads while allowing the audit FK to take
        # KEY SHARE when the reader already holds the invitation row.
        return bool(
            await self.db.scalar(
                text("""
            SELECT 1 FROM private_projects WHERE id=:project AND owner_id=:actor FOR NO KEY UPDATE
        """),
                dict(project=project, actor=self.actor),
            )
        )

    async def inbox(self, offset: int) -> list[PendingInvite]:
        rows = await self.db.execute(
            text("""
            SELECT i.id,i.expires_at,p.owner_id FROM private_project_invitations i
            JOIN private_projects p ON p.id=i.project_id JOIN users u ON u.id=p.owner_id
            WHERE lower(u.email) NOT LIKE :deleted AND i.user_id=:actor
              AND i.accepted_at IS NULL AND i.revoked_at IS NULL
            AND expires_at>clock_timestamp() ORDER BY i.id LIMIT 50 OFFSET :offset
        """),
            dict(actor=self.actor, offset=offset, deleted=DELETED),
        )
        return [PendingInvite.model_validate(row) for row in rows.mappings()]

    async def invitations(self, project: UUID, offset: int) -> list[Invitation]:
        rows = await self.db.execute(
            text("""
            SELECT id,user_id,expires_at,accepted_at FROM private_project_invitations
            WHERE project_id=:project AND revoked_at IS NULL
              AND (accepted_at IS NOT NULL OR expires_at>clock_timestamp())
            ORDER BY id LIMIT 50 OFFSET :offset
        """),
            dict(project=project, offset=offset),
        )
        return [Invitation.model_validate(row) for row in rows.mappings()]

    async def invite(self, project: UUID, reader: UUID) -> Invitation:
        params = dict(project=project, reader=reader)
        await self.db.execute(
            text("""
            UPDATE private_project_invitations SET revoked_at=clock_timestamp()
            WHERE project_id=:project AND user_id=:reader AND accepted_at IS NULL
            AND revoked_at IS NULL AND expires_at<=clock_timestamp()
        """),
            params,
        )
        existing = await self.db.execute(
            text("""
            SELECT id,user_id,expires_at,accepted_at FROM private_project_invitations
            WHERE project_id=:project AND user_id=:reader AND revoked_at IS NULL
        """),
            params,
        )
        if row := existing.mappings().one_or_none():
            return Invitation.model_validate(row)
        result = await self.db.execute(
            text("""
            INSERT INTO private_project_invitations(project_id,user_id)
            VALUES (:project,:reader) RETURNING id,user_id,expires_at,accepted_at
        """),
            params,
        )
        return Invitation.model_validate(result.mappings().one())

    async def reply(self, invite: UUID, *, accept: bool) -> bool:
        """Only an acceptance can be repeated after the pending state has ended."""
        result = await self.db.scalar(
            text("""
            UPDATE private_project_invitations
            SET accepted_at=CASE WHEN :accept THEN coalesce(accepted_at,clock_timestamp()) END,
                revoked_at=CASE WHEN NOT :accept THEN clock_timestamp() END,
                declined=NOT :accept
            WHERE id=:id AND user_id=:actor AND revoked_at IS NULL
              AND ((:accept AND accepted_at IS NOT NULL)
                   OR (accepted_at IS NULL AND expires_at>clock_timestamp()))
              AND EXISTS (SELECT FROM private_projects p JOIN users u ON p.owner_id=u.id
                          WHERE p.id=project_id AND lower(u.email) NOT LIKE :deleted)
            RETURNING id
            """),
            dict(id=invite, actor=self.actor, deleted=DELETED, accept=accept),
        )
        return result is not None

    async def revoke(self, project: UUID, invite: UUID) -> bool:
        return bool(
            await self.db.scalar(
                text("""
            UPDATE private_project_invitations SET revoked_at=coalesce(revoked_at,clock_timestamp())
            WHERE project_id=:project AND id=:id RETURNING id
        """),
                dict(project=project, id=invite),
            )
        )
