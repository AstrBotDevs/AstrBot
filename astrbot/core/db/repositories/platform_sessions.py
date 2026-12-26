from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TypedDict

from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col, delete, desc, func, select, update

from astrbot.core.db.models import (
    ChatUIProject,
    PlatformSession,
    SessionProjectRelation,
)


class SessionWithProject(TypedDict):
    """Platform session with optional display details from its linked project."""

    session: PlatformSession
    project_id: str | None
    project_title: str | None
    project_emoji: str | None


@dataclass(slots=True)
class PlatformSessionRepository:
    """Manage platform sessions and their visible projects."""

    _session: AsyncSession

    @staticmethod
    def _creator_query(
        creator: str,
        platform_id: str | None = None,
        exclude_project_sessions: bool = False,
    ):
        query = (
            select(
                PlatformSession,
                col(ChatUIProject.project_id),
                col(ChatUIProject.title).label("project_title"),
                col(ChatUIProject.emoji).label("project_emoji"),
            )
            .outerjoin(
                SessionProjectRelation,
                col(PlatformSession.session_id)
                == col(SessionProjectRelation.session_id),
            )
            .outerjoin(
                ChatUIProject,
                col(SessionProjectRelation.project_id) == col(ChatUIProject.project_id),
            )
            .where(col(PlatformSession.creator) == creator)
        )

        if platform_id:
            query = query.where(PlatformSession.platform_id == platform_id)
        if exclude_project_sessions:
            query = query.where(col(ChatUIProject.project_id).is_(None))

        return query

    async def create(
        self,
        creator: str,
        platform_id: str = "webchat",
        session_id: str | None = None,
        display_name: str | None = None,
        is_group: int = 0,
    ) -> PlatformSession:
        """Create a new Platform session."""
        new_session = PlatformSession(
            creator=creator,
            platform_id=platform_id,
            display_name=display_name,
            is_group=is_group,
        )
        if session_id:
            new_session.session_id = session_id
        self._session.add(new_session)
        await self._session.flush()
        await self._session.refresh(new_session)
        return new_session

    async def get(self, session_id: str) -> PlatformSession | None:
        """Get a Platform session by its ID."""
        query = select(PlatformSession).where(
            PlatformSession.session_id == session_id,
        )
        result = await self._session.execute(query)
        return result.scalar_one_or_none()

    async def get_or_create(self, session_id: str, creator: str) -> PlatformSession:
        """Load or create a WebChat session within the caller's write transaction.

        Args:
            session_id: Client-supplied session identifier.
            creator: Creator to assign only if no record exists.

        Returns:
            The session with its original ownership. Callers must check the
            creator before writing history.
        """
        session = await self.get(session_id)
        if session is None:
            session = await self.create(creator=creator, session_id=session_id)
        return session

    async def get_many(self, session_ids: list[str]) -> list[PlatformSession]:
        """Get platform sessions by IDs."""
        if not session_ids:
            return []

        query = select(PlatformSession).where(
            col(PlatformSession.session_id).in_(session_ids)
        )
        result = await self._session.execute(query)
        return list(result.scalars().all())

    async def list_by_creator(
        self,
        creator: str,
        platform_id: str | None = None,
        page: int = 1,
        page_size: int = 20,
        exclude_project_sessions: bool = False,
    ) -> list[SessionWithProject]:
        """Read one page of sessions and project details without counting all rows.

        Args:
            creator: Owner of the sessions.
            platform_id: Optional platform filter.
            page: One-based page number.
            page_size: Maximum number of sessions to fetch.
            exclude_project_sessions: Omit sessions linked to a project.

        Returns:
            Matching sessions ordered by the most recent update first.
        """
        query = (
            self._creator_query(creator, platform_id, exclude_project_sessions)
            .order_by(
                desc(PlatformSession.updated_at), desc(PlatformSession.session_id)
            )
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
        rows = await self._session.execute(query)
        return [
            SessionWithProject(
                session=session,
                project_id=project_id,
                project_title=title,
                project_emoji=emoji,
            )
            for session, project_id, title, emoji in rows
        ]

    async def list_page(
        self,
        creator: str,
        platform_id: str | None = None,
        page: int = 1,
        page_size: int = 20,
        exclude_project_sessions: bool = False,
    ) -> tuple[list[SessionWithProject], int]:
        """Return a page and the total number of sessions matching the same filters."""
        query = self._creator_query(creator, platform_id, exclude_project_sessions)
        total = await self._session.scalar(
            select(func.count()).select_from(query.subquery())
        )
        sessions = await self.list_by_creator(
            creator, platform_id, page, page_size, exclude_project_sessions
        )
        return sessions, total or 0

    async def update(self, session_id: str, display_name: str | None = None) -> None:
        """Update a Platform session's updated_at timestamp and optionally display_name."""
        values: dict[str, object] = {"updated_at": datetime.now(UTC)}
        if display_name is not None:
            values["display_name"] = display_name

        await self._session.execute(
            update(PlatformSession)
            .where(col(PlatformSession.session_id) == session_id)
            .values(**values),
        )

    async def delete(self, session_id: str) -> None:
        """Delete a Platform session by its ID."""
        await self._session.execute(
            delete(PlatformSession).where(
                col(PlatformSession.session_id) == session_id,
            ),
        )
