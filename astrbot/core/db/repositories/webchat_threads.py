from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col, delete, select

from astrbot.core.db.models import WebChatThread


@dataclass(slots=True)
class WebChatThreadRepository:
    """Manage side threads linked to parent WebChat messages."""

    _session: AsyncSession

    async def create(
        self,
        creator: str,
        parent_session_id: str,
        parent_message_id: int,
        base_event_id: str,
        selected_text: str,
    ) -> WebChatThread:
        """Create a WebChat side thread."""
        thread = WebChatThread(
            creator=creator,
            parent_session_id=parent_session_id,
            parent_message_id=parent_message_id,
            base_event_id=base_event_id,
            selected_text=selected_text,
        )
        self._session.add(thread)
        await self._session.flush()
        await self._session.refresh(thread)
        return thread

    async def get(self, thread_id: str) -> WebChatThread | None:
        """Get a WebChat side thread by thread_id."""
        result = await self._session.execute(
            select(WebChatThread).where(WebChatThread.thread_id == thread_id)
        )
        return result.scalar_one_or_none()

    async def list_by_parent(
        self, parent_session_id: str, creator: str | None = None
    ) -> list[WebChatThread]:
        """Get side threads for a parent WebChat session."""
        query = select(WebChatThread).where(
            WebChatThread.parent_session_id == parent_session_id
        )
        if creator is not None:
            query = query.where(WebChatThread.creator == creator)
        query = query.order_by(col(WebChatThread.created_at))
        result = await self._session.execute(query)
        return list(result.scalars().all())

    async def find_by_selection(
        self,
        parent_session_id: str,
        parent_message_id: int,
        selected_text: str,
        creator: str | None = None,
    ) -> WebChatThread | None:
        """Get an existing side thread for the same selected text."""
        query = select(WebChatThread).where(
            WebChatThread.parent_session_id == parent_session_id,
            WebChatThread.parent_message_id == parent_message_id,
            WebChatThread.selected_text == selected_text,
        )
        if creator is not None:
            query = query.where(WebChatThread.creator == creator)
        result = await self._session.execute(query)
        return result.scalar_one_or_none()

    async def delete(self, thread_id: str) -> None:
        """Delete a WebChat side thread."""
        await self._session.execute(
            delete(WebChatThread).where(col(WebChatThread.thread_id) == thread_id)
        )

    async def delete_for_session(self, parent_session_id: str) -> list[str]:
        """Delete side threads for a parent WebChat session."""
        threads = await self.list_by_parent(parent_session_id)
        thread_ids = [thread.thread_id for thread in threads]
        if not thread_ids:
            return []
        await self._session.execute(
            delete(WebChatThread).where(col(WebChatThread.thread_id).in_(thread_ids))
        )
        return thread_ids

    async def delete_for_messages(
        self, parent_session_id: str, parent_message_ids: list[int]
    ) -> list[str]:
        """Delete side threads linked to parent message IDs."""
        if not parent_message_ids:
            return []
        result = await self._session.execute(
            select(WebChatThread.thread_id).where(
                WebChatThread.parent_session_id == parent_session_id,
                col(WebChatThread.parent_message_id).in_(parent_message_ids),
            )
        )
        thread_ids = list(result.scalars().all())
        if not thread_ids:
            return []
        await self._session.execute(
            delete(WebChatThread).where(col(WebChatThread.thread_id).in_(thread_ids))
        )
        return thread_ids
