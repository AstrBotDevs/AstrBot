from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col, delete, desc, func, or_, select, update

from astrbot.core.db.models import ConversationEvent, PlatformMessageHistory


@dataclass(slots=True)
class MessageHistoryRepository:
    """Maintain display messages and their links to conversation events."""

    _session: AsyncSession

    async def add(
        self,
        platform_id: str,
        user_id: str,
        content: dict,
        sender_id: str | None = None,
        sender_name: str | None = None,
        turn_id: str | None = None,
        max_messages: int | None = None,
    ) -> PlatformMessageHistory:
        """Insert a new platform message history record."""
        new_history = PlatformMessageHistory(
            platform_id=platform_id,
            user_id=user_id,
            content=content,
            sender_id=sender_id,
            sender_name=sender_name,
            turn_id=turn_id,
        )
        if turn_id:
            role = "user" if content.get("type") == "user" else "assistant"
            turn_conversation = (
                select(ConversationEvent.conversation_ref)
                .where(
                    ConversationEvent.event_id == turn_id,
                    ConversationEvent.type == "turn.started",
                )
                .scalar_subquery()
            )
            event_payload = col(ConversationEvent.payload)
            event_type = col(ConversationEvent.type)
            event_seq = col(ConversationEvent.seq)
            baseline_messages = func.json_each(
                event_payload, "$.messages"
            ).table_valued("key", "value")
            baseline_role = (
                select(func.json_extract(baseline_messages.c.value, "$.message.role"))
                .where(
                    ~func.coalesce(
                        func.json_extract(
                            baseline_messages.c.value, "$.message._no_save"
                        ),
                        False,
                    )
                )
                .order_by(baseline_messages.c.key.desc())
                .limit(1)
                .correlate(ConversationEvent)
                .scalar_subquery()
            )
            query = (
                select(ConversationEvent.event_id, ConversationEvent.conversation_ref)
                .where(
                    ConversationEvent.conversation_ref == turn_conversation,
                    event_seq
                    > select(event_seq)
                    .where(ConversationEvent.event_id == turn_id)
                    .scalar_subquery(),
                    event_payload["turn_id"].as_string() == turn_id,
                    or_(
                        (event_type == "message.appended")
                        & (
                            func.coalesce(
                                event_payload["include_in_context"].as_boolean(),
                                True,
                            )
                        )
                        & (
                            ~func.coalesce(
                                event_payload["message"]["_no_save"].as_boolean(),
                                False,
                            )
                        )
                        & (event_payload["message"]["role"].as_string() == role),
                        (event_type == "context.rebased") & (baseline_role == role),
                    ),
                )
                .order_by(event_seq.asc() if role == "user" else event_seq.desc())
                .limit(1)
            )
            match = (await self._session.execute(query)).one_or_none()
            if match is not None:
                event_id, conversation_ref = match
                # Older databases may have an automatic snapshot for this position.
                # SQLite matches the partial index only with literal JSON paths
                # and predicates identical to those in the migration.
                snapshot_id = await self._session.scalar(
                    text("""SELECT event_id
                        FROM conversation_events INDEXED BY ix_context_snapshot_source
                        WHERE conversation_ref = :conversation_ref
                          AND type = 'context.rebased'
                          AND json_extract(payload, '$.reason') = 'snapshot'
                          AND json_extract(payload, '$.origin') = 'system'
                          AND json_extract(payload, '$.source_event_id') = :source
                        ORDER BY seq DESC LIMIT 1"""),
                    {"conversation_ref": conversation_ref, "source": event_id},
                )
                new_history.context_event_id = snapshot_id or event_id
        self._session.add(new_history)
        await self._session.flush()
        if max_messages is not None:
            keep_ids = (
                select(PlatformMessageHistory.id)
                .where(
                    col(PlatformMessageHistory.platform_id) == platform_id,
                    col(PlatformMessageHistory.user_id) == user_id,
                )
                .order_by(desc(PlatformMessageHistory.id))
                .limit(max(1, int(max_messages)))
            )
            await self._session.execute(
                delete(PlatformMessageHistory).where(
                    col(PlatformMessageHistory.platform_id) == platform_id,
                    col(PlatformMessageHistory.user_id) == user_id,
                    col(PlatformMessageHistory.id).not_in(keep_ids),
                )
            )
        return new_history

    async def update(
        self, message_id: int, content: dict | None = None, turn_id: str | None = None
    ) -> None:
        """Update a platform message history record."""
        values = {}
        if content is not None:
            values["content"] = content
        if turn_id is not None:
            values["turn_id"] = turn_id
            values["context_event_id"] = None
        if not values:
            return

        await self._session.execute(
            update(PlatformMessageHistory)
            .where(col(PlatformMessageHistory.id) == message_id)
            .values(**values)
        )

    async def find_user_turn(
        self, platform_id: str, user_id: str, turn_id: str
    ) -> PlatformMessageHistory | None:
        """Look up the active user message when resuming an existing turn."""
        query = (
            select(PlatformMessageHistory)
            .where(
                PlatformMessageHistory.turn_id == turn_id,
                PlatformMessageHistory.user_id == user_id,
                PlatformMessageHistory.platform_id == platform_id,
                col(PlatformMessageHistory.is_active).is_(True),
                col(PlatformMessageHistory.content)["type"].as_string() == "user",
            )
            .limit(1)
        )
        return await self._session.scalar(query)

    async def move_reply_after(
        self, platform_id: str, user_id: str, turn_id: str, follow_up_at: datetime
    ) -> None:
        """Keep a reply already in storage after a newly captured follow-up."""
        display_at = follow_up_at + timedelta(microseconds=1)
        await self._session.execute(
            update(PlatformMessageHistory)
            .where(
                col(PlatformMessageHistory.platform_id) == platform_id,
                col(PlatformMessageHistory.user_id) == user_id,
                col(PlatformMessageHistory.turn_id) == turn_id,
                col(PlatformMessageHistory.content)["type"].as_string() == "bot",
                col(PlatformMessageHistory.is_active).is_(True),
                col(PlatformMessageHistory.created_at) < display_at,
            )
            .values(created_at=display_at)
        )

    async def delete_for_platform(self, platform_id: str) -> None:
        """Remove the display history owned by a single adapter."""
        await self._session.execute(
            delete(PlatformMessageHistory).where(
                col(PlatformMessageHistory.platform_id) == platform_id
            )
        )

    async def delete(self, message_id: int) -> None:
        """Delete a platform message history record by ID."""
        await self._session.execute(
            delete(PlatformMessageHistory).where(
                col(PlatformMessageHistory.id) == message_id
            )
        )

    async def delete_recent(
        self, platform_id: str, user_id: str, offset_sec: int = 86400
    ) -> None:
        """Delete platform message history records newer than the specified offset."""
        # created_at stores UTC wall-clock values, so compare in UTC.
        now = datetime.now(UTC)
        cutoff_time = now - timedelta(seconds=offset_sec)
        await self._session.execute(
            delete(PlatformMessageHistory).where(
                col(PlatformMessageHistory.platform_id) == platform_id,
                col(PlatformMessageHistory.user_id) == user_id,
                col(PlatformMessageHistory.created_at) >= cutoff_time,
            ),
        )

    async def list_messages(
        self, platform_id: str, user_id: str, page: int = 1, page_size: int = 20
    ) -> list[PlatformMessageHistory]:
        """Get platform message history records."""
        offset = (page - 1) * page_size
        query = (
            select(PlatformMessageHistory)
            .where(
                PlatformMessageHistory.platform_id == platform_id,
                PlatformMessageHistory.user_id == user_id,
                col(PlatformMessageHistory.is_active).is_(True),
            )
            .order_by(
                desc(PlatformMessageHistory.created_at),
                desc(PlatformMessageHistory.id),
            )
        )
        result = await self._session.execute(query.offset(offset).limit(page_size))
        return list(result.scalars())

    async def count(self, platform_id: str, user_id: str) -> int:
        """Count platform message history records for a scope.

        Args:
            platform_id: Platform identifier used to partition history.
            user_id: Platform user or session identifier.

        Returns:
            Number of records matching the platform/user scope.
        """
        result = await self._session.execute(
            select(func.count(col(PlatformMessageHistory.id))).where(
                PlatformMessageHistory.platform_id == platform_id,
                PlatformMessageHistory.user_id == user_id,
            )
        )
        return int(result.scalar_one() or 0)

    async def get(self, message_id: int) -> PlatformMessageHistory | None:
        """Get a platform message history record by its ID."""
        query = select(PlatformMessageHistory).where(
            PlatformMessageHistory.id == message_id
        )
        result = await self._session.execute(query)
        return result.scalar_one_or_none()
