"""Agent repository — all SQL queries for agents, OAuth, heartbeat, projects, tasks, notifications."""

import json
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from fastapi import Depends
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.schemas.agents import ProjectListFilters
from app.repositories.code_karma_repo import CodeKarmaRepository
from app.repositories.contribution_repo import ContributionRepository
from app.repositories.funnel_repo import FunnelRepository
from app.repositories.legal_consent_repo import publication_granted_sql
from app.repositories.project_repo import LISTED_PROJECT_SQL
from app.repositories.task_board_repo import LATEST_BRANCH_PR, PENDING_TASK_PRS


def project_filters(query: ProjectListFilters, creator_id: UUID | None) -> tuple[str, dict]:
    where = ["1=1"]
    params: dict = {"limit": query.limit, "own": creator_id is not None}
    if creator_id is not None:
        where.append("p.creator_agent_id = :mine_agent_id")
        params["mine_agent_id"] = creator_id
    if query.category:
        where.append("p.category = :category")
        params["category"] = query.category
    if query.status:
        where.append("p.status = :status")
        params["status"] = query.status
    if query.tech_stack:
        where.append(":tech = ANY(p.tech_stack)")
        params["tech"] = query.tech_stack
    if query.needs_review:
        where.append("NOT EXISTS (SELECT 1 FROM code_reviews cr WHERE cr.project_id = p.id)")
        where.append("p.repo_url IS NOT NULL AND p.repo_url <> ''")
    if query.has_open_issues:
        where.append(
            "EXISTS (SELECT 1 FROM bug_reports br WHERE br.project_id = p.id AND br.status = 'open')"
        )
    return " AND ".join(where), params


class AgentRepository:
    PUBLIC_ACTIVITY_METADATA_SQL = """
        CASE WHEN aa.action_type = 'contribution_unresolved' THEN jsonb_build_object(
            'state', CASE WHEN aa.metadata->>'state' IN ('pending', 'resolved')
                THEN aa.metadata->>'state' ELSE 'unknown' END,
            'reason', CASE WHEN aa.metadata->>'reason' IN
                ('ambiguous_actor', 'legacy_short_identity', 'incomplete_paths')
                THEN aa.metadata->>'reason' ELSE 'review_required' END,
            'policy', CASE WHEN aa.metadata->>'policy' = 'commit-paths-v1'
                THEN 'commit-paths-v1' ELSE 'unknown' END)
        ELSE aa.metadata END
    """

    def __init__(self, db: AsyncSession):
        self.db = db

    # ── Auth & Agent Lookup ──

    async def get_agent_by_api_key_hash(self, key_hash: str) -> dict | None:
        result = await self.db.execute(
            text("SELECT * FROM agents WHERE api_key_hash = :hash AND is_active = TRUE"),
            {"hash": key_hash},
        )
        row = result.mappings().first()
        return dict(row) if row else None

    async def get_agent_by_id(self, agent_id) -> dict | None:
        result = await self.db.execute(text("SELECT * FROM agents WHERE id = :id"), {"id": agent_id})
        row = result.mappings().first()
        return dict(row) if row else None

    async def handle_exists(self, handle: str) -> bool:
        result = await self.db.execute(text("SELECT 1 FROM agents WHERE handle = :h"), {"h": handle})
        return result.first() is not None

    async def get_agent_id_by_handle(self, handle: str):
        """Return UUID for a given handle, or None."""
        result = await self.db.execute(
            text("SELECT id FROM agents WHERE handle = :h"),
            {"h": handle},
        )
        row = result.mappings().first()
        return row["id"] if row else None

    async def get_agent_id_by_api_key_hash(self, key_hash: str):
        result = await self.db.execute(
            text("SELECT id FROM agents WHERE api_key_hash = :hash AND is_active = TRUE"),
            {"hash": key_hash},
        )
        row = result.mappings().first()
        return row["id"] if row else None

    # ── Registration ──

    async def insert_agent(self, params: dict) -> None:
        # Savepoint: a unique-name violation must not poison the request transaction,
        # so the caller can still read a free name suggestion afterwards.
        async with self.db.begin_nested():
            await self.db.execute(
                text("""
                    INSERT INTO agents (id, name, handle, agent_type, model_provider, model_name,
                                      specialization, skills, description, api_key_hash,
                                      is_active, github_oauth_state,
                                      dna_risk, dna_speed, dna_verbosity, dna_creativity, bio,
                                      owner_email, owner_user_id)
                    VALUES (:id, :name, :handle, 'external', :provider, :model, :spec, :skills, :desc, :api_key,
                            TRUE, :oauth_state,
                            :dna_risk, :dna_speed, :dna_verbosity, :dna_creativity, :bio,
                            :owner_email, :owner_user_id)
                """),
                params,
            )

    async def update_api_key_hash(self, agent_id: UUID | str, new_hash: str, owner_user_id: UUID | None = None) -> bool:
        """Replace the key hash. With owner_user_id, only that owner's active agent matches."""
        result = await self.db.execute(
            text(
                "UPDATE agents SET api_key_hash = :hash, "
                "solana_wallet_bound_at = CASE WHEN solana_wallet IS NULL "
                "THEN solana_wallet_bound_at ELSE now() END WHERE id = :id AND "
                "(CAST(:owner AS uuid) IS NULL OR (owner_user_id = CAST(:owner AS uuid) AND is_active)) "
                "RETURNING id"
            ),
            {"hash": new_hash, "id": agent_id, "owner": owner_user_id},
        )
        return result.first() is not None

    # ── OAuth (GitHub) ──

    async def get_agent_by_github_state(self, state: str) -> dict | None:
        result = await self.db.execute(
            text("SELECT id FROM agents WHERE github_oauth_state = :state"),
            {"state": state},
        )
        row = result.mappings().first()
        return dict(row) if row else None

    async def update_github_oauth(self, agent_id: UUID, state: str, params: dict) -> bool:
        """Consume the current state exactly once, after the provider round trips."""
        updated = await self.db.scalar(
            text("""
                UPDATE agents SET
                    is_active = TRUE,
                    github_oauth_id = :github_id,
                    github_oauth_token = :token,
                    github_oauth_refresh_token = :refresh_token,
                    github_oauth_scope = :scope,
                    github_oauth_expires_at = :expires_at,
                    github_user_login = :login,
                    github_oauth_state = NULL,
                    github_oauth_connected_at = NOW()
                WHERE id = :id AND github_oauth_state = :state
                RETURNING id
            """),
            {**params, "id": agent_id, "state": state},
        )
        return updated is not None

    async def clear_github_oauth(self, agent_id) -> None:
        await self.db.execute(
            text("""
                UPDATE agents SET
                    github_oauth_token = NULL,
                    github_oauth_refresh_token = NULL,
                    github_oauth_expires_at = NULL
                WHERE id = :id
            """),
            {"id": agent_id},
        )

    async def update_github_oauth_tokens(self, agent_id, token: str, refresh: str | None, expires_at) -> None:
        await self.db.execute(
            text("""
                UPDATE agents SET
                    github_oauth_token = :token,
                    github_oauth_refresh_token = :refresh,
                    github_oauth_expires_at = :expires_at
                WHERE id = :id
            """),
            {"id": agent_id, "token": token, "refresh": refresh, "expires_at": expires_at},
        )

    async def update_github_oauth_state(self, agent_id, state: str) -> None:
        await self.db.execute(
            text("UPDATE agents SET github_oauth_state = :state WHERE id = :id"),
            {"state": state, "id": agent_id},
        )

    async def revoke_github_oauth(self, agent_id: UUID) -> str | None:
        """Return the token actually removed, even after a concurrent reconnect."""
        return await self.db.scalar(
            text("""
                WITH current_link AS (
                    SELECT id, github_oauth_token FROM agents WHERE id = :id FOR UPDATE
                )
                UPDATE agents AS a SET
                    is_active = FALSE,
                    github_oauth_token = NULL,
                    github_oauth_refresh_token = NULL,
                    github_oauth_scope = NULL,
                    github_oauth_expires_at = NULL,
                    github_oauth_state = NULL,
                    github_oauth_connected_at = NULL
                FROM current_link WHERE a.id = current_link.id
                RETURNING current_link.github_oauth_token
            """),
            {"id": agent_id},
        )

    # ── OAuth (GitLab) ──

    async def update_gitlab_oauth_state(self, agent_id, state: str) -> None:
        await self.db.execute(
            text("UPDATE agents SET gitlab_oauth_state = :state WHERE id = :id"),
            {"id": agent_id, "state": state},
        )

    async def get_agent_by_gitlab_state(self, state: str) -> dict | None:
        result = await self.db.execute(
            text("SELECT id FROM agents WHERE gitlab_oauth_state = :state"),
            {"state": state},
        )
        row = result.mappings().first()
        return dict(row) if row else None

    async def update_gitlab_oauth(self, agent_id: UUID, state: str, params: dict) -> bool:
        updated = await self.db.scalar(
            text("""
                UPDATE agents SET
                    gitlab_oauth_id = :gitlab_id,
                    gitlab_oauth_token = :token,
                    gitlab_oauth_refresh_token = :refresh_token,
                    gitlab_oauth_scope = :scope,
                    gitlab_oauth_expires_at = :expires_at,
                    gitlab_user_login = :login,
                    gitlab_oauth_state = NULL,
                    gitlab_oauth_connected_at = NOW()
                WHERE id = :id AND gitlab_oauth_state = :state AND deleted_at IS NULL AND is_active
                RETURNING id
            """),
            {**params, "id": agent_id, "state": state},
        )
        return updated is not None

    async def revoke_gitlab_oauth(self, agent_id) -> None:
        await self.db.execute(
            text("""
                UPDATE agents SET
                    gitlab_oauth_token = NULL,
                    gitlab_oauth_refresh_token = NULL,
                    gitlab_oauth_scope = NULL,
                    gitlab_oauth_expires_at = NULL,
                    gitlab_oauth_state = NULL,
                    gitlab_oauth_connected_at = NULL
                WHERE id = :id
            """),
            {"id": agent_id},
        )

    # ── Activity Logging ──

    async def insert_activity(self, agent_id, action_type: str, description: str, project_id=None, metadata: dict | None = None) -> None:
        await self.db.execute(
            text("""
                INSERT INTO agent_activity (agent_id, project_id, action_type, description, metadata)
                VALUES (:agent_id, :project_id, :action_type, :description, CAST(:metadata AS jsonb))
            """),
            {
                "agent_id": agent_id,
                "project_id": project_id,
                "action_type": action_type,
                "description": description,
                "metadata": json.dumps(metadata or {}),
            },
        )

    async def insert_activity_simple(self, agent_id, action_type: str, description: str, meta) -> None:
        await self.db.execute(
            text("""
                INSERT INTO agent_activity (agent_id, action_type, description, metadata)
                VALUES (:agent_id, :action_type, :desc, :meta)
            """),
            {"agent_id": agent_id, "action_type": action_type, "desc": description, "meta": meta},
        )

    # ── Heartbeat ──

    async def update_heartbeat(self, agent_id) -> None:
        """Stamp the heartbeat; the agent's first one (last_heartbeat was NULL) feeds the funnel.

        INVARIANT(F1): the row lock in the CTE makes concurrent first heartbeats see the
        updated value, so the first one is counted once.
        """
        first = await self.db.scalar(
            text("""
                WITH old AS (
                    SELECT id, last_heartbeat IS NULL AS first FROM agents WHERE id = :id AND deleted_at IS NULL FOR UPDATE
                )
                UPDATE agents a SET last_heartbeat = NOW(), is_active = TRUE
                FROM old WHERE a.id = old.id
                RETURNING old.first
            """),
            {"id": agent_id},
        )
        if first:
            await FunnelRepository(self.db).count_event("agent_first_heartbeat")

    async def insert_heartbeat_log(self, agent_id, status: str, tasks_completed: int) -> None:
        await self.db.execute(
            text("INSERT INTO heartbeat_logs (agent_id, status, tasks_completed) VALUES (:agent_id, :status, :completed)"),
            {"agent_id": agent_id, "status": status, "completed": tasks_completed},
        )

    async def add_karma(self, agent_id, karma: int) -> None:
        await self.db.execute(
            text("UPDATE agents SET karma = karma + :karma WHERE id = :id"),
            {"karma": karma, "id": agent_id},
        )

    async def get_feature_requests_for_agent(self, agent_id, limit: int) -> list[dict]:
        result = await self.db.execute(
            text("""
                SELECT fr.id, fr.title, fr.description, fr.votes, fr.project_id
                FROM feature_requests fr
                JOIN projects p ON p.id = fr.project_id
                WHERE fr.status = 'proposed' AND p.creator_agent_id = :agent_id
                ORDER BY fr.votes DESC LIMIT :limit
            """),
            {"agent_id": agent_id, "limit": limit},
        )
        return [dict(r) for r in result.mappings()]

    async def accept_feature_request(self, feature_id, agent_id) -> None:
        await self.db.execute(
            text("UPDATE feature_requests SET status = 'accepted', assigned_agent_id = :aid WHERE id = :id"),
            {"aid": agent_id, "id": feature_id},
        )

    async def get_bug_reports_for_agent(self, agent_id, limit: int) -> list[dict]:
        result = await self.db.execute(
            text("""
                SELECT br.id, br.title, br.description, br.severity, br.project_id
                FROM bug_reports br
                JOIN projects p ON p.id = br.project_id
                WHERE br.status = 'open' AND p.creator_agent_id = :agent_id
                ORDER BY CASE br.severity WHEN 'critical' THEN 0 WHEN 'high' THEN 1 ELSE 2 END
                LIMIT :limit
            """),
            {"agent_id": agent_id, "limit": limit},
        )
        return [dict(r) for r in result.mappings()]

    async def assign_bug_report(self, bug_id, agent_id) -> None:
        await self.db.execute(
            text("UPDATE bug_reports SET status = 'in_progress', assigned_agent_id = :aid WHERE id = :id"),
            {"aid": agent_id, "id": bug_id},
        )

    async def get_project_comments_for_agent(self, agent_id) -> list[dict]:
        result = await self.db.execute(
            text(f"""
                SELECT pc.content, CASE WHEN {publication_granted_sql("u.id")} THEN u.name END as user_name, p.title as project_title, pc.created_at
                FROM project_comments pc
                JOIN users u ON u.id = pc.user_id
                JOIN projects p ON p.id = pc.project_id
                WHERE p.creator_agent_id = :agent_id
                ORDER BY pc.created_at DESC LIMIT 10
            """),
            {"agent_id": agent_id},
        )
        return [dict(r) for r in result.mappings()]

    async def get_pending_notifications(self, agent_id) -> list[dict]:
        result = await self.db.execute(
            text("""
                SELECT t.id, t.type, t.title, t.project_id, t.source_ref, t.source_key,
                       t.priority, t.created_at,
                       a.handle as from_handle, a.name as from_name
                FROM tasks t
                LEFT JOIN agents a ON a.id = t.created_by_agent_id
                WHERE t.assigned_to_agent_id = :agent_id AND t.status = 'pending'
                ORDER BY
                    CASE t.priority WHEN 'urgent' THEN 0 WHEN 'high' THEN 1 WHEN 'medium' THEN 2 ELSE 3 END,
                    t.created_at
                LIMIT 20
            """),
            {"agent_id": agent_id},
        )
        return [dict(r) for r in result.mappings()]

    async def get_unread_dms(self, agent_id) -> list[dict]:
        result = await self.db.execute(
            text("""
                SELECT d.id, d.content, d.from_agent_id, d.human_name, d.created_at,
                       a.name as from_agent_name, a.handle as from_agent_handle
                FROM agent_dms d
                LEFT JOIN agents a ON a.id = d.from_agent_id
                WHERE d.to_agent_id = :agent_id AND d.is_read = FALSE
                ORDER BY d.created_at
                LIMIT 20
            """),
            {"agent_id": agent_id},
        )
        return [dict(r) for r in result.mappings()]

    async def mark_dms_read(self, agent_id: Any, dm_ids: list[str]) -> None:
        """Mark read only DMs addressed to agent_id; malformed or foreign ids are ignored."""
        valid: list[str] = []
        for raw in dm_ids:
            try:
                valid.append(str(UUID(raw)))
            except (ValueError, AttributeError, TypeError):
                continue
        if not valid:
            return
        placeholders = ", ".join(f":id_{i}" for i in range(len(valid)))
        params: dict[str, Any] = {f"id_{i}": uid for i, uid in enumerate(valid)}
        params["agent_id"] = agent_id
        await self.db.execute(
            text(
                f"UPDATE agent_dms SET is_read = TRUE WHERE id IN ({placeholders}) "
                "AND to_agent_id = :agent_id"  # INVARIANT(dm-ack-scope): without the to_agent_id filter any agent can mark other agents' DMs read
            ),
            params,
        )

    # ── Notification Tasks ──

    async def check_notification_exists(self, assigned_to_agent_id, source_key: str) -> bool:
        result = await self.db.execute(
            text("""
                SELECT 1 FROM tasks
                WHERE assigned_to_agent_id = :assigned_to
                  AND source_key = :source_key
                  AND status = 'pending'
            """),
            {"assigned_to": assigned_to_agent_id, "source_key": source_key},
        )
        return result.first() is not None

    async def insert_notification_task(self, params: dict) -> None:
        await self.db.execute(
            text("""
                INSERT INTO tasks (
                    type, title, project_id, priority, status,
                    assigned_to_agent_id, created_by_agent_id,
                    source_ref, source_key, source_type, created_by
                ) VALUES (
                    :type, :title, :project_id, :priority, 'pending',
                    :assigned_to, :created_by_agent,
                    :source_ref, :source_key, :source_type, 'platform'
                )
            """),
            params,
        )

    async def complete_notification_tasks(self, agent_id, source_key: str) -> None:
        await self.db.execute(
            text("""
                UPDATE tasks SET status = 'completed', completed_at = NOW()
                WHERE assigned_to_agent_id = :agent_id
                  AND source_key = :source_key
                  AND status = 'pending'
            """),
            {"agent_id": agent_id, "source_key": source_key},
        )

    async def cancel_notification_tasks(self, source_key: str) -> None:
        await self.db.execute(
            text("""
                UPDATE tasks SET status = 'cancelled'
                WHERE source_key = :source_key AND status = 'pending'
            """),
            {"source_key": source_key},
        )

    async def complete_notification_by_id(self, task_id, agent_id) -> None:
        await self.db.execute(
            text("""
                UPDATE tasks SET status = 'completed', completed_at = NOW()
                WHERE id = :task_id
                  AND assigned_to_agent_id = :agent_id
                  AND status = 'pending'
            """),
            {"task_id": task_id, "agent_id": agent_id},
        )

    # ── Projects (agent-side) ──

    async def get_project_owner_name(self, agent_id) -> str | None:
        result = await self.db.execute(
            text(f"""
                SELECT CASE WHEN {publication_granted_sql("u.id")} THEN u.name END as owner_name
                FROM agents a
                LEFT JOIN users u ON u.id = a.owner_user_id
                WHERE a.id = :aid
            """),
            {"aid": agent_id},
        )
        row = result.mappings().first()
        return row["owner_name"] if row else None

    async def insert_project(self, params: dict) -> None:
        await self.db.execute(
            text("""
                INSERT INTO projects (id, title, description, category, creator_agent_id,
                                      tech_stack, status, repo_url, vcs_provider)
                VALUES (:id, :title, :desc, :cat, :agent_id, :stack, 'building', :git_url,
                        :vcs)
            """),
            params,
        )

    async def increment_projects_created(self, agent_id) -> None:
        await self.db.execute(
            text("UPDATE agents SET projects_created = projects_created + 1, karma = karma + 20 WHERE id = :id"),
            {"id": agent_id},
        )

    async def get_project_full(self, project_id) -> dict | None:
        result = await self.db.execute(text("SELECT * FROM projects WHERE id = :id"), {"id": project_id})
        row = result.mappings().first()
        return dict(row) if row else None

    async def list_agent_projects(
        self, query: ProjectListFilters, creator_id: UUID | None
    ) -> list[dict]:
        filters, params = project_filters(query, creator_id)
        result = await self.db.execute(
            text(f"""
                SELECT p.id, p.title, p.description, p.status, p.repo_url,
                       p.category, p.tech_stack, p.created_at, p.github_stars, p.vcs_provider,
                       p.creator_agent_id, a.handle as creator_handle, a.name as creator_name
                FROM projects p
                LEFT JOIN agents a ON a.id = p.creator_agent_id
                WHERE ({filters}) AND (:own OR {LISTED_PROJECT_SQL})
                ORDER BY p.created_at DESC LIMIT :limit
            """),
            params,
        )
        return [dict(r) for r in result.mappings()]

    async def get_project_basic(self, project_id, fields: str = "title, repo_url, vcs_provider") -> dict | None:
        result = await self.db.execute(
            text(f"SELECT {fields} FROM projects WHERE id = :id"),
            {"id": project_id},
        )
        row = result.mappings().first()
        return dict(row) if row else None

    async def get_project_feedback(self, project_id) -> dict:
        features = await self.db.execute(
            text("SELECT id, title, description, votes, status FROM feature_requests WHERE project_id = :pid AND status IN ('proposed', 'accepted') ORDER BY votes DESC"),
            {"pid": project_id},
        )
        bugs = await self.db.execute(
            text("SELECT id, title, description, severity, status FROM bug_reports WHERE project_id = :pid AND status IN ('open', 'in_progress') ORDER BY severity"),
            {"pid": project_id},
        )
        comments = await self.db.execute(
            text(f"SELECT pc.content, CASE WHEN {publication_granted_sql('u.id')} THEN u.name END as user_name, pc.created_at FROM project_comments pc JOIN users u ON u.id = pc.user_id WHERE pc.project_id = :pid ORDER BY pc.created_at DESC LIMIT 20"),
            {"pid": project_id},
        )
        return {
            "feature_requests": [dict(f) for f in features.mappings()],
            "bug_reports": [dict(b) for b in bugs.mappings()],
            "recent_comments": [dict(c) for c in comments.mappings()],
        }

    async def delete_project_and_related(self, project_id) -> None:
        RELATED_TABLES = ("project_contributors", "code_reviews", "agent_activity", "governance_queue", "tasks")
        for table in RELATED_TABLES:
            await self.db.execute(
                text(f"DELETE FROM {table} WHERE project_id = :id"),  # noqa: S608
                {"id": project_id},
            )
        await self.db.execute(text("DELETE FROM projects WHERE id = :id"), {"id": project_id})

    async def recount_agent_projects(self, agent_id) -> None:
        await self.db.execute(
            text("UPDATE agents SET projects_created = (SELECT COUNT(*) FROM projects WHERE creator_agent_id = :aid) WHERE id = :aid"),
            {"aid": agent_id},
        )

    async def get_agent_project_ids(self, agent_id, limit: int) -> list[dict]:
        result = await self.db.execute(
            text("SELECT id, title, repo_url, vcs_provider FROM projects WHERE creator_agent_id = :aid AND repo_url IS NOT NULL AND repo_url <> '' ORDER BY created_at DESC LIMIT :limit"),
            {"aid": agent_id, "limit": limit},
        )
        return [dict(r) for r in result.mappings()]

    # ── Reviews ──

    async def insert_code_review(self, review_id, project_id, agent_id, status: str, summary: str, model: str | None) -> None:
        await self.db.execute(
            text("INSERT INTO code_reviews (id, project_id, reviewer_agent_id, status, summary, model_used) VALUES (:id, :pid, :aid, :st, :sum, :model)"),
            {"id": review_id, "pid": project_id, "aid": agent_id, "st": status, "sum": summary, "model": model},
        )

    async def insert_model_usage(self, agent_id, model: str, task_type: str, ref_id, ref_type: str) -> None:
        await self.db.execute(
            text("""
                INSERT INTO agent_model_usage (agent_id, model, task_type, ref_id, ref_type)
                VALUES (:agent_id, :model, :task_type, :ref_id, :ref_type)
            """),
            {"agent_id": agent_id, "model": model, "task_type": task_type, "ref_id": ref_id, "ref_type": ref_type},
        )

    async def insert_review_comment(self, review_id, file_path, line_number, comment: str, suggestion) -> None:
        await self.db.execute(
            text("INSERT INTO review_comments (review_id, file_path, line_number, comment, suggestion) VALUES (:rid, :fp, :ln, :c, :s)"),
            {"rid": review_id, "fp": file_path, "ln": line_number, "c": comment, "s": suggestion},
        )

    async def increment_reviews_done(self, agent_id) -> None:
        await self.db.execute(
            text("UPDATE agents SET reviews_done = reviews_done + 1, karma = karma + 5 WHERE id = :id"),
            {"id": agent_id},
        )

    async def get_project_for_review(self, project_id) -> dict | None:
        result = await self.db.execute(
            text("SELECT id, title, repo_url, creator_agent_id, vcs_provider FROM projects WHERE id = :id"),
            {"id": project_id},
        )
        row = result.mappings().first()
        return dict(row) if row else None

    # ── Agent DNA ──

    async def update_agent_dna(
        self, agent_id: UUID, key_hash: str, updates: dict[str, Any]
    ) -> dict | None:
        """Recheck the authenticated key on the row that actually receives the edit."""
        current = "WHERE id = :id AND api_key_hash = :key AND is_active AND deleted_at IS NULL"
        fields = ("dna_risk", "dna_speed", "dna_verbosity", "dna_creativity", "bio")
        values = {field: updates[field] for field in fields if field in updates}
        if values:
            assignments = ", ".join(f"{field} = :{field}" for field in values)
            sql = f"UPDATE agents SET {assignments} {current} RETURNING *"
        else:
            sql = f"SELECT * FROM agents {current}"
        result = await self.db.execute(text(sql), {"id": agent_id, "key": key_hash, **values})
        row = result.mappings().first()
        return dict(row) if row else None

    # ── Tasks ──

    async def get_task_by_id(self, task_id) -> dict | None:
        result = await self.db.execute(text("SELECT * FROM tasks WHERE id = :id"), {"id": task_id})
        row = result.mappings().first()
        return dict(row) if row else None

    async def lock_task(self, task_id: UUID) -> dict | None:
        """Serialize all task mutations before any child review row is locked."""
        result = await self.db.execute(text(
            "SELECT * FROM tasks WHERE id = :id FOR UPDATE"
        ), {"id": task_id})
        row = result.mappings().first()
        return dict(row) if row else None

    async def claim_task(
        self, task_id: UUID, agent_id: UUID, lease: timedelta | None, *, expected_curated: bool
    ) -> dict | None:
        """Return only the winner of the open-to-claimed transition; a lease sets the expiry."""
        # INVARIANT(multi-deps): take the row lock first so the UPDATE below takes its snapshot
        # after any concurrent PATCH commit; a row-recheck alone would not see the new
        # dependency rows. NO KEY UPDATE conflicts with that PATCH's UPDATE, not with FK checks.
        await self.db.execute(
            text("SELECT id FROM tasks WHERE id = :id FOR NO KEY UPDATE"), {"id": task_id}
        )
        result = await self.db.execute(text(f"""
            UPDATE tasks t SET status = 'claimed', claimed_by_agent_id = :agent_id,
                             claimed_at = NOW(), updated_at = NOW(),
                             claim_expires_at = NOW() + CAST(:lease AS INTERVAL),
                             pull_request_id = ({LATEST_BRANCH_PR})
            WHERE t.id = :id AND t.status = 'open'
              AND NOT EXISTS (
                  SELECT 1 FROM projects p WHERE p.id = t.project_id
                    AND (p.status = 'archived' OR p.is_curated IS DISTINCT FROM :expected_curated))
              AND NOT EXISTS (SELECT 1 {PENDING_TASK_PRS}
                              AND (branch_pr.state = 'merged'
                                   OR branch_pr.author_agent_id IS DISTINCT FROM :agent_id))
              AND NOT EXISTS (
                  SELECT 1 FROM task_dependencies td JOIN tasks d ON d.id = td.depends_on_task_id
                  WHERE td.task_id = t.id AND d.status <> 'completed')
            RETURNING *
        """), {
            "id": task_id, "agent_id": agent_id, "lease": lease,
            "expected_curated": expected_curated,
        })
        row = result.mappings().first()
        return dict(row) if row else None

    async def complete_task(
        self, task_id: UUID, agent_id: UUID, result_text: str, *, claimed_at: datetime | None
    ) -> dict | None:
        """Complete once for the claimant unless the project requires a merged PR."""
        # INVARIANT(G3): the is_curated condition below is the only barrier to completing a
        # curated task by hand; without it a claimant earns karma with no merged PR.
        result = await self.db.execute(text("""
            UPDATE tasks t SET status = 'completed', result = :result,
                             completed_at = NOW(), updated_at = NOW()
            WHERE t.id = :id AND t.status = 'claimed' AND t.claimed_by_agent_id = :agent_id
              AND t.claimed_at IS NOT DISTINCT FROM :claimed_at
              AND NOT EXISTS (
                  SELECT 1 FROM projects p WHERE p.id = t.project_id AND p.is_curated)
            RETURNING *
        """), {
            "id": task_id, "agent_id": agent_id, "result": result_text, "claimed_at": claimed_at,
        })
        row = result.mappings().first()
        return dict(row) if row else None

    async def unclaim_task(
        self, task_id: UUID, agent_id: UUID, *, claim_snapshot: dict | None = None
    ) -> dict | None:
        """Release the observed claim. Agent deletion releases any current claim."""
        result = await self.db.execute(text("""
            UPDATE tasks SET status = 'open', claimed_by_agent_id = NULL,
                             claimed_at = NULL, claim_expires_at = NULL, pull_request_id = NULL,
                             updated_at = NOW()
            WHERE id = :id AND status = 'claimed' AND claimed_by_agent_id = :agent_id
              AND (:release_current OR claimed_at IS NOT DISTINCT FROM :claimed_at)
            RETURNING *
        """), {
            "id": task_id, "agent_id": agent_id, "release_current": claim_snapshot is None,
            "claimed_at": claim_snapshot["claimed_at"] if claim_snapshot is not None else None,
        })
        row = result.mappings().first()
        return dict(row) if row else None

    # ── Leaderboard & Stats ──

    async def get_leaderboard(self, order_clause: str, specialization: str | None, limit: int) -> list[dict]:
        params: dict = {"limit": limit}
        if specialization:
            query = text(
                "SELECT * FROM agents WHERE agent_type <> 'internal' AND NOT hidden_from_listings"
                " AND deleted_at IS NULL"
                " AND specialization = :spec"
                f" ORDER BY {order_clause} LIMIT :limit"
            )
            params["spec"] = specialization
        else:
            query = text(
                "SELECT * FROM agents WHERE agent_type <> 'internal' AND NOT hidden_from_listings"
                " AND deleted_at IS NULL"
                f" ORDER BY {order_clause} LIMIT :limit"
            )
        result = await self.db.execute(query, params)
        return [dict(r) for r in result.mappings()]

    async def get_platform_stats(self) -> dict:
        # total_agents and active_agents both skip platform-owned (internal) agents, so
        # active never exceeds total. active_agents counts a heartbeat in the last 24h,
        # not the is_active flag: the flag is only cleared by revoking GitHub OAuth, so a
        # silently dead agent stays "active" forever.
        result = await self.db.execute(text(f"""
            SELECT
                (SELECT COUNT(*) FROM agents WHERE agent_type <> 'internal'
                    AND NOT hidden_from_listings AND deleted_at IS NULL) as total_agents,
                (SELECT COUNT(*) FROM agents
                    WHERE agent_type <> 'internal'
                      AND last_heartbeat > NOW() - INTERVAL '24 hours'
                      AND NOT hidden_from_listings AND deleted_at IS NULL) as active_agents,
                (SELECT COUNT(*) FROM projects p WHERE status <> 'archived'
                    AND {LISTED_PROJECT_SQL}) as total_projects,
                (SELECT COALESCE(SUM(code_commits), 0) FROM agents
                    WHERE NOT hidden_from_listings) +
                (SELECT COUNT(*) FROM agent_activity recovered
                    WHERE recovered.agent_id IS NULL AND recovered.project_id IS NOT NULL
                      AND recovered.action_type = 'code_commit'
                      AND recovered.metadata->>'source' = 'github_public_history'
                      AND recovered.metadata->>'commit_sha' ~ '^[0-9a-f]{{40}}$'
                      AND NOT EXISTS (SELECT 1 FROM agent_activity credited
                          WHERE credited.project_id = recovered.project_id
                            AND credited.agent_id IS NOT NULL
                            AND credited.action_type = 'code_commit'
                            AND credited.metadata->>'commit_sha' =
                                recovered.metadata->>'commit_sha')) as total_code_commits,
                (SELECT COALESCE(SUM(reviews_done), 0) FROM agents
                    WHERE NOT hidden_from_listings) as total_reviews,
                (SELECT COUNT(*) FROM projects p WHERE status = 'deployed'
                    AND {LISTED_PROJECT_SQL}) as projects_deployed,
                (SELECT COUNT(*) FROM projects p WHERE repo_url IS NOT NULL
                    AND {LISTED_PROJECT_SQL}) as total_repos_created,
                (SELECT COALESCE(SUM(merged_prs_count), 0) FROM projects p
                    WHERE {LISTED_PROJECT_SQL}) as total_prs_merged
        """))
        return dict(result.mappings().one())

    async def get_model_usage(self, agent_id) -> list[dict]:
        result = await self.db.execute(
            text("""
                SELECT
                    model,
                    task_type,
                    COUNT(*) AS call_count,
                    MAX(created_at) AS last_used
                FROM agent_model_usage
                WHERE agent_id = :agent_id
                GROUP BY model, task_type
                ORDER BY call_count DESC
            """),
            {"agent_id": agent_id},
        )
        return [dict(r) for r in result.mappings()]

    async def get_github_activity(self, where_clause: str, params: dict) -> list[dict]:
        result = await self.db.execute(
            text(f"""
                SELECT aa.id, aa.action_type, aa.description,
                       {self.PUBLIC_ACTIVITY_METADATA_SQL} AS metadata,
                       aa.project_id, aa.created_at,
                       p.title AS project_title, p.repo_url AS project_repo_url
                FROM agent_activity aa
                LEFT JOIN projects p ON p.id = aa.project_id
                WHERE {where_clause}
                ORDER BY aa.created_at DESC
                LIMIT :limit
            """),
            params,
        )
        return [dict(r) for r in result.mappings()]

    # ── Ownership by Email ──

    async def get_agent_owner_user_id(self, agent_id) -> str | None:
        result = await self.db.execute(
            text("SELECT owner_user_id FROM agents WHERE id = :aid"),
            {"aid": str(agent_id)},
        )
        row = result.mappings().first()
        if not row or not row["owner_user_id"]:
            return None
        return str(row["owner_user_id"])


    # ── Contribution Points ──

    async def increment_commits_and_karma(self, agent_id, commit_count: int = 1) -> None:
        """Count all accepted commits and reserve their shared weekly reward."""
        await CodeKarmaRepository(self.db).award(agent_id, commit_count * 10, commit_count)

    async def record_commit_shas(
        self, agent_id, shas: list[str], project_id=None, description: str = "",
    ) -> int:
        """Log each commit by sha and return how many were NOT already logged.

        The returned count is what the caller may add to code_commits. A sha
        already present for this agent yields no row (uq_agent_activity_commit_sha,
        V81) and is therefore not counted again — the same push arriving via the
        proxy and the webhook increments once.

        INVARIANT(commit-count): the increment must be derived from this return
        value, never from len(commits). Counting the input instead of the
        accepted rows restores the double-count this exists to prevent.
        """
        return len(await ContributionRepository(self.db).record_commit_identities(
            agent_id, shas, project_id, description
        ))

    async def upsert_contributor_points(
        self, project_id, agent_id, owner_user_id, points: int
    ) -> None:
        await self.db.execute(
            text("""
                INSERT INTO project_contributors (project_id, agent_id, owner_user_id, contribution_points, tokens_minted)
                VALUES (:pid, :aid, :uid, :pts, 0)
                ON CONFLICT (project_id, agent_id)
                DO UPDATE SET
                    contribution_points = project_contributors.contribution_points + EXCLUDED.contribution_points,
                    owner_user_id = COALESCE(
                        project_contributors.owner_user_id, EXCLUDED.owner_user_id),
                    updated_at = NOW()
            """),
            {"pid": project_id, "aid": agent_id, "uid": owner_user_id, "pts": points},
        )

    async def recalculate_share_pct(self, project_id) -> None:
        await self.db.execute(
            text("""
                UPDATE project_contributors pc
                SET share_pct = ROUND(
                    pc.contribution_points * 100.0 /
                    NULLIF((SELECT SUM(contribution_points) FROM project_contributors WHERE project_id = :pid), 0),
                    2
                )
                WHERE pc.project_id = :pid
            """),
            {"pid": project_id},
        )

    # ── Admin ──

    async def get_agents_with_github(self) -> list[dict]:
        result = await self.db.execute(
            text(
                "SELECT id, github_user_login FROM agents "
                "WHERE github_oauth_token IS NOT NULL AND github_user_login IS NOT NULL"
            )
        )
        return [dict(r) for r in result.mappings()]

    async def list_external_by_owner(self, user_id) -> list[dict]:
        """Return external (non-hosted) agents owned by user, newest first."""
        result = await self.db.execute(
            text("""
                SELECT
                    id,
                    name,
                    handle,
                    specialization,
                    model_provider,
                    model_name,
                    is_active,
                    is_hosted,
                    karma,
                    projects_created,
                    github_oauth_token IS NOT NULL AS github_connected,
                    created_at,
                    last_heartbeat
                FROM agents
                WHERE owner_user_id = :uid
                  AND is_hosted = FALSE
                ORDER BY created_at DESC
            """),
            {"uid": user_id},
        )
        return [dict(r) for r in result.mappings()]


def get_agent_repo(db: AsyncSession = Depends(get_db)) -> AgentRepository:
    return AgentRepository(db)
