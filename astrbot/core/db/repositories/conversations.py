import json
from dataclasses import dataclass
from datetime import datetime
from typing import NotRequired, TypedDict, Unpack

from sqlalchemy import SQLColumnExpression, bindparam, case, literal, not_
from sqlalchemy import select as sa_select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased
from sqlmodel import col, delete, desc, func, or_, select, text

from astrbot.core.db.conversation_context import EventBatch
from astrbot.core.db.models import (
    ConversationEvent,
    ConversationRead,
    ConversationRevision,
    ConversationV3,
    Persona,
    PlatformSession,
    Preference,
)
from astrbot.core.sentinels import NOT_GIVEN

from .conversation_events import (
    ConversationEventRepository,
    main_conversation_filter,
)


class ConversationFilters(TypedDict, total=False):
    """Optional filters for the conversation list and its total count."""

    keyword_query: str
    umo_query: str
    message_types: list[str]
    platforms: list[str]
    exclude_ids: list[str]
    exclude_platforms: list[str]
    group_by_session: bool
    group_webchat: bool
    sort_by: str
    sort_order: str


class SessionConversation(TypedDict):
    """Current conversation and optional persona for a session binding."""

    session_id: str
    conversation_id: str | None
    persona_id: str | None
    title: str | None
    persona_name: str | None


class _ConversationUpdatePayload(TypedDict):
    changes: dict[str, str]
    token_usage: NotRequired[int]


def _escape_like(value: str) -> str:
    """Escape a literal inside a LIKE pattern with a backslash escape character."""
    return value.replace("\\", "\\\\").replace("%", r"\%").replace("_", r"\_")


def _webchat_session_title_match(model: type[ConversationV3], keyword: str):
    """Build a correlated EXISTS condition matching WebChat session titles.

    WebChat generates its title on the platform session instead of the
    conversation row, so the conversation is matched through the unified
    message origin suffix ``!<session_id>``.

    Args:
        model: Conversation table or its alias in the outer query.
        keyword: Search text matched against the session display name.

    Returns:
        A SQLAlchemy EXISTS expression usable inside a conversation query.
    """
    suffix = literal("!").concat(col(PlatformSession.session_id))
    return (
        select(1)
        .where(col(PlatformSession.display_name).icontains(keyword, autoescape=True))
        .where(func.substr(col(model.umo), -func.length(suffix)) == suffix)
        .exists()
    )


def _conversation_content_match(keyword: str):
    """Search only effective branch payloads, including inherited rebase content.

    Args:
        keyword: User-supplied literal search substring.

    Returns:
        A correlated, parameterized SQLite expression.
    """
    json_keyword = json.dumps(keyword, ensure_ascii=True)[1:-1]
    return text(r"""EXISTS (
        WITH branch AS (
            SELECT e.type, e.payload FROM conversation_events e
            JOIN conversation_events tip ON tip.conversation_ref = conversations_v3.id
              AND tip.seq = (SELECT seq FROM conversation_events
                  WHERE conversation_ref = conversations_v3.id
                    AND type IN ('message.appended', 'context.rebased')
                  ORDER BY seq DESC LIMIT 1)
            WHERE e.conversation_ref = conversations_v3.id
              AND e.seq <= tip.seq
              AND e.seq >= coalesce((SELECT seq FROM conversation_events
                  WHERE conversation_ref = conversations_v3.id AND type = 'context.rebased'
                    AND seq <= tip.seq ORDER BY seq DESC LIMIT 1), 0)
        ), raw_messages AS (
            SELECT CASE branch.type WHEN 'message.appended' THEN item.value
                   ELSE json_extract(item.value, '$.message') END AS body
            FROM branch, json_each(CASE branch.type WHEN 'message.appended'
                THEN json_array(json_extract(payload, '$.message'))
                ELSE json_extract(payload, '$.messages') END) AS item
            WHERE branch.type='context.rebased' OR
                (branch.type='message.appended' AND
                 coalesce(json_extract(payload, '$.include_in_context'), 1))
        ), searchable AS (
            SELECT json_remove(body, '$._no_save', '$.content') AS metadata,
                CASE json_type(body, '$.content') WHEN 'array' THEN (
                    SELECT json_group_array(CASE part.type WHEN 'object'
                        THEN json(json_remove(part.value, '$._no_save'))
                        ELSE part.value END)
                    FROM json_each(body, '$.content') AS part
                    WHERE CASE part.type WHEN 'object'
                        THEN NOT coalesce(json_extract(part.value, '$._no_save'), 0)
                        ELSE 1 END
                ) ELSE json_extract(body, '$.content') END AS content
            FROM raw_messages WHERE NOT coalesce(json_extract(body, '$._no_save'), 0)
        )
        SELECT 1 FROM searchable
        WHERE metadata LIKE :pattern ESCAPE '\' OR content LIKE :pattern ESCAPE '\'
            OR metadata LIKE :escaped ESCAPE '\' OR content LIKE :escaped ESCAPE '\'
    )""").bindparams(
        bindparam("pattern", f"%{_escape_like(keyword)}%", unique=True),
        bindparam("escaped", f"%{_escape_like(json_keyword)}%", unique=True),
    )


def _search_conditions(
    model: type[ConversationV3],
    platform_ids: list[str] | None,
    search_query: str,
    filters: ConversationFilters,
):
    """Keep the count, session grouping and indexed page on identical filters."""
    conditions: list[SQLColumnExpression[bool]] = [main_conversation_filter(model)]

    if platform_ids:
        conditions.append(col(model.platform_id).in_(platform_ids))
    # WebChat titles live on the platform session, not on the
    # conversation row, so the search also matches session titles.
    if search_query:
        conditions.append(
            or_(
                col(model.title).icontains(search_query, autoescape=True),
                col(model.umo).icontains(search_query, autoescape=True),
                col(model.conversation_id).icontains(search_query, autoescape=True),
                _conversation_content_match(search_query),
                _webchat_session_title_match(model, search_query),
            )
        )
    keyword_query = str(filters.get("keyword_query") or "").strip()
    if keyword_query:
        conditions.append(
            or_(
                col(model.title).icontains(keyword_query, autoescape=True),
                _conversation_content_match(keyword_query),
                _webchat_session_title_match(model, keyword_query),
            )
        )
    message_types = filters.get("message_types") or []
    if message_types:
        conditions.append(
            or_(*(col(model.umo).like(f"%:{msg_type}:%") for msg_type in message_types))
        )
    platforms = filters.get("platforms") or []
    if platforms:
        conditions.append(col(model.platform_id).in_(platforms))
    exclude_ids = filters.get("exclude_ids") or []
    for exclude_id in exclude_ids:
        # Match the whole UMO or its platform segment only, so an id
        # like "astrbot" does not swallow platforms such as
        # "astrbotweb". Escape LIKE wildcards inside the id itself.
        escaped = _escape_like(exclude_id)
        conditions.append(
            not_(
                or_(
                    col(model.umo) == exclude_id,
                    col(model.umo).like(f"{escaped}:%", escape="\\"),
                )
            )
        )
    exclude_platforms = filters.get("exclude_platforms") or []
    if exclude_platforms:
        conditions.append(not_(col(model.platform_id).in_(exclude_platforms)))
    umo_query = str(filters.get("umo_query") or "").strip()
    if umo_query:
        conditions.append(col(model.umo).icontains(umo_query, autoescape=True))
    return conditions


@dataclass(slots=True)
class ConversationRepository:
    """Query and modify main conversations using the event journal."""

    _session: AsyncSession
    _events: ConversationEventRepository

    async def list_for_user(
        self,
        user_id: str | None = None,
        platform_id: str | None = None,
        *,
        include_history: bool = True,
    ) -> list[ConversationRead]:
        """List main conversations, optionally skipping message projection.

        Args:
            user_id: Optional owner filter.
            platform_id: Optional platform filter.
            include_history: Project the current context of every result.

        Returns:
            Conversation records with content unset when projection is skipped.
        """
        query = select(ConversationV3).where(main_conversation_filter())

        if user_id:
            query = query.where(ConversationV3.umo == user_id)
        if platform_id:
            query = query.where(ConversationV3.platform_id == platform_id)
        query = query.order_by(desc(ConversationV3.created_at))
        result = await self._session.execute(query)

        return await self._events.read_results(
            result.scalars().all(), include_history=include_history
        )

    async def main_owner(self, cid: str) -> str | None:
        """Look up a main conversation without projecting its history.

        Args:
            cid: Public conversation ID.

        Returns:
            The owning UMO, or None for missing or private conversations.
        """
        return await self._session.scalar(
            select(col(ConversationV3.umo)).where(
                ConversationV3.conversation_id == cid, main_conversation_filter()
            )
        )

    async def get(
        self, cid: str, *, include_history: bool = True
    ) -> ConversationRead | None:
        """Get a specific conversation by its ID."""
        query = select(ConversationV3).where(
            ConversationV3.conversation_id == cid, main_conversation_filter()
        )
        result = await self._session.execute(query)
        conv = result.scalar_one_or_none()
        return await self._events.read_result(conv, include_history) if conv else None

    async def list_all(
        self, page: int = 1, page_size: int = 20
    ) -> list[ConversationRead]:
        """Get all conversations with pagination."""
        offset = (page - 1) * page_size
        result = await self._session.execute(
            select(ConversationV3)
            .where(main_conversation_filter())
            .order_by(desc(ConversationV3.created_at))
            .offset(offset)
            .limit(page_size),
        )
        return await self._events.read_results(result.scalars().all())

    async def search(
        self,
        page: int = 1,
        page_size: int = 20,
        platform_ids: list[str] | None = None,
        search_query: str = "",
        include_history: bool = True,
        **filters: Unpack[ConversationFilters],
    ) -> tuple[list[ConversationRead], int]:
        """Filter conversations by platform IDs and search text.

        Args:
            page: Page number.
            page_size: Number of items per page.
            platform_ids: Platform IDs to include, if any.
            search_query: Search text, if any.
            include_history: Whether to load the full history for returned rows.
            **filters: Session grouping, sort order and optional origin filters.
        """
        conditions = _search_conditions(
            ConversationV3, platform_ids, search_query, filters
        )
        group_by_session = filters.get("group_by_session", False)
        session_key = col(ConversationV3.umo)
        if group_by_session and filters.get("group_webchat"):
            session_key = case(
                (col(ConversationV3.platform_id) == "webchat", "webchat"),
                else_=literal("umo:").concat(session_key),
            )

        count_target = (
            func.distinct(session_key) if group_by_session else col(ConversationV3.id)
        )
        total = (
            await self._session.scalar(
                select(func.count(count_target)).where(*conditions)
            )
            or 0
        )

        offset = (page - 1) * page_size
        sort_by = filters.get("sort_by", "created_at")
        ascending = filters.get("sort_order") == "asc"
        model = ConversationV3
        if (
            not group_by_session
            and sort_by == "created_at"
            and (len(filters.get("platforms") or []) > 1 or len(platform_ids or []) > 1)
        ):
            # SQLite can scan this index in page order across multiple platforms.
            # Keep the hint local to the page source so the count can choose its
            # own index and all filters remain bound SQLAlchemy expressions.
            indexed = (
                text(
                    "SELECT * FROM conversations_v3 INDEXED BY ix_conversations_v3_created_id"
                )
                .columns(*ConversationV3.__table__.columns)
                .subquery("conversations_v3")
            )
            model = aliased(ConversationV3, indexed)
            conditions = _search_conditions(model, platform_ids, search_query, filters)

        base_query = select(model).where(*conditions)
        conversation_pk = col(model.id)
        sort_column = col(
            model.updated_at if sort_by == "updated_at" else model.created_at
        )
        order = sort_column.asc() if ascending else sort_column.desc()
        tie_breaker = conversation_pk.asc() if ascending else conversation_pk.desc()
        if group_by_session:
            session_sort = func.max(sort_column)
            session_tie_breaker = func.max(conversation_pk)
            session_keys = list(
                await self._session.scalars(
                    select(session_key)
                    .where(*conditions)
                    .group_by(session_key)
                    .order_by(
                        session_sort.asc() if ascending else session_sort.desc(),
                        session_tie_breaker.asc()
                        if ascending
                        else session_tie_breaker.desc(),
                    )
                    .offset(offset)
                    .limit(page_size)
                )
            )
            if not session_keys:
                return [], total
            session_rank = case(
                {key: index for index, key in enumerate(session_keys)},
                value=session_key,
                else_=len(session_keys),
            )
            result_query = base_query.where(session_key.in_(session_keys)).order_by(
                session_rank, order, tie_breaker
            )
        else:
            result_query = (
                base_query.order_by(order, tie_breaker).offset(offset).limit(page_size)
            )
        result = await self._session.execute(result_query)
        conversations = await self._events.read_results(
            result.scalars().all(), include_history
        )

        return conversations, total

    async def platform_ids(self) -> list[str]:
        """Return distinct platform IDs referenced by conversation history.

        Returns:
            Sorted platform IDs that have at least one conversation.
        """
        result = await self._session.execute(
            select(ConversationV3.platform_id)
            .where(main_conversation_filter())
            .distinct()
            .order_by(ConversationV3.platform_id)
        )
        return [platform_id for platform_id in result.scalars() if platform_id]

    async def create(
        self,
        user_id: str,
        platform_id: str,
        content: list[dict] | None = None,
        title: str | None = None,
        persona_id: str | None = None,
        cid: str | None = None,
        created_at: datetime | None = None,
        updated_at: datetime | None = None,
    ) -> ConversationRead:
        """Create a new conversation."""
        conv = await self._events.create(
            umo=user_id,
            platform_id=platform_id,
            content=content,
            title=title,
            persona_id=persona_id,
            cid=cid,
            created_at=created_at,
            updated_at=updated_at,
        )
        return await self._events.read_result(conv)

    async def update(
        self,
        cid: str,
        title: str | None = None,
        persona_id: str | None = None,
        content: list[dict] | None = None,
        token_usage: int | None = None,
        *,
        expected_revision: ConversationRevision | None = None,
        return_result: bool = True,
    ) -> ConversationRead | None:
        """Update a conversation and optionally read back its full history.

        Args:
            cid: Public conversation ID.
            title: New title, if provided.
            persona_id: New persona, if provided.
            content: Replacement history, if provided.
            token_usage: Updated token count, if provided.
            expected_revision: Optional required revision for this write.
            return_result: Whether to load the updated conversation after writing.

        Returns:
            The updated conversation, or None if missing or not requested.
        """
        if await self.main_owner(cid) is None:
            return None
        changes: dict[str, str] = {}
        if title is not None:
            changes["title"] = title
        if persona_id is not None:
            changes["persona_id"] = persona_id
        drafts = []
        if changes or token_usage is not None:
            payload: _ConversationUpdatePayload = {"changes": changes}
            if token_usage is not None:
                payload["token_usage"] = token_usage
            drafts.append({"type": "conversation.updated", "payload": payload})
        await self._events.append(
            cid,
            EventBatch(drafts),
            history=content,
            expected_head=expected_revision.head_seq
            if expected_revision
            else NOT_GIVEN,
            expected_leaf=expected_revision.leaf_event_id
            if expected_revision
            else NOT_GIVEN,
        )
        return await self.get(cid) if return_result else None

    async def delete(self, cid: str, *, owner: str | None = None) -> None:
        """Delete a main conversation, optionally checking its owner in this transaction.

        Args:
            cid: Public conversation identity.
            owner: Expected origin for a user-scoped deletion.

        Raises:
            ValueError: The conversation belongs to a different origin.
        """
        origin = await self.main_owner(cid)
        if origin is None:
            return
        if owner is not None and origin != owner:
            raise ValueError("Conversation not found or inaccessible")
        await self._events.delete(cid=cid, umo=owner)

    async def delete_for_user(self, user_id: str) -> None:
        """Delete all conversations for a specific user."""
        await self._events.delete(umo=user_id)

    async def delete_for_platform(self, platform_id: str) -> None:
        """Delete every event and conversation owned by one adapter."""
        owned = select(ConversationV3.id).where(
            ConversationV3.platform_id == platform_id
        )
        await self._session.execute(
            delete(ConversationEvent).where(
                col(ConversationEvent.conversation_ref).in_(owned)
            )
        )
        await self._session.execute(
            delete(ConversationV3).where(col(ConversationV3.platform_id) == platform_id)
        )

    async def list_sessions(
        self,
        page: int = 1,
        page_size: int = 20,
        search_query: str | None = None,
        platform: str | None = None,
    ) -> tuple[list[SessionConversation], int]:
        """Get paginated session conversations with joined conversation and persona details."""
        offset = (page - 1) * page_size
        conversation_id = col(Preference.value)["val"].as_string()

        base_query = (
            sa_select(
                col(Preference.scope_id).label("session_id"),
                conversation_id.label("conversation_id"),
                col(ConversationV3.persona_id).label("persona_id"),
                col(ConversationV3.title).label("title"),
                col(Persona.persona_id).label("persona_name"),
            )
            .select_from(Preference)
            .outerjoin(
                ConversationV3,
                conversation_id == col(ConversationV3.conversation_id),
            )
            .outerjoin(
                Persona,
                col(ConversationV3.persona_id) == Persona.persona_id,
            )
            .where(col(Preference.scope) == "umo", col(Preference.key) == "sel_conv_id")
        )

        if search_query:
            search_pattern = f"%{search_query}%"
            base_query = base_query.where(
                or_(
                    col(Preference.scope_id).ilike(search_pattern),
                    col(ConversationV3.title).ilike(search_pattern),
                    col(Persona.persona_id).ilike(search_pattern),
                ),
            )

        if platform:
            platform_pattern = f"{platform}:%"
            base_query = base_query.where(
                col(Preference.scope_id).like(platform_pattern),
            )

        total = (
            await self._session.scalar(
                sa_select(func.count()).select_from(base_query.subquery())
            )
            or 0
        )
        result = await self._session.execute(
            base_query.order_by(Preference.scope_id).offset(offset).limit(page_size)
        )
        sessions_data = [
            SessionConversation(
                session_id=row.session_id,
                conversation_id=row.conversation_id,
                persona_id=row.persona_id,
                title=row.title,
                persona_name=row.persona_name,
            )
            for row in result
        ]
        return sessions_data, total
