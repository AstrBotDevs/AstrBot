from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col, delete, desc, select, update

from astrbot.core.db.models import (
    ChatUIProject,
    PlatformSession,
    SessionProjectRelation,
)


@dataclass(slots=True)
class ProjectRepository:
    """Manage WebChat projects and their session membership."""

    _session: AsyncSession

    async def create(
        self,
        creator: str,
        title: str,
        emoji: str | None = "📁",
        description: str | None = None,
        workspace_type: str = "session",
        workspace_path: str | None = None,
    ) -> ChatUIProject:
        """Create a new ChatUI project."""
        project = ChatUIProject(
            creator=creator,
            title=title,
            emoji=emoji,
            description=description,
            workspace_type=workspace_type,
            workspace_path=workspace_path,
        )
        self._session.add(project)
        await self._session.flush()
        await self._session.refresh(project)
        return project

    async def get(self, project_id: str) -> ChatUIProject | None:
        """Get a ChatUI project by its ID."""
        result = await self._session.execute(
            select(ChatUIProject).where(
                col(ChatUIProject.project_id) == project_id,
            ),
        )
        return result.scalar_one_or_none()

    async def list_by_creator(
        self, creator: str, page: int = 1, page_size: int = 100
    ) -> list[ChatUIProject]:
        """Get all ChatUI projects for a specific creator."""
        offset = (page - 1) * page_size
        result = await self._session.execute(
            select(ChatUIProject)
            .where(col(ChatUIProject.creator) == creator)
            .order_by(desc(ChatUIProject.updated_at))
            .limit(page_size)
            .offset(offset),
        )
        return list(result.scalars().all())

    async def update(
        self,
        project_id: str,
        title: str | None = None,
        emoji: str | None = None,
        description: str | None = None,
        workspace_type: str | None = None,
        workspace_path: str | None = None,
    ) -> None:
        """Update a ChatUI project."""
        values: dict[str, object] = {"updated_at": datetime.now(UTC)}
        if title is not None:
            values["title"] = title
        if emoji is not None:
            values["emoji"] = emoji
        if description is not None:
            values["description"] = description
        if workspace_type is not None:
            values["workspace_type"] = workspace_type
            values["workspace_path"] = workspace_path

        await self._session.execute(
            update(ChatUIProject)
            .where(col(ChatUIProject.project_id) == project_id)
            .values(**values),
        )

    async def delete(self, project_id: str) -> None:
        """Delete a ChatUI project by its ID."""
        # First remove all session relations
        await self._session.execute(
            delete(SessionProjectRelation).where(
                col(SessionProjectRelation.project_id) == project_id,
            ),
        )
        # Then delete the project
        await self._session.execute(
            delete(ChatUIProject).where(
                col(ChatUIProject.project_id) == project_id,
            ),
        )

    async def add_session(
        self, session_id: str, project_id: str
    ) -> SessionProjectRelation:
        """Add a session to a project."""
        # First remove existing relation if any
        await self._session.execute(
            delete(SessionProjectRelation).where(
                col(SessionProjectRelation.session_id) == session_id,
            ),
        )
        # Then create new relation
        relation = SessionProjectRelation(
            session_id=session_id,
            project_id=project_id,
        )
        self._session.add(relation)
        await self._session.flush()
        await self._session.refresh(relation)
        return relation

    async def remove_session(self, session_id: str) -> None:
        """Remove a session from its project."""
        await self._session.execute(
            delete(SessionProjectRelation).where(
                col(SessionProjectRelation.session_id) == session_id,
            ),
        )

    async def list_sessions(
        self, project_id: str, page: int = 1, page_size: int = 100
    ) -> list[PlatformSession]:
        """Get all sessions in a project."""
        offset = (page - 1) * page_size
        result = await self._session.execute(
            select(PlatformSession)
            .join(
                SessionProjectRelation,
                col(PlatformSession.session_id)
                == col(SessionProjectRelation.session_id),
            )
            .where(col(SessionProjectRelation.project_id) == project_id)
            .order_by(desc(PlatformSession.updated_at))
            .limit(page_size)
            .offset(offset),
        )
        return list(result.scalars().all())

    async def get_by_session(
        self, session_id: str, creator: str
    ) -> ChatUIProject | None:
        """Get the project that a session belongs to."""
        result = await self._session.execute(
            select(ChatUIProject)
            .join(
                SessionProjectRelation,
                col(ChatUIProject.project_id) == col(SessionProjectRelation.project_id),
            )
            .where(
                col(SessionProjectRelation.session_id) == session_id,
                col(ChatUIProject.creator) == creator,
            ),
        )
        return result.scalar_one_or_none()
