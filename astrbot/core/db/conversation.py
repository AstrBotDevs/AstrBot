"""Standalone conversation operations for writers, migrations and plugins."""

from collections.abc import AsyncGenerator, Sequence
from contextlib import aclosing
from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy.ext.asyncio import AsyncSession

from astrbot.core.agent.prompt import PromptSection
from astrbot.core.db.conversation_context import (
    CONTEXT_TYPES,
    EVENT_TYPES,
    REBASE_REASONS,
    ContextUnavailableError,
    ConversationAppendResult,
    ConversationConflictError,
    ConversationSnapshot,
    EventBatch,
    persistent_entries,
    persistent_messages,
    reconcile_history,
    same_conversation_owner,
)
from astrbot.core.db.models import (
    ConversationEvent,
    ConversationRead,
    ConversationRevision,
    ConversationV3,
    PlatformMessageHistory,
)
from astrbot.core.db.repositories.conversation_events import (
    EVENT_INSERT_BATCH_BYTES,
    EVENT_INSERT_BATCH_ROWS,
    ConversationEventRepository,
    conversation_revision_columns,
    main_conversation_filter,
)
from astrbot.core.sentinels import NOT_GIVEN, NotGiven

if TYPE_CHECKING:
    from astrbot.core.db.database import Database


__all__ = [
    "CONTEXT_TYPES",
    "ContextUnavailableError",
    "ConversationAppendResult",
    "ConversationConflictError",
    "ConversationSnapshot",
    "ConversationStore",
    "EVENT_INSERT_BATCH_BYTES",
    "EVENT_INSERT_BATCH_ROWS",
    "EVENT_TYPES",
    "EventBatch",
    "REBASE_REASONS",
    "conversation_revision_columns",
    "main_conversation_filter",
    "persistent_entries",
    "persistent_messages",
    "reconcile_history",
    "same_conversation_owner",
]


class ConversationStore:
    """Provide the existing conversation API for writers, plugins and migrations."""

    def __init__(self, db: "Database") -> None:
        self.db = db

    async def create(
        self,
        *,
        umo: str | None = None,
        platform_id: str | None = None,
        plugin_id: str | None = None,
        content: list[dict] | None = None,
        title: str | None = None,
        persona_id: str | None = None,
        cid: str | None = None,
        created_at: datetime | None = None,
        updated_at: datetime | None = None,
        source_event_id: str | None = None,
    ) -> ConversationV3:
        """Create a conversation with an independent optional context snapshot."""
        async with self.db.write() as uow:
            return await uow.conversation_events.create(
                umo=umo,
                platform_id=platform_id,
                plugin_id=plugin_id,
                content=content,
                title=title,
                persona_id=persona_id,
                cid=cid,
                created_at=created_at,
                updated_at=updated_at,
                source_event_id=source_event_id,
            )

    async def project(
        self,
        session: AsyncSession,
        conv: ConversationV3,
        leaf: str | None | NotGiven = NOT_GIVEN,
        *,
        revision: ConversationRevision | None = None,
    ) -> ConversationSnapshot:
        """Restore an exact position from its baseline and indexed linear tail."""
        return await ConversationEventRepository(session).project(
            conv, leaf, revision=revision
        )

    async def get_context_availability(
        self, cid: str, event_ids: list[str | None]
    ) -> dict[str | None, str]:
        """Inspect recovery metadata in bounded batches without loading bodies."""
        async with self.db.read(consistent_read=True) as uow:
            return await uow.conversation_events.get_context_availability(
                cid, event_ids
            )

    async def restore_context(
        self, conversation: ConversationV3, leaf: str
    ) -> ConversationSnapshot:
        """Restore a confirmed historical position using an owned read session."""
        async with self.db.read(consistent_read=True) as uow:
            return await uow.conversation_events.restore_context(conversation, leaf)

    async def get_metadata(
        self, cid: str, *, main_only: bool = False, plugin_id: str | None = None
    ) -> ConversationV3 | None:
        """Read identity and ownership without loading message bodies.

        Args:
            cid: Public conversation identity.
            main_only: Exclude private worker conversations even before startup
                has restored the in-memory delegation registry.
            plugin_id: Required owner for plugin history. Omit for chat history.

        Returns:
            Detached metadata, or None when the conversation is absent or excluded.
        """
        async with self.db.read() as uow:
            return await uow.conversation_events.get_metadata(
                cid, main_only=main_only, plugin_id=plugin_id
            )

    async def read_for_execution(
        self, cid: str
    ) -> tuple[ConversationRead, ConversationSnapshot] | None:
        """Load a request and its writer projection from the same database view."""
        async with self.db.read(consistent_read=True) as uow:
            return await uow.conversation_events.read_for_execution(cid)

    async def read(
        self, cid: str, *, include_history: bool = True, plugin_id: str | None = None
    ) -> ConversationSnapshot | None:
        """Read a conversation and its derived revision from one database view."""
        async with self.db.read(consistent_read=True) as uow:
            return await uow.conversation_events.read(
                cid, include_history=include_history, plugin_id=plugin_id
            )

    async def read_result(
        self, session: AsyncSession, conv: ConversationV3, include_history: bool = True
    ) -> ConversationRead:
        """Read context and its revision into an explicit detached result."""
        return await ConversationEventRepository(session).read_result(
            conv, include_history
        )

    async def read_results(
        self,
        session: AsyncSession,
        conversations: Sequence[ConversationV3],
        include_history: bool = True,
    ) -> list[ConversationRead]:
        """Read results in input order and fetch token usage for the batch."""
        return await ConversationEventRepository(session).read_results(
            conversations, include_history
        )

    async def append(
        self,
        cid: str,
        drafts: list[dict],
        *,
        plugin_id: str | None = None,
        expected_head: int | NotGiven = NOT_GIVEN,
        expected_leaf: str | None | NotGiven = NOT_GIVEN,
        history: list[dict] | None = None,
        system_sections: tuple[PromptSection, ...] | None = None,
        reason: str = "legacy_replace",
        origin: str = "unknown",
        link_display: bool = True,
    ) -> ConversationAppendResult:
        """Atomically validate and append a batch, optionally committing legacy history."""
        batch = EventBatch(drafts)
        async with self.db.write() as uow:
            return await uow.conversation_events.append(
                cid,
                batch,
                plugin_id=plugin_id,
                expected_head=expected_head,
                expected_leaf=expected_leaf,
                history=history,
                system_sections=system_sections,
                reason=reason,
                origin=origin,
                link_display=link_display,
            )

    async def events(
        self,
        cid: str,
        *,
        plugin_id: str | None = None,
        after_seq: int = 0,
        before_seq: int | None = None,
        event_type: str | None = None,
        limit: int = 100,
        max_bytes: int = 4 * 1024 * 1024,
        descending: bool = False,
    ) -> list[ConversationEvent]:
        """Read an indexed event page without loading the conversation projection."""
        async with self.db.read() as uow:
            return await uow.conversation_events.events(
                cid,
                plugin_id=plugin_id,
                after_seq=after_seq,
                before_seq=before_seq,
                event_type=event_type,
                limit=limit,
                max_bytes=max_bytes,
                descending=descending,
            )

    async def iter_events(
        self,
        cid: str,
        *,
        plugin_id: str | None = None,
        main_umo: str | None = None,
        after_seq: int = 0,
        before_seq: int | None = None,
        event_type: str | None = None,
        descending: bool = False,
        limit: int | None = None,
    ) -> AsyncGenerator[ConversationEvent, None]:
        """Stream an indexed range so callers can count only visible events.

        Args:
            cid: Public conversation ID.
            plugin_id: Owner of an independent plugin agent, if applicable.
            main_umo: Restrict the read to this session's main conversations.
            after_seq: Exclusive lower bound.
            before_seq: Exclusive upper bound.
            event_type: Exact stored event type, or all types.
            descending: Read backwards from the upper bound.
            limit: Optional maximum number of raw rows.

        Yields:
            Raw rows for internal use. Close the iterator on early exit.
        """
        async with self.db.read() as uow:
            rows = uow.conversation_events.iter_events(
                cid,
                plugin_id=plugin_id,
                main_umo=main_umo,
                after_seq=after_seq,
                before_seq=before_seq,
                event_type=event_type,
                descending=descending,
                limit=limit,
            )
            async with aclosing(rows):
                async for event in rows:
                    yield event

    async def read_request_context(self, cid: str, request_id: str) -> dict | None:
        """Restore the provider-facing context captured for a request attempt."""
        async with self.db.read(consistent_read=True) as uow:
            return await uow.conversation_events.read_request_context(cid, request_id)

    async def select_branch(
        self,
        cid: str,
        leaf: str | None,
        *,
        expected_head: int,
        expected_leaf: str | None,
    ) -> None:
        """Continue at a historical position using independent user snapshots."""
        async with self.db.write() as uow:
            return await uow.conversation_events.select_branch(
                cid, leaf, expected_head=expected_head, expected_leaf=expected_leaf
            )

    async def rewind_webchat(
        self,
        cid: str,
        message_id: int,
        *,
        expected_head: int,
        expected_leaf: str | None,
        content: dict | None = None,
    ) -> PlatformMessageHistory:
        """Fork an edited/retried turn and atomically update its display projection."""
        async with self.db.write() as uow:
            return await uow.conversation_events.rewind_webchat(
                cid,
                message_id,
                expected_head=expected_head,
                expected_leaf=expected_leaf,
                content=content,
            )

    async def has_records(self, *, umo: str, cid: str | None = None) -> bool:
        """Check whether a deletion target still exists without loading history."""
        async with self.db.read() as uow:
            return await uow.conversation_events.has_records(umo=umo, cid=cid)

    async def delete(self, *, cid: str | None = None, umo: str | None = None) -> None:
        """Delete conversations; independent forks retain their own contexts."""
        async with self.db.write() as uow:
            return await uow.conversation_events.delete(cid=cid, umo=umo)
