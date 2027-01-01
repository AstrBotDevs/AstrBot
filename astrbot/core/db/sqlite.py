import asyncio
import json
import sqlite3
import threading
import typing as T
from collections.abc import Awaitable, Callable
from contextlib import AsyncExitStack, asynccontextmanager, closing
from datetime import UTC, datetime, timedelta
from functools import cached_property
from pathlib import Path

from deprecated import deprecated
from sqlalchemy import CursorResult, Row, bindparam, case, event, literal, not_
from sqlalchemy.dialects.sqlite import dialect as sqlite_dialect
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.exc import OperationalError
from sqlalchemy.exc import TimeoutError as SQLAlchemyTimeoutError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession
from sqlmodel import col, delete, desc, func, or_, select, text, update

from astrbot.core.db import BaseDatabase
from astrbot.core.db.conversation import (
    conversation_revision_columns,
    main_conversation_filter,
)
from astrbot.core.db.migration.migra_conversation_events import migrate_conversations
from astrbot.core.db.po import (
    ApiKey,
    Attachment,
    ChatUIProject,
    CommandConfig,
    CommandConflict,
    ConversationEvent,
    ConversationRead,
    ConversationRevision,
    ConversationV3,
    CronJob,
    Persona,
    PersonaFolder,
    PlatformMessageHistory,
    PlatformSession,
    PlatformStat,
    Preference,
    ProviderStat,
    SessionProjectRelation,
    SQLModel,
    UmoAlias,
    UmoSender,
    WebChatThread,
)
from astrbot.core.db.po import (
    Platform as DeprecatedPlatformStat,
)
from astrbot.core.db.po import (
    Stats as DeprecatedStats,
)
from astrbot.core.sentinels import NOT_GIVEN
from astrbot.core.utils.astrbot_path import get_astrbot_db_path

TxResult = T.TypeVar("TxResult")
CRON_FIELD_NOT_SET = object()
_PREFERENCE_PAGE_ROWS = 1024
_PREFERENCE_PAGE_BYTES = 1024 * 1024
SQLITE_WRITE_TIMEOUT = 30.0
SQLITE_BUSY_TIMEOUT_MS = 30_000
WRITE_TIMEOUT_MESSAGE = "Timed out acquiring the SQLite write transaction"


class _ConversationUpdatePayload(T.TypedDict):
    changes: dict[str, str]
    token_usage: T.NotRequired[int]


def _escape_like(value: str) -> str:
    """Escape a literal inside a LIKE pattern with a backslash escape character."""
    return value.replace("\\", "\\\\").replace("%", r"\%").replace("_", r"\_")


def _webchat_session_title_match(keyword: str):
    """Build a correlated EXISTS condition matching WebChat session titles.

    WebChat generates its title on the platform session instead of the
    conversation row, so the conversation is matched through the unified
    message origin suffix ``!<session_id>``.

    Args:
        keyword: Search text matched against the session display name.

    Returns:
        A SQLAlchemy EXISTS expression usable inside a conversation query.
    """
    suffix = literal("!").concat(col(PlatformSession.session_id))
    return (
        select(1)
        .where(col(PlatformSession.display_name).icontains(keyword, autoescape=True))
        .where(func.substr(col(ConversationV3.umo), -func.length(suffix)) == suffix)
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


class SQLiteDatabase(BaseDatabase):
    def __init__(self, db_path: str | None = None) -> None:
        self._db_path = db_path
        self.inited = False
        self._write_lock = asyncio.Lock()
        super().__init__()

    @cached_property
    def db_path(self) -> str:
        """Resolve the default path once for both synchronous and async access."""
        return self._db_path if self._db_path is not None else get_astrbot_db_path()

    @property
    def DATABASE_URL(self) -> str:
        return f"sqlite+aiosqlite:///{self.db_path}"

    def _create_engine(self) -> AsyncEngine:
        if self._db_path is None:
            Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        engine = super()._create_engine()

        @event.listens_for(engine.sync_engine, "connect")
        def configure_sqlite_connection(connection, _record):
            """Apply per-connection SQLite integrity, durability, and memory PRAGMAs."""
            cursor = connection.cursor()
            try:
                cursor.execute("PRAGMA foreign_keys=ON")
                cursor.execute(f"PRAGMA busy_timeout={SQLITE_BUSY_TIMEOUT_MS}")
                cursor.execute("PRAGMA synchronous=NORMAL")
                cursor.execute("PRAGMA temp_store=MEMORY")
                # Negative cache_size sets KiB (~8 MiB); positive values count 4 KiB pages.
                cursor.execute("PRAGMA cache_size=-8000")
                # Leave file caching to the OS page cache so memory stays reclaimable.
                cursor.execute("PRAGMA mmap_size=0")
            finally:
                cursor.close()

        return engine

    async def initialize(self) -> None:
        """Serialize schema migration before allowing application traffic."""
        async with self._write_lock:
            await self._initialize_schema()

    @asynccontextmanager
    async def write_transaction(self) -> T.AsyncGenerator[AsyncSession, None]:
        """Serialize writers before checking out a pooled connection.

        Yields:
            A session with the SQLite writer reservation held until commit or rollback.

        Raises:
            SQLAlchemyTimeoutError: The shared acquisition deadline expired.
        """
        if not self.inited:
            async with self._write_lock:
                if not self.inited:
                    await self._initialize_schema()

        last_error: list[OperationalError] = []
        async with AsyncExitStack() as stack:
            try:
                async with asyncio.timeout(SQLITE_WRITE_TIMEOUT):
                    await stack.enter_async_context(self._write_lock)
                    session = await stack.enter_async_context(
                        super().write_transaction()
                    )
                    await self._begin_immediate(session, last_error)
            except TimeoutError as exc:
                cause = last_error[0] if last_error else exc
                raise SQLAlchemyTimeoutError(WRITE_TIMEOUT_MESSAGE) from cause

            yield session

    async def _begin_immediate(
        self, session: AsyncSession, last_error: list[OperationalError]
    ) -> None:
        """Retry only the SQLite writer reservation, never application work."""
        connection = await session.connection()
        delay = 0.01
        busy_timeout_modified = False
        unwinding = False
        try:
            # The acquisition deadline includes time already spent in the local queue.
            await connection.exec_driver_sql("PRAGMA busy_timeout=0")
            busy_timeout_modified = True
            while True:
                try:
                    await connection.exec_driver_sql("BEGIN IMMEDIATE")
                    break
                except OperationalError as exc:
                    code = getattr(exc.orig, "sqlite_errorcode", None)
                    if (
                        exc.connection_invalidated
                        or not isinstance(code, int)
                        or not (
                            (code & 0xFF) == sqlite3.SQLITE_BUSY
                            or code == sqlite3.SQLITE_LOCKED_SHAREDCACHE
                        )
                    ):
                        raise
                    last_error[:] = [exc]
                await asyncio.sleep(delay)
                delay = min(delay * 2, 0.25)
        except BaseException:
            unwinding = True
            raise
        finally:
            if busy_timeout_modified and not connection.invalidated:
                try:
                    await connection.exec_driver_sql(
                        f"PRAGMA busy_timeout={SQLITE_BUSY_TIMEOUT_MS}"
                    )
                except BaseException:
                    await connection.invalidate()
                    if not unwinding:
                        raise

    async def _initialize_schema(self) -> None:
        """Initialize the database by creating tables if they do not exist."""
        async with self.engine.begin() as conn:
            await conn.run_sync(
                lambda sync_conn: SQLModel.metadata.create_all(
                    sync_conn,
                    tables=[
                        table
                        for name, table in SQLModel.metadata.tables.items()
                        if name != "conversations"
                    ],
                )
            )
            await conn.execute(text("PRAGMA journal_mode=WAL"))
            await conn.execute(text("PRAGMA optimize"))
            await self._ensure_persona_columns(conn)
            await self._ensure_platform_message_history_event_columns(conn)
            await self._ensure_chatui_project_workspace_columns(conn)
            await conn.execute(
                text(
                    "CREATE INDEX IF NOT EXISTS ix_session_project_relations_project_id "
                    "ON session_project_relations (project_id)"
                )
            )
            result = await conn.execute(text("PRAGMA table_info(cron_jobs)"))
            cron_columns = {row[1] for row in result.fetchall()}
            for column, sql_type in (
                ("interval_seconds", "INTEGER"),
                ("interval_anchor_at", "DATETIME"),
            ):
                if column not in cron_columns:
                    await conn.execute(
                        text(f"ALTER TABLE cron_jobs ADD COLUMN {column} {sql_type}")
                    )
            # The table-level unique constraint already provides an index for UMO
            # lookups. Older schemas also created this redundant explicit index.
            await conn.execute(text("DROP INDEX IF EXISTS ix_umo_aliases_umo"))
            await conn.commit()
        await migrate_conversations(self.conversation_store)
        self.inited = True

    async def _ensure_persona_columns(self, conn) -> None:
        """Ensure legacy personas tables have all expected forward-compatible columns.

        Args:
            conn: Initialization transaction.
        """
        result = await conn.execute(text("PRAGMA table_info(personas)"))
        columns = {row[1] for row in result.fetchall()}

        for column, ddl in (
            ("folder_id", "VARCHAR(36) DEFAULT NULL"),
            ("sort_order", "INTEGER DEFAULT 0"),
            ("skills", "JSON"),
            ("custom_error_message", "TEXT"),
        ):
            if column not in columns:
                await conn.execute(
                    text(f"ALTER TABLE personas ADD COLUMN {column} {ddl}")
                )

    async def _ensure_platform_message_history_event_columns(self, conn) -> None:
        """Migrate WebChat associations from legacy markers to event identities.

        Args:
            conn: Initialization transaction.
        """
        table_columns: dict[str, set[str]] = {}
        for table, old, new in (
            ("platform_message_history", "llm_checkpoint_id", "turn_id"),
            ("webchat_threads", "base_checkpoint_id", "base_event_id"),
        ):
            columns = {
                row[1]
                for row in (
                    await conn.execute(text(f"PRAGMA table_info({table})"))
                ).all()
            }
            table_columns[table] = columns
            if old in columns and new not in columns:
                await conn.execute(
                    text(f"ALTER TABLE {table} RENAME COLUMN {old} TO {new}")
                )
            elif new not in columns:
                await conn.execute(
                    text(f"ALTER TABLE {table} ADD COLUMN {new} VARCHAR")
                )
        pmh_columns = table_columns["platform_message_history"]
        if "is_active" not in pmh_columns:
            await conn.execute(
                text(
                    "ALTER TABLE platform_message_history ADD COLUMN is_active BOOLEAN NOT NULL DEFAULT 1"
                )
            )
        if "context_event_id" not in pmh_columns:
            await conn.execute(
                text(
                    "ALTER TABLE platform_message_history ADD COLUMN context_event_id VARCHAR"
                )
            )
        await conn.execute(
            text(
                "CREATE INDEX IF NOT EXISTS ix_platform_message_history_turn_id ON platform_message_history (turn_id)"
            )
        )
        await conn.execute(
            text(
                "CREATE INDEX IF NOT EXISTS ix_platform_message_history_context_event_id ON platform_message_history (context_event_id)"
            )
        )
        await conn.execute(
            text(
                "CREATE INDEX IF NOT EXISTS ix_platform_message_history_platform_user_id ON platform_message_history (platform_id, user_id, id)"
            )
        )

    async def _ensure_chatui_project_workspace_columns(self, conn) -> None:
        """Ensure chatui_projects has workspace configuration columns."""
        result = await conn.execute(text("PRAGMA table_info(chatui_projects)"))
        columns = {row[1] for row in result.fetchall()}

        if "workspace_type" not in columns:
            await conn.execute(
                text(
                    "ALTER TABLE chatui_projects "
                    "ADD COLUMN workspace_type VARCHAR(32) NOT NULL DEFAULT 'session'"
                )
            )
        if "workspace_path" not in columns:
            await conn.execute(
                text("ALTER TABLE chatui_projects ADD COLUMN workspace_path VARCHAR")
            )
        await conn.execute(
            text(
                "UPDATE chatui_projects SET "
                "workspace_type = CASE "
                "WHEN LOWER(workspace_type) = 'custom' THEN 'project' "
                "ELSE workspace_type END, "
                "workspace_path = NULL "
                "WHERE SUBSTR(creator, 1, 8) = 'api_key:' "
                "AND (LOWER(workspace_type) = 'custom' OR workspace_path IS NOT NULL)"
            )
        )

    # ====
    # Platform Statistics
    # ====

    async def insert_platform_stats(
        self,
        platform_id,
        platform_type,
        count=1,
        timestamp=None,
    ) -> None:
        """Insert a new platform statistic record."""
        if timestamp is None:
            timestamp = datetime.now().replace(
                minute=0,
                second=0,
                microsecond=0,
            )
        current_hour = timestamp
        async with self.write_transaction() as session:
            await session.execute(
                text("""
                INSERT INTO platform_stats (timestamp, platform_id, platform_type, count)
                VALUES (:timestamp, :platform_id, :platform_type, :count)
                ON CONFLICT(timestamp, platform_id, platform_type) DO UPDATE SET
                    count = platform_stats.count + EXCLUDED.count
                """),
                {
                    "timestamp": current_hour,
                    "platform_id": platform_id,
                    "platform_type": platform_type,
                    "count": count,
                },
            )

    async def count_platform_stats(self) -> int:
        """Count the number of platform statistics records."""
        async with self.get_db() as session:
            session: AsyncSession
            result = await session.execute(
                select(func.count(col(PlatformStat.platform_id))).select_from(
                    PlatformStat,
                ),
            )
            count = result.scalar_one_or_none()
            return count if count is not None else 0

    async def get_platform_stats(self, offset_sec: int = 86400) -> list[PlatformStat]:
        """Get platform statistics within the specified offset in seconds.

        Rows are grouped by ``platform_id`` with ``count`` summed across the
        lookback window and ``id``, ``timestamp``, and ``platform_type`` taken
        from the latest row (``timestamp DESC, id DESC``).

        Args:
            offset_sec: Lookback window in seconds from the current local time.

        Returns:
            Aggregated ``PlatformStat`` rows grouped by ``platform_id``,
            ordered by latest timestamp descending.
        """
        async with self.get_db() as session:
            session: AsyncSession
            now = datetime.now()
            start_time = now - timedelta(seconds=offset_sec)
            windowed = (
                select(
                    col(PlatformStat.id).label("id"),
                    col(PlatformStat.timestamp).label("timestamp"),
                    col(PlatformStat.platform_id).label("platform_id"),
                    col(PlatformStat.platform_type).label("platform_type"),
                    func.sum(col(PlatformStat.count))
                    .over(partition_by=col(PlatformStat.platform_id))
                    .label("count"),
                    func.row_number()
                    .over(
                        partition_by=col(PlatformStat.platform_id),
                        order_by=(
                            desc(col(PlatformStat.timestamp)),
                            desc(col(PlatformStat.id)),
                        ),
                    )
                    .label("rn"),
                )
                .where(col(PlatformStat.timestamp) >= start_time)
                .subquery()
            )
            stmt = (
                select(
                    windowed.c.id,
                    windowed.c.timestamp,
                    windowed.c.platform_id,
                    windowed.c.platform_type,
                    windowed.c.count,
                )
                .where(windowed.c.rn == 1)
                .order_by(desc(windowed.c.timestamp), desc(windowed.c.id))
            )
            result = await session.execute(stmt)
            return [
                PlatformStat(
                    id=int(row.id),
                    timestamp=row.timestamp,
                    platform_id=row.platform_id,
                    platform_type=row.platform_type,
                    count=int(row.count or 0),
                )
                for row in result.all()
            ]

    @deprecated(
        version="4.30.0",
        reason="Managed Chat Providers record request usage automatically.",
    )
    async def insert_provider_stat(
        self,
        *,
        umo: str,
        provider_id: str,
        provider_model: str | None = None,
        conversation_id: str | None = None,
        status: str = "completed",
        stats: dict | None = None,
        agent_type: str = "internal",
    ) -> ProviderStat:
        """Insert a legacy provider statistic for an Agent turn."""
        stats = stats or {}
        token_usage = stats.get("token_usage", {})

        token_input_other = int(token_usage.get("input_other", 0) or 0)
        token_input_cached = int(token_usage.get("input_cached", 0) or 0)
        token_output = int(token_usage.get("output", 0) or 0)

        start_time = float(stats.get("start_time", 0.0) or 0.0)
        end_time = float(stats.get("end_time", 0.0) or 0.0)
        time_to_first_token = float(stats.get("time_to_first_token", 0.0) or 0.0)

        async with self.get_db() as session:
            session: AsyncSession
            async with session.begin():
                record = ProviderStat(
                    agent_type=agent_type,
                    status=status,
                    umo=umo,
                    conversation_id=conversation_id,
                    provider_id=provider_id,
                    provider_model=provider_model,
                    token_input_other=token_input_other,
                    token_input_cached=token_input_cached,
                    token_output=token_output,
                    start_time=start_time,
                    end_time=end_time,
                    time_to_first_token=time_to_first_token,
                )
                session.add(record)
                await session.flush()
                return record

    # ====
    # Conversation Management
    # ====

    async def get_conversations(
        self, user_id=None, platform_id=None, *, include_history: bool = True
    ):
        async with self.get_db(consistent_read=True) as session:
            session: AsyncSession
            query = select(ConversationV3).where(main_conversation_filter())

            if user_id:
                query = query.where(ConversationV3.umo == user_id)
            if platform_id:
                query = query.where(ConversationV3.platform_id == platform_id)
            # order by
            query = query.order_by(desc(ConversationV3.created_at))
            result = await session.execute(query)

            return await self.conversation_store.read_results(
                session, result.scalars().all(), include_history=include_history
            )

    async def get_main_conversation_owner(self, cid: str) -> str | None:
        """Look up the owner without loading the conversation's message history.

        Args:
            cid: Public conversation ID.

        Returns:
            The UMO, or None for a missing or native subagent conversation.
        """
        async with self.get_db() as session:
            return await session.scalar(
                select(ConversationV3.umo).where(
                    ConversationV3.conversation_id == cid, main_conversation_filter()
                )
            )

    async def get_conversation_by_id(self, cid, *, include_history: bool = True):
        async with self.get_db(consistent_read=True) as session:
            session: AsyncSession
            query = select(ConversationV3).where(
                ConversationV3.conversation_id == cid, main_conversation_filter()
            )
            result = await session.execute(query)
            conv = result.scalar_one_or_none()
            return (
                await self.conversation_store.read_result(
                    session, conv, include_history=include_history
                )
                if conv
                else None
            )

    async def get_all_conversations(self, page=1, page_size=20):
        async with self.get_db(consistent_read=True) as session:
            session: AsyncSession
            offset = (page - 1) * page_size
            result = await session.execute(
                select(ConversationV3)
                .where(main_conversation_filter())
                .order_by(desc(ConversationV3.created_at))
                .offset(offset)
                .limit(page_size),
            )
            return await self.conversation_store.read_results(
                session, result.scalars().all()
            )

    async def get_filtered_conversations(
        self,
        page=1,
        page_size=20,
        platform_ids=None,
        search_query="",
        include_history=True,
        **kwargs,
    ):
        async with self.get_db(consistent_read=True) as session:
            session: AsyncSession
            # Build the base query with filters
            base_query = select(ConversationV3)
            conditions = [main_conversation_filter()]

            if platform_ids:
                conditions.append(col(ConversationV3.platform_id).in_(platform_ids))
            # WebChat titles live on the platform session, not on the
            # conversation row, so the search also matches session titles.
            if search_query:
                conditions.append(
                    or_(
                        col(ConversationV3.title).icontains(
                            search_query, autoescape=True
                        ),
                        col(ConversationV3.umo).icontains(
                            search_query, autoescape=True
                        ),
                        col(ConversationV3.conversation_id).icontains(
                            search_query, autoescape=True
                        ),
                        _conversation_content_match(search_query),
                        _webchat_session_title_match(search_query),
                    )
                )
            keyword_query = str(kwargs.get("keyword_query") or "").strip()
            if keyword_query:
                conditions.append(
                    or_(
                        col(ConversationV3.title).icontains(
                            keyword_query, autoescape=True
                        ),
                        _conversation_content_match(keyword_query),
                        _webchat_session_title_match(keyword_query),
                    )
                )
            message_types = kwargs.get("message_types") or []
            if message_types:
                conditions.append(
                    or_(
                        *(
                            col(ConversationV3.umo).like(f"%:{msg_type}:%")
                            for msg_type in message_types
                        )
                    )
                )
            platforms = kwargs.get("platforms") or []
            if platforms:
                conditions.append(col(ConversationV3.platform_id).in_(platforms))
            exclude_ids = kwargs.get("exclude_ids") or []
            for exclude_id in exclude_ids:
                # Match the whole UMO or its platform segment only, so an id
                # like "astrbot" does not swallow platforms such as
                # "astrbotweb". Escape LIKE wildcards inside the id itself.
                escaped = _escape_like(exclude_id)
                conditions.append(
                    not_(
                        or_(
                            col(ConversationV3.umo) == exclude_id,
                            col(ConversationV3.umo).like(f"{escaped}:%", escape="\\"),
                        )
                    )
                )
            exclude_platforms = kwargs.get("exclude_platforms") or []
            if exclude_platforms:
                conditions.append(
                    not_(col(ConversationV3.platform_id).in_(exclude_platforms))
                )
            umo_query = str(kwargs.get("umo_query") or "").strip()
            if umo_query:
                conditions.append(
                    col(ConversationV3.umo).icontains(umo_query, autoescape=True)
                )

            if conditions:
                base_query = base_query.where(*conditions)

            group_by_session = bool(kwargs.get("group_by_session", False))
            session_key = col(ConversationV3.umo)
            if group_by_session and kwargs.get("group_webchat"):
                session_key = case(
                    (col(ConversationV3.platform_id) == "webchat", "webchat"),
                    else_=literal("umo:").concat(session_key),
                )

            # Get total count matching the filters
            conversation_pk = col(ConversationV3.id)
            count_target = (
                func.distinct(session_key) if group_by_session else conversation_pk
            )
            count_query = select(func.count(count_target))
            if conditions:
                count_query = count_query.where(*conditions)
            total_count = await session.execute(count_query)
            total = total_count.scalar_one()

            # Get paginated results
            offset = (page - 1) * page_size
            sort_by = kwargs.get("sort_by", "created_at")
            sort_order = kwargs.get("sort_order", "desc")
            sort_column = col(
                ConversationV3.updated_at
                if sort_by == "updated_at"
                else ConversationV3.created_at
            )
            order = sort_column.asc if sort_order == "asc" else sort_column.desc
            tie_breaker = (
                conversation_pk.asc if sort_order == "asc" else conversation_pk.desc
            )
            if group_by_session:
                session_sort = func.max(sort_column).label("session_sort")
                session_tie_breaker = func.max(conversation_pk).label(
                    "session_tie_breaker"
                )
                session_query = select(
                    session_key,
                    session_sort,
                    session_tie_breaker,
                )
                if conditions:
                    session_query = session_query.where(*conditions)
                session_order = (
                    session_sort.asc if sort_order == "asc" else session_sort.desc
                )
                session_tie_order = (
                    session_tie_breaker.asc
                    if sort_order == "asc"
                    else session_tie_breaker.desc
                )
                session_rows = await session.execute(
                    session_query.group_by(session_key)
                    .order_by(session_order())
                    .order_by(session_tie_order())
                    .offset(offset)
                    .limit(page_size)
                )
                session_keys = [row[0] for row in session_rows.all()]
                if not session_keys:
                    return [], total
                session_rank = case(
                    {key: index for index, key in enumerate(session_keys)},
                    value=session_key,
                    else_=len(session_keys),
                )
                result_query = (
                    base_query.where(session_key.in_(session_keys))
                    .order_by(session_rank)
                    .order_by(order())
                    .order_by(tie_breaker())
                )
            else:
                result_query = (
                    base_query.order_by(order())
                    .order_by(tie_breaker())
                    .offset(offset)
                    .limit(page_size)
                )
            if (
                not group_by_session
                and sort_by == "created_at"
                and (len(platforms) > 1 or len(platform_ids or []) > 1)
            ):
                compiled = result_query.compile(
                    dialect=sqlite_dialect(paramstyle="named"),
                    compile_kwargs={"render_postcompile": True},
                )
                indexed_sql = compiled.string.replace(
                    "FROM conversations_v3",
                    "FROM conversations_v3 INDEXED BY ix_conversations_v3_created_id",
                    1,
                )
                result_query = select(ConversationV3).from_statement(
                    text(indexed_sql).columns(*ConversationV3.__table__.columns)
                )
                result = await session.execute(result_query, compiled.params)
            else:
                result = await session.execute(result_query)
            conversations = await self.conversation_store.read_results(
                session, result.scalars().all(), include_history
            )

            return conversations, total

    async def get_conversation_platform_ids(self) -> list[str]:
        """Return distinct platform IDs referenced by conversation history.

        Returns:
            Sorted platform IDs that have at least one conversation.
        """
        async with self.get_db() as session:
            result = await session.execute(
                select(ConversationV3.platform_id)
                .where(main_conversation_filter())
                .distinct()
                .order_by(ConversationV3.platform_id)
            )
            return [platform_id for platform_id in result.scalars() if platform_id]

    async def create_conversation(
        self,
        user_id,
        platform_id,
        content=None,
        title=None,
        persona_id=None,
        cid=None,
        created_at=None,
        updated_at=None,
    ):
        conv = await self.conversation_store.create(
            umo=user_id,
            platform_id=platform_id,
            content=content,
            title=title,
            persona_id=persona_id,
            cid=cid,
            created_at=created_at,
            updated_at=updated_at,
        )
        async with self.get_db() as session:
            return await self.conversation_store.read_result(session, conv)

    async def update_conversation(
        self,
        cid,
        title=None,
        persona_id=None,
        content=None,
        token_usage=None,
        *,
        expected_revision: ConversationRevision | None = None,
        return_result: bool = True,
    ) -> ConversationRead | None:
        async with self.get_db() as session:
            row = (
                await session.execute(
                    select(ConversationV3.id, conversation_revision_columns()[1]).where(
                        ConversationV3.conversation_id == cid,
                        main_conversation_filter(),
                    )
                )
            ).one_or_none()
        if row is None:
            return None
        _, leaf_event_id = row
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
        if expected_revision is not None:
            expected_head = expected_revision.head_seq
            expected_leaf = expected_revision.leaf_event_id
        else:
            # Only a non-empty history depends on the previously selected leaf.
            expected_head = NOT_GIVEN
            expected_leaf = leaf_event_id if content else NOT_GIVEN
        await self.conversation_store.append(
            cid,
            drafts,
            history=content,
            expected_head=expected_head,
            expected_leaf=expected_leaf,
        )
        return await self.get_conversation_by_id(cid) if return_result else None

    async def delete_conversation(self, cid) -> None:
        async with self.get_db() as session:
            main_id = await session.scalar(
                select(ConversationV3.id).where(
                    ConversationV3.conversation_id == cid, main_conversation_filter()
                )
            )
        if main_id is None:
            return
        await self.conversation_store.delete(cid=cid)

    async def delete_conversations_by_user_id(self, user_id: str) -> None:
        await self.conversation_store.delete(umo=user_id)

    async def get_session_conversations(
        self,
        page=1,
        page_size=20,
        search_query=None,
        platform=None,
    ) -> tuple[list[dict], int]:
        """Get paginated session conversations with joined conversation and persona details."""
        async with self.get_db() as session:
            session: AsyncSession
            offset = (page - 1) * page_size
            conversation_id = col(Preference.value)["val"].as_string()

            base_query = (
                select(
                    col(Preference.scope_id).label("session_id"),
                    conversation_id.label("conversation_id"),
                    col(ConversationV3.persona_id).label("persona_id"),
                    col(ConversationV3.title).label("title"),
                    col(Persona.persona_id).label("persona_name"),
                )
                .select_from(Preference)
                .outerjoin(
                    ConversationV3,
                    conversation_id == ConversationV3.conversation_id,
                )
                .outerjoin(
                    Persona,
                    col(ConversationV3.persona_id) == Persona.persona_id,
                )
                .where(Preference.scope == "umo", Preference.key == "sel_conv_id")
            )

            # 搜索筛选
            if search_query:
                search_pattern = f"%{search_query}%"
                base_query = base_query.where(
                    or_(
                        col(Preference.scope_id).ilike(search_pattern),
                        col(ConversationV3.title).ilike(search_pattern),
                        col(Persona.persona_id).ilike(search_pattern),
                    ),
                )

            # 平台筛选
            if platform:
                platform_pattern = f"{platform}:%"
                base_query = base_query.where(
                    col(Preference.scope_id).like(platform_pattern),
                )

            # 排序
            base_query = base_query.order_by(Preference.scope_id)

            # 分页结果
            result_query = base_query.offset(offset).limit(page_size)
            result = await session.execute(result_query)
            rows = result.fetchall()

            # 查询总数（应用相同的筛选条件）
            count_base_query = (
                select(func.count(col(Preference.scope_id)))
                .select_from(Preference)
                .outerjoin(
                    ConversationV3,
                    conversation_id == ConversationV3.conversation_id,
                )
                .outerjoin(
                    Persona,
                    col(ConversationV3.persona_id) == Persona.persona_id,
                )
                .where(Preference.scope == "umo", Preference.key == "sel_conv_id")
            )

            # 应用相同的搜索和平台筛选条件到计数查询
            if search_query:
                search_pattern = f"%{search_query}%"
                count_base_query = count_base_query.where(
                    or_(
                        col(Preference.scope_id).ilike(search_pattern),
                        col(ConversationV3.title).ilike(search_pattern),
                        col(Persona.persona_id).ilike(search_pattern),
                    ),
                )

            if platform:
                platform_pattern = f"{platform}:%"
                count_base_query = count_base_query.where(
                    col(Preference.scope_id).like(platform_pattern),
                )

            total_result = await session.execute(count_base_query)
            total = total_result.scalar() or 0

            sessions_data = [
                {
                    "session_id": row.session_id,
                    "conversation_id": row.conversation_id,
                    "persona_id": row.persona_id,
                    "title": row.title,
                    "persona_name": row.persona_name,
                }
                for row in rows
            ]
            return sessions_data, total

    async def insert_platform_message_history(
        self,
        platform_id,
        user_id,
        content,
        sender_id=None,
        sender_name=None,
        turn_id=None,
        max_messages=None,
    ):
        """Insert a new platform message history record."""
        async with self.write_transaction() as session:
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
                    select(
                        func.json_extract(baseline_messages.c.value, "$.message.role")
                    )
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
                    select(ConversationEvent.event_id)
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
                new_history.context_event_id = (
                    await session.execute(query)
                ).scalar_one_or_none()
                if new_history.context_event_id:
                    # Older databases may have an automatic snapshot for this position.
                    snapshot_id = (
                        await session.execute(
                            text("""SELECT event_id FROM conversation_events
                                WHERE conversation_ref=(SELECT conversation_ref
                                    FROM conversation_events WHERE event_id=:turn_id)
                                  AND type='context.rebased'
                                  AND json_extract(payload,'$.reason')='snapshot'
                                  AND json_extract(payload,'$.origin')='system'
                                  AND json_extract(payload,'$.source_event_id')=:source
                                ORDER BY seq DESC LIMIT 1"""),
                            {
                                "turn_id": turn_id,
                                "source": new_history.context_event_id,
                            },
                        )
                    ).scalar_one_or_none()
                    if snapshot_id:
                        new_history.context_event_id = snapshot_id
            session.add(new_history)
            await session.flush()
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
                await session.execute(
                    delete(PlatformMessageHistory).where(
                        col(PlatformMessageHistory.platform_id) == platform_id,
                        col(PlatformMessageHistory.user_id) == user_id,
                        col(PlatformMessageHistory.id).not_in(keep_ids),
                    )
                )
            return new_history

    async def update_platform_message_history(
        self,
        message_id: int,
        content: dict | None = None,
        turn_id: str | None = None,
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

        async with self.write_transaction() as session:
            await session.execute(
                update(PlatformMessageHistory)
                .where(col(PlatformMessageHistory.id) == message_id)
                .values(**values)
            )

    async def delete_platform_message_history_by_id(self, message_id: int) -> None:
        """Delete a platform message history record by ID."""
        async with self.get_db() as session:
            session: AsyncSession
            async with session.begin():
                await session.execute(
                    delete(PlatformMessageHistory).where(
                        col(PlatformMessageHistory.id) == message_id
                    )
                )

    async def delete_platform_message_offset(
        self,
        platform_id,
        user_id,
        offset_sec=86400,
    ) -> None:
        """Delete platform message history records newer than the specified offset."""
        async with self.get_db() as session:
            session: AsyncSession
            async with session.begin():
                # created_at stores UTC wall-clock values, so compare in UTC.
                now = datetime.now(UTC)
                cutoff_time = now - timedelta(seconds=offset_sec)
                await session.execute(
                    delete(PlatformMessageHistory).where(
                        col(PlatformMessageHistory.platform_id) == platform_id,
                        col(PlatformMessageHistory.user_id) == user_id,
                        col(PlatformMessageHistory.created_at) >= cutoff_time,
                    ),
                )

    async def get_platform_message_history(
        self,
        platform_id,
        user_id,
        page=1,
        page_size=20,
    ):
        """Get platform message history records."""
        async with self.get_db() as session:
            session: AsyncSession
            offset = (page - 1) * page_size
            query = (
                select(PlatformMessageHistory)
                .where(
                    PlatformMessageHistory.platform_id == platform_id,
                    PlatformMessageHistory.user_id == user_id,
                    PlatformMessageHistory.is_active == True,  # noqa: E712
                )
                .order_by(
                    desc(PlatformMessageHistory.created_at),
                    desc(PlatformMessageHistory.id),
                )
            )
            result = await session.execute(query.offset(offset).limit(page_size))
            return result.scalars().all()

    async def count_platform_message_history(
        self,
        platform_id: str,
        user_id: str,
    ) -> int:
        """Count platform message history records for a scope.

        Args:
            platform_id: Platform identifier used to partition history.
            user_id: Platform user or session identifier.

        Returns:
            Number of records matching the platform/user scope.
        """
        async with self.get_db() as session:
            session: AsyncSession
            result = await session.execute(
                select(func.count(col(PlatformMessageHistory.id))).where(
                    PlatformMessageHistory.platform_id == platform_id,
                    PlatformMessageHistory.user_id == user_id,
                )
            )
            return int(result.scalar_one() or 0)

    async def get_platform_message_history_by_id(
        self, message_id: int
    ) -> PlatformMessageHistory | None:
        """Get a platform message history record by its ID."""
        async with self.get_db() as session:
            session: AsyncSession
            query = select(PlatformMessageHistory).where(
                PlatformMessageHistory.id == message_id
            )
            result = await session.execute(query)
            return result.scalar_one_or_none()

    async def create_webchat_thread(
        self,
        creator: str,
        parent_session_id: str,
        parent_message_id: int,
        base_event_id: str,
        selected_text: str,
    ) -> WebChatThread:
        """Create a WebChat side thread."""
        async with self.get_db() as session:
            session: AsyncSession
            async with session.begin():
                thread = WebChatThread(
                    creator=creator,
                    parent_session_id=parent_session_id,
                    parent_message_id=parent_message_id,
                    base_event_id=base_event_id,
                    selected_text=selected_text,
                )
                session.add(thread)
                await session.flush()
                await session.refresh(thread)
                return thread

    async def get_webchat_thread_by_id(
        self,
        thread_id: str,
    ) -> WebChatThread | None:
        """Get a WebChat side thread by thread_id."""
        async with self.get_db() as session:
            session: AsyncSession
            result = await session.execute(
                select(WebChatThread).where(WebChatThread.thread_id == thread_id)
            )
            return result.scalar_one_or_none()

    async def get_webchat_threads_by_parent_session(
        self,
        parent_session_id: str,
        creator: str | None = None,
    ) -> list[WebChatThread]:
        """Get side threads for a parent WebChat session."""
        async with self.get_db() as session:
            session: AsyncSession
            query = select(WebChatThread).where(
                WebChatThread.parent_session_id == parent_session_id
            )
            if creator is not None:
                query = query.where(WebChatThread.creator == creator)
            query = query.order_by(col(WebChatThread.created_at))
            result = await session.execute(query)
            return list(result.scalars().all())

    async def get_webchat_thread_by_parent_message_and_text(
        self,
        parent_session_id: str,
        parent_message_id: int,
        selected_text: str,
        creator: str | None = None,
    ) -> WebChatThread | None:
        """Get an existing side thread for the same selected text."""
        async with self.get_db() as session:
            session: AsyncSession
            query = select(WebChatThread).where(
                WebChatThread.parent_session_id == parent_session_id,
                WebChatThread.parent_message_id == parent_message_id,
                WebChatThread.selected_text == selected_text,
            )
            if creator is not None:
                query = query.where(WebChatThread.creator == creator)
            result = await session.execute(query)
            return result.scalar_one_or_none()

    async def delete_webchat_thread(self, thread_id: str) -> None:
        """Delete a WebChat side thread."""
        async with self.get_db() as session:
            session: AsyncSession
            async with session.begin():
                await session.execute(
                    delete(WebChatThread).where(
                        col(WebChatThread.thread_id) == thread_id
                    )
                )

    async def delete_webchat_threads_by_parent_session(
        self,
        parent_session_id: str,
    ) -> list[str]:
        """Delete side threads for a parent WebChat session."""
        threads = await self.get_webchat_threads_by_parent_session(parent_session_id)
        thread_ids = [thread.thread_id for thread in threads]
        if not thread_ids:
            return []
        async with self.get_db() as session:
            session: AsyncSession
            async with session.begin():
                await session.execute(
                    delete(WebChatThread).where(
                        col(WebChatThread.thread_id).in_(thread_ids)
                    )
                )
        return thread_ids

    async def delete_webchat_threads_by_parent_message_ids(
        self,
        parent_session_id: str,
        parent_message_ids: list[int],
    ) -> list[str]:
        """Delete side threads linked to parent message IDs."""
        if not parent_message_ids:
            return []
        async with self.get_db() as session:
            session: AsyncSession
            result = await session.execute(
                select(WebChatThread.thread_id).where(
                    WebChatThread.parent_session_id == parent_session_id,
                    col(WebChatThread.parent_message_id).in_(parent_message_ids),
                )
            )
            thread_ids = list(result.scalars().all())
        if not thread_ids:
            return []
        async with self.get_db() as session:
            session: AsyncSession
            async with session.begin():
                await session.execute(
                    delete(WebChatThread).where(
                        col(WebChatThread.thread_id).in_(thread_ids)
                    )
                )
        return thread_ids

    async def insert_attachment(self, path, type, mime_type):
        """Insert a new attachment record."""
        async with self.write_transaction() as session:
            new_attachment = Attachment(
                path=path,
                type=type,
                mime_type=mime_type,
            )
            session.add(new_attachment)
            return new_attachment

    async def get_attachment_by_id(self, attachment_id):
        """Get an attachment by its ID."""
        async with self.get_db() as session:
            session: AsyncSession
            query = select(Attachment).where(Attachment.attachment_id == attachment_id)
            result = await session.execute(query)
            return result.scalar_one_or_none()

    async def get_attachments(self, attachment_ids: list[str]) -> list:
        """Get multiple attachments by their IDs."""
        if not attachment_ids:
            return []
        async with self.get_db() as session:
            session: AsyncSession
            query = select(Attachment).where(
                col(Attachment.attachment_id).in_(attachment_ids)
            )
            result = await session.execute(query)
            return list(result.scalars().all())

    async def delete_attachment(self, attachment_id: str) -> bool:
        """Delete an attachment by its ID.

        Returns True if the attachment was deleted, False if it was not found.
        """
        async with self.get_db() as session:
            session: AsyncSession
            async with session.begin():
                query = delete(Attachment).where(
                    col(Attachment.attachment_id) == attachment_id
                )
                result = T.cast(CursorResult, await session.execute(query))
                return result.rowcount > 0

    async def delete_attachments(self, attachment_ids: list[str]) -> int:
        """Delete multiple attachments by their IDs.

        Returns the number of attachments deleted.
        """
        if not attachment_ids:
            return 0
        async with self.get_db() as session:
            session: AsyncSession
            async with session.begin():
                query = delete(Attachment).where(
                    col(Attachment.attachment_id).in_(attachment_ids)
                )
                result = T.cast(CursorResult, await session.execute(query))
                return result.rowcount

    async def create_api_key(
        self,
        name: str,
        key_hash: str,
        key_prefix: str,
        scopes: list[str] | None,
        created_by: str,
        expires_at: datetime | None = None,
    ) -> ApiKey:
        """Create a new API key record."""
        async with self.get_db() as session:
            session: AsyncSession
            async with session.begin():
                api_key = ApiKey(
                    name=name,
                    key_hash=key_hash,
                    key_prefix=key_prefix,
                    scopes=scopes,
                    created_by=created_by,
                    expires_at=expires_at,
                )
                session.add(api_key)
                await session.flush()
                await session.refresh(api_key)
                return api_key

    async def list_api_keys(self) -> list[ApiKey]:
        """List all API keys."""
        async with self.get_db() as session:
            session: AsyncSession
            result = await session.execute(
                select(ApiKey).order_by(desc(ApiKey.created_at))
            )
            return list(result.scalars().all())

    async def get_api_key_by_id(self, key_id: str) -> ApiKey | None:
        """Get an API key by key_id."""
        async with self.get_db() as session:
            session: AsyncSession
            result = await session.execute(
                select(ApiKey).where(ApiKey.key_id == key_id)
            )
            return result.scalar_one_or_none()

    async def get_active_api_key_by_hash(self, key_hash: str) -> ApiKey | None:
        """Get an active API key by hash (not revoked, not expired)."""
        async with self.get_db() as session:
            session: AsyncSession
            now = datetime.now(UTC)
            query = select(ApiKey).where(
                ApiKey.key_hash == key_hash,
                col(ApiKey.revoked_at).is_(None),
                or_(col(ApiKey.expires_at).is_(None), col(ApiKey.expires_at) > now),
            )
            result = await session.execute(query)
            return result.scalar_one_or_none()

    async def touch_api_key(self, key_id: str) -> None:
        """Update last_used_at of an API key."""
        async with self.write_transaction() as session:
            await session.execute(
                update(ApiKey)
                .where(col(ApiKey.key_id) == key_id)
                .values(last_used_at=datetime.now(UTC)),
            )

    async def revoke_api_key(self, key_id: str) -> bool:
        """Revoke an API key."""
        async with self.get_db() as session:
            session: AsyncSession
            async with session.begin():
                query = (
                    update(ApiKey)
                    .where(col(ApiKey.key_id) == key_id)
                    .values(revoked_at=datetime.now(UTC))
                )
                result = T.cast(CursorResult, await session.execute(query))
                return result.rowcount > 0

    async def delete_api_key(self, key_id: str) -> bool:
        """Delete an API key."""
        async with self.get_db() as session:
            session: AsyncSession
            async with session.begin():
                result = T.cast(
                    CursorResult,
                    await session.execute(
                        delete(ApiKey).where(col(ApiKey.key_id) == key_id)
                    ),
                )
                return result.rowcount > 0

    async def insert_persona(
        self,
        persona_id,
        system_prompt,
        begin_dialogs=None,
        tools=None,
        skills=None,
        custom_error_message=None,
        folder_id=None,
        sort_order=0,
    ):
        """Insert a new persona record."""
        async with self.get_db() as session:
            session: AsyncSession
            async with session.begin():
                new_persona = Persona(
                    persona_id=persona_id,
                    system_prompt=system_prompt,
                    begin_dialogs=begin_dialogs or [],
                    tools=tools,
                    skills=skills,
                    custom_error_message=custom_error_message,
                    folder_id=folder_id,
                    sort_order=sort_order,
                )
                session.add(new_persona)
                await session.flush()
                await session.refresh(new_persona)
                return new_persona

    async def get_persona_by_id(self, persona_id):
        """Get a persona by its ID."""
        async with self.get_db() as session:
            session: AsyncSession
            query = select(Persona).where(Persona.persona_id == persona_id)
            result = await session.execute(query)
            return result.scalar_one_or_none()

    async def get_personas(self):
        """Get all personas for a specific bot."""
        async with self.get_db() as session:
            session: AsyncSession
            query = select(Persona)
            result = await session.execute(query)
            return result.scalars().all()

    async def update_persona(
        self,
        persona_id,
        system_prompt=None,
        begin_dialogs=None,
        tools=NOT_GIVEN,
        skills=NOT_GIVEN,
        custom_error_message=NOT_GIVEN,
    ):
        """Update a persona's system prompt or begin dialogs."""
        async with self.get_db() as session:
            session: AsyncSession
            async with session.begin():
                query = update(Persona).where(col(Persona.persona_id) == persona_id)
                values = {}
                if system_prompt is not None:
                    values["system_prompt"] = system_prompt
                if begin_dialogs is not None:
                    values["begin_dialogs"] = begin_dialogs
                if tools is not NOT_GIVEN:
                    values["tools"] = tools
                if skills is not NOT_GIVEN:
                    values["skills"] = skills
                if custom_error_message is not NOT_GIVEN:
                    values["custom_error_message"] = custom_error_message
                if not values:
                    return None
                query = query.values(**values)
                await session.execute(query)
        return await self.get_persona_by_id(persona_id)

    async def delete_persona(self, persona_id) -> None:
        """Delete a persona by its ID."""
        async with self.get_db() as session:
            session: AsyncSession
            async with session.begin():
                await session.execute(
                    delete(Persona).where(col(Persona.persona_id) == persona_id),
                )

    # ====
    # Persona Folder Management
    # ====

    async def insert_persona_folder(
        self,
        name: str,
        parent_id: str | None = None,
        description: str | None = None,
        sort_order: int = 0,
    ) -> PersonaFolder:
        """Insert a new persona folder."""
        async with self.get_db() as session:
            session: AsyncSession
            async with session.begin():
                new_folder = PersonaFolder(
                    name=name,
                    parent_id=parent_id,
                    description=description,
                    sort_order=sort_order,
                )
                session.add(new_folder)
                await session.flush()
                await session.refresh(new_folder)
                return new_folder

    async def get_persona_folder_by_id(self, folder_id: str) -> PersonaFolder | None:
        """Get a persona folder by its folder_id."""
        async with self.get_db() as session:
            session: AsyncSession
            query = select(PersonaFolder).where(PersonaFolder.folder_id == folder_id)
            result = await session.execute(query)
            return result.scalar_one_or_none()

    async def get_persona_folders(
        self, parent_id: str | None = None
    ) -> list[PersonaFolder]:
        """Get all persona folders, optionally filtered by parent_id.

        Args:
            parent_id: If None, returns root folders only. If specified, returns
                       children of that folder.
        """
        async with self.get_db() as session:
            session: AsyncSession
            if parent_id is None:
                # Get root folders (parent_id is NULL)
                query = (
                    select(PersonaFolder)
                    .where(col(PersonaFolder.parent_id).is_(None))
                    .order_by(col(PersonaFolder.sort_order), col(PersonaFolder.name))
                )
            else:
                query = (
                    select(PersonaFolder)
                    .where(PersonaFolder.parent_id == parent_id)
                    .order_by(col(PersonaFolder.sort_order), col(PersonaFolder.name))
                )
            result = await session.execute(query)
            return list(result.scalars().all())

    async def get_all_persona_folders(self) -> list[PersonaFolder]:
        """Get all persona folders."""
        async with self.get_db() as session:
            session: AsyncSession
            query = select(PersonaFolder).order_by(
                col(PersonaFolder.sort_order), col(PersonaFolder.name)
            )
            result = await session.execute(query)
            return list(result.scalars().all())

    async def update_persona_folder(
        self,
        folder_id: str,
        name: str | None = None,
        parent_id: T.Any = NOT_GIVEN,
        description: T.Any = NOT_GIVEN,
        sort_order: int | None = None,
    ) -> PersonaFolder | None:
        """Update a persona folder."""
        async with self.get_db() as session:
            session: AsyncSession
            async with session.begin():
                query = update(PersonaFolder).where(
                    col(PersonaFolder.folder_id) == folder_id
                )
                values: dict[str, T.Any] = {}
                if name is not None:
                    values["name"] = name
                if parent_id is not NOT_GIVEN:
                    values["parent_id"] = parent_id
                if description is not NOT_GIVEN:
                    values["description"] = description
                if sort_order is not None:
                    values["sort_order"] = sort_order
                if not values:
                    return None
                query = query.values(**values)
                await session.execute(query)
        return await self.get_persona_folder_by_id(folder_id)

    async def delete_persona_folder(self, folder_id: str) -> None:
        """Delete a folder, moving its direct personas and child folders to root.

        Descendant folders retain their contents and internal hierarchy.

        Args:
            folder_id: ID of the folder to delete.
        """
        async with self.get_db() as session:
            session: AsyncSession
            async with session.begin():
                # Move personas to root directory
                await session.execute(
                    update(Persona)
                    .where(col(Persona.folder_id) == folder_id)
                    .values(folder_id=None)
                )
                # Preserve child subtrees by moving them to the root directory.
                await session.execute(
                    update(PersonaFolder)
                    .where(col(PersonaFolder.parent_id) == folder_id)
                    .values(parent_id=None)
                )
                # Delete the folder
                await session.execute(
                    delete(PersonaFolder).where(
                        col(PersonaFolder.folder_id) == folder_id
                    ),
                )

    async def move_persona_to_folder(
        self, persona_id: str, folder_id: str | None
    ) -> Persona | None:
        """Move a persona to a folder (or root if folder_id is None)."""
        async with self.get_db() as session:
            session: AsyncSession
            async with session.begin():
                await session.execute(
                    update(Persona)
                    .where(col(Persona.persona_id) == persona_id)
                    .values(folder_id=folder_id)
                )
        return await self.get_persona_by_id(persona_id)

    async def get_personas_by_folder(
        self, folder_id: str | None = None
    ) -> list[Persona]:
        """Get all personas in a specific folder.

        Args:
            folder_id: If None, returns personas in root directory.
        """
        async with self.get_db() as session:
            session: AsyncSession
            if folder_id is None:
                query = (
                    select(Persona)
                    .where(col(Persona.folder_id).is_(None))
                    .order_by(col(Persona.sort_order), col(Persona.persona_id))
                )
            else:
                query = (
                    select(Persona)
                    .where(Persona.folder_id == folder_id)
                    .order_by(col(Persona.sort_order), col(Persona.persona_id))
                )
            result = await session.execute(query)
            return list(result.scalars().all())

    async def batch_update_sort_order(
        self,
        items: list[dict],
    ) -> None:
        """Batch update sort_order for personas and/or folders.

        Args:
            items: List of dicts with keys:
                - id: The persona_id or folder_id
                - type: Either "persona" or "folder"
                - sort_order: The new sort_order value
        """
        if not items:
            return

        async with self.get_db() as session:
            session: AsyncSession
            async with session.begin():
                for item in items:
                    item_id = item.get("id")
                    item_type = item.get("type")
                    sort_order = item.get("sort_order")

                    if item_id is None or item_type is None or sort_order is None:
                        continue

                    if item_type == "persona":
                        await session.execute(
                            update(Persona)
                            .where(col(Persona.persona_id) == item_id)
                            .values(sort_order=sort_order)
                        )
                    elif item_type == "folder":
                        await session.execute(
                            update(PersonaFolder)
                            .where(col(PersonaFolder.folder_id) == item_id)
                            .values(sort_order=sort_order)
                        )

    async def insert_preference_or_update(self, scope, scope_id, key, value):
        """Insert a new preference record or update if it exists."""
        async with self.write_transaction() as session:
            query = select(Preference).where(
                Preference.scope == scope,
                Preference.scope_id == scope_id,
                Preference.key == key,
            )
            result = await session.execute(query)
            existing_preference = result.scalar_one_or_none()
            if existing_preference:
                existing_preference.value = value
                return existing_preference
            new_preference = Preference(
                scope=scope,
                scope_id=scope_id,
                key=key,
                value=value,
            )
            session.add(new_preference)
            return new_preference

    async def get_preference(self, scope, scope_id, key):
        """Get a preference by key."""
        async with self.get_db() as session:
            session: AsyncSession
            query = select(Preference).where(
                Preference.scope == scope,
                Preference.scope_id == scope_id,
                Preference.key == key,
            )
            result = await session.execute(query)
            return result.scalar_one_or_none()

    def get_preference_sync(
        self,
        scope: str,
        scope_id: str,
        key: str,
    ) -> dict | None:
        """Synchronous point query for a single preference value.

        Uses a dedicated stdlib sqlite3 connection instead of the async
        SQLAlchemy pool, so deprecated synchronous SharedPreferences APIs never
        wait on (or deadlock against) the event-loop-owned pool. The database
        runs in WAL mode, so this short index lookup can read concurrently with
        the async writer.

        Args:
            scope: Preference scope.
            scope_id: Identifier within the preference scope.
            key: Preference key.

        Returns:
            The stored value dict (e.g. ``{"val": ...}``), or None if missing.
        """
        conn = sqlite3.connect(Path(self.db_path), timeout=30)
        try:
            row = conn.execute(
                "SELECT value FROM preferences "
                "WHERE scope = ? AND scope_id = ? AND key = ?",
                (scope, scope_id, key),
            ).fetchone()
            if row is None:
                return None
            value = row[0]
            return (
                json.loads(value)
                if isinstance(value, (str, bytes, bytearray))
                else value
            )
        finally:
            conn.close()

    def get_preferences_sync(
        self,
        scope: str,
        scope_id: str | None = None,
        key: str | None = None,
    ) -> list[Preference]:
        """Synchronously query preferences within a scope.

        This compatibility path uses a dedicated sqlite3 connection instead of
        the async SQLAlchemy pool. It only loads the range explicitly requested
        by the deprecated synchronous API and is never called during startup.

        Args:
            scope: Preference scope to query.
            scope_id: Optional identifier within the scope.
            key: Optional preference key.

        Returns:
            Preferences matching the supplied filters.
        """
        query = "SELECT scope, scope_id, key, value FROM preferences WHERE scope = ?"
        params: list[str] = [scope]
        if scope_id is not None:
            query += " AND scope_id = ?"
            params.append(scope_id)
        if key is not None:
            query += " AND key = ?"
            params.append(key)

        conn = sqlite3.connect(Path(self.db_path), timeout=30)
        try:
            rows = conn.execute(query, params).fetchall()
            preferences = []
            for row_scope, row_scope_id, row_key, row_value in rows:
                value = (
                    json.loads(row_value)
                    if isinstance(row_value, (str, bytes, bytearray))
                    else row_value
                )
                preferences.append(
                    Preference(
                        scope=row_scope,
                        scope_id=row_scope_id,
                        key=row_key,
                        value=value,
                    )
                )
            return preferences
        finally:
            conn.close()

    async def get_preferences(self, scope=None, scope_id=None, key=None):
        """Get preferences, optionally filtered by scope, scope ID, or key."""
        async with self.get_db() as session:
            session: AsyncSession
            query = select(Preference)
            if scope is not None:
                query = query.where(Preference.scope == scope)
            if scope_id is not None:
                query = query.where(Preference.scope_id == scope_id)
            if key is not None:
                query = query.where(Preference.key == key)
            result = await session.execute(query)
            return result.scalars().all()

    async def get_preferences_page(
        self, scope: str, scope_id: str, after: str | None
    ) -> tuple[list[tuple[str, T.Any]], bool]:
        """Read a bounded page in one worker call without per-row async I/O.

        Args:
            scope: Preference category.
            scope_id: Owner within the category.
            after: Exclusive lower bound, or None for the first page.

        Returns:
            Key-value pairs in ascending key order and whether another row exists.
        """
        if not self.inited:
            await self.initialize()
        # Fetch bytes so measuring a large value does not require re-encoding it.
        query = (
            "SELECT key, CAST(value AS BLOB) FROM preferences "
            "WHERE scope = ? AND scope_id = ?"
        )
        params = [scope, scope_id]
        if after is not None:
            query += " AND key > ?"
            params.append(after)
        query += " ORDER BY key LIMIT ?"

        def read_page() -> tuple[list[tuple[str, T.Any]], bool]:
            page = []
            size = 0
            with closing(sqlite3.connect(Path(self.db_path), timeout=30)) as conn:
                rows = conn.execute(query, (*params, _PREFERENCE_PAGE_ROWS + 1))
                for key, raw in rows:
                    size += len(json.dumps(key)) + len(raw)
                    # A single large entry must always advance the cursor.
                    if page and (
                        size > _PREFERENCE_PAGE_BYTES
                        or len(page) == _PREFERENCE_PAGE_ROWS
                    ):
                        return page, True
                    page.append((key, json.loads(raw)["val"]))
            return page, False

        return await asyncio.to_thread(read_page)

    async def remove_preference(self, scope, scope_id, key) -> None:
        """Remove a preference by scope ID and key."""
        async with self.write_transaction() as session:
            await session.execute(
                delete(Preference).where(
                    col(Preference.scope) == scope,
                    col(Preference.scope_id) == scope_id,
                    col(Preference.key) == key,
                ),
            )

    async def clear_preferences(self, scope, scope_id) -> None:
        """Clear all preferences for a specific scope ID."""
        async with self.write_transaction() as session:
            await session.execute(
                delete(Preference).where(
                    col(Preference.scope) == scope,
                    col(Preference.scope_id) == scope_id,
                ),
            )

    # ====
    # Command Configuration & Conflict Tracking
    # ====

    async def _run_in_tx(
        self,
        fn: Callable[[AsyncSession], Awaitable[TxResult]],
    ) -> TxResult:
        async with self.get_db() as session:
            session: AsyncSession
            async with session.begin():
                return await fn(session)

    @staticmethod
    def _apply_updates(model, **updates) -> None:
        for field, value in updates.items():
            if value is not None:
                setattr(model, field, value)

    @staticmethod
    def _new_command_config(
        handler_full_name: str,
        plugin_name: str,
        module_path: str,
        original_command: str,
        *,
        resolved_command: str | None = None,
        enabled: bool | None = None,
        keep_original_alias: bool | None = None,
        conflict_key: str | None = None,
        resolution_strategy: str | None = None,
        note: str | None = None,
        extra_data: dict | None = None,
        auto_managed: bool | None = None,
    ) -> CommandConfig:
        return CommandConfig(
            handler_full_name=handler_full_name,
            plugin_name=plugin_name,
            module_path=module_path,
            original_command=original_command,
            resolved_command=resolved_command,
            enabled=True if enabled is None else enabled,
            keep_original_alias=False
            if keep_original_alias is None
            else keep_original_alias,
            conflict_key=conflict_key or original_command,
            resolution_strategy=resolution_strategy,
            note=note,
            extra_data=extra_data,
            auto_managed=bool(auto_managed),
        )

    @staticmethod
    def _new_command_conflict(
        conflict_key: str,
        handler_full_name: str,
        plugin_name: str,
        *,
        status: str | None = None,
        resolution: str | None = None,
        resolved_command: str | None = None,
        note: str | None = None,
        extra_data: dict | None = None,
        auto_generated: bool | None = None,
    ) -> CommandConflict:
        return CommandConflict(
            conflict_key=conflict_key,
            handler_full_name=handler_full_name,
            plugin_name=plugin_name,
            status=status or "pending",
            resolution=resolution,
            resolved_command=resolved_command,
            note=note,
            extra_data=extra_data,
            auto_generated=bool(auto_generated),
        )

    async def get_command_configs(self) -> list[CommandConfig]:
        async with self.get_db() as session:
            session: AsyncSession
            result = await session.execute(select(CommandConfig))
            return list(result.scalars().all())

    async def get_command_config(
        self,
        handler_full_name: str,
    ) -> CommandConfig | None:
        async with self.get_db() as session:
            session: AsyncSession
            return await session.get(CommandConfig, handler_full_name)

    async def upsert_command_config(
        self,
        handler_full_name: str,
        plugin_name: str,
        module_path: str,
        original_command: str,
        *,
        resolved_command: str | None = None,
        enabled: bool | None = None,
        keep_original_alias: bool | None = None,
        conflict_key: str | None = None,
        resolution_strategy: str | None = None,
        note: str | None = None,
        extra_data: dict | None = None,
        auto_managed: bool | None = None,
    ) -> CommandConfig:
        async def _op(session: AsyncSession) -> CommandConfig:
            config = await session.get(CommandConfig, handler_full_name)
            if not config:
                config = self._new_command_config(
                    handler_full_name,
                    plugin_name,
                    module_path,
                    original_command,
                    resolved_command=resolved_command,
                    enabled=enabled,
                    keep_original_alias=keep_original_alias,
                    conflict_key=conflict_key,
                    resolution_strategy=resolution_strategy,
                    note=note,
                    extra_data=extra_data,
                    auto_managed=auto_managed,
                )
                session.add(config)
            else:
                self._apply_updates(
                    config,
                    plugin_name=plugin_name,
                    module_path=module_path,
                    original_command=original_command,
                    resolved_command=resolved_command,
                    enabled=enabled,
                    keep_original_alias=keep_original_alias,
                    conflict_key=conflict_key,
                    resolution_strategy=resolution_strategy,
                    note=note,
                    extra_data=extra_data,
                    auto_managed=auto_managed,
                )
            await session.flush()
            await session.refresh(config)
            return config

        return await self._run_in_tx(_op)

    async def delete_command_config(self, handler_full_name: str) -> None:
        await self.delete_command_configs([handler_full_name])

    async def delete_command_configs(self, handler_full_names: list[str]) -> None:
        if not handler_full_names:
            return

        async def _op(session: AsyncSession) -> None:
            await session.execute(
                delete(CommandConfig).where(
                    col(CommandConfig.handler_full_name).in_(handler_full_names),
                ),
            )

        await self._run_in_tx(_op)

    async def list_command_conflicts(
        self,
        status: str | None = None,
    ) -> list[CommandConflict]:
        async with self.get_db() as session:
            session: AsyncSession
            query = select(CommandConflict)
            if status:
                query = query.where(CommandConflict.status == status)
            result = await session.execute(query)
            return list(result.scalars().all())

    async def upsert_command_conflict(
        self,
        conflict_key: str,
        handler_full_name: str,
        plugin_name: str,
        *,
        status: str | None = None,
        resolution: str | None = None,
        resolved_command: str | None = None,
        note: str | None = None,
        extra_data: dict | None = None,
        auto_generated: bool | None = None,
    ) -> CommandConflict:
        async def _op(session: AsyncSession) -> CommandConflict:
            result = await session.execute(
                select(CommandConflict).where(
                    CommandConflict.conflict_key == conflict_key,
                    CommandConflict.handler_full_name == handler_full_name,
                ),
            )
            record = result.scalar_one_or_none()
            if not record:
                record = self._new_command_conflict(
                    conflict_key,
                    handler_full_name,
                    plugin_name,
                    status=status,
                    resolution=resolution,
                    resolved_command=resolved_command,
                    note=note,
                    extra_data=extra_data,
                    auto_generated=auto_generated,
                )
                session.add(record)
            else:
                self._apply_updates(
                    record,
                    plugin_name=plugin_name,
                    status=status,
                    resolution=resolution,
                    resolved_command=resolved_command,
                    note=note,
                    extra_data=extra_data,
                    auto_generated=auto_generated,
                )
            await session.flush()
            await session.refresh(record)
            return record

        return await self._run_in_tx(_op)

    async def delete_command_conflicts(self, ids: list[int]) -> None:
        if not ids:
            return

        async def _op(session: AsyncSession) -> None:
            await session.execute(
                delete(CommandConflict).where(col(CommandConflict.id).in_(ids)),
            )

        await self._run_in_tx(_op)

    # ====
    # Deprecated Methods
    # ====

    @deprecated(version="4.0.0", reason="Use get_platform_stats instead")
    def get_base_stats(self, offset_sec=86400):
        """Get base statistics within the specified offset in seconds."""

        async def _inner():
            async with self.get_db() as session:
                session: AsyncSession
                now = datetime.now()
                start_time = now - timedelta(seconds=offset_sec)
                result = await session.execute(
                    select(PlatformStat).where(PlatformStat.timestamp >= start_time),
                )
                all_datas = result.scalars().all()
                deprecated_stats = DeprecatedStats()
                for data in all_datas:
                    deprecated_stats.platform.append(
                        DeprecatedPlatformStat(
                            name=data.platform_id,
                            count=data.count,
                            timestamp=int(data.timestamp.timestamp()),
                        ),
                    )
                return deprecated_stats

        result = None

        def runner() -> None:
            nonlocal result
            result = asyncio.run(_inner())

        t = threading.Thread(target=runner)
        t.start()
        t.join()
        return result

    @deprecated(version="4.0.0", reason="Use get_platform_stats instead")
    def get_total_message_count(self):
        """Get the total message count from platform statistics."""

        async def _inner():
            async with self.get_db() as session:
                session: AsyncSession
                result = await session.execute(
                    select(func.sum(PlatformStat.count)).select_from(PlatformStat),
                )
                total_count = result.scalar_one_or_none()
                return total_count if total_count is not None else 0

        result = None

        def runner() -> None:
            nonlocal result
            result = asyncio.run(_inner())

        t = threading.Thread(target=runner)
        t.start()
        t.join()
        return result

    @deprecated(version="4.0.0", reason="Use get_platform_stats instead")
    def get_grouped_base_stats(self, offset_sec=86400):
        # group by platform_id
        async def _inner():
            async with self.get_db() as session:
                session: AsyncSession
                now = datetime.now()
                start_time = now - timedelta(seconds=offset_sec)
                result = await session.execute(
                    select(PlatformStat.platform_id, func.sum(PlatformStat.count))
                    .where(PlatformStat.timestamp >= start_time)
                    .group_by(PlatformStat.platform_id),
                )
                grouped_stats = result.all()
                deprecated_stats = DeprecatedStats()
                for platform_id, count in grouped_stats:
                    deprecated_stats.platform.append(
                        DeprecatedPlatformStat(
                            name=platform_id,
                            count=count,
                            timestamp=int(start_time.timestamp()),
                        ),
                    )
                return deprecated_stats

        result = None

        def runner() -> None:
            nonlocal result
            result = asyncio.run(_inner())

        t = threading.Thread(target=runner)
        t.start()
        t.join()
        return result

    # ====
    # Platform Session Management
    # ====

    async def create_platform_session(
        self,
        creator: str,
        platform_id: str = "webchat",
        session_id: str | None = None,
        display_name: str | None = None,
        is_group: int = 0,
    ) -> PlatformSession:
        """Create a new Platform session."""
        kwargs = {}
        if session_id:
            kwargs["session_id"] = session_id

        async with self.write_transaction() as session:
            new_session = PlatformSession(
                creator=creator,
                platform_id=platform_id,
                display_name=display_name,
                is_group=is_group,
                **kwargs,
            )
            session.add(new_session)
            await session.flush()
            await session.refresh(new_session)
            return new_session

    async def get_platform_session_by_id(
        self, session_id: str
    ) -> PlatformSession | None:
        """Get a Platform session by its ID."""
        async with self.get_db() as session:
            session: AsyncSession
            query = select(PlatformSession).where(
                PlatformSession.session_id == session_id,
            )
            result = await session.execute(query)
            return result.scalar_one_or_none()

    async def get_platform_sessions_by_ids(
        self, session_ids: list[str]
    ) -> list[PlatformSession]:
        """Get platform sessions by IDs."""
        if not session_ids:
            return []

        async with self.get_db() as session:
            session: AsyncSession
            query = select(PlatformSession).where(
                col(PlatformSession.session_id).in_(session_ids)
            )
            result = await session.execute(query)
            return list(result.scalars().all())

    async def get_platform_sessions_by_creator(
        self,
        creator: str,
        platform_id: str | None = None,
        page: int = 1,
        page_size: int = 20,
    ) -> list[dict]:
        """Get all Platform sessions for a specific creator (username) and optionally platform.

        Returns a list of dicts containing session info and project info (if session belongs to a project).
        """
        (
            sessions_with_projects,
            _,
        ) = await self.get_platform_sessions_by_creator_paginated(
            creator=creator,
            platform_id=platform_id,
            page=page,
            page_size=page_size,
            exclude_project_sessions=False,
        )
        return sessions_with_projects

    @staticmethod
    def _build_platform_sessions_query(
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

    @staticmethod
    def _rows_to_session_dicts(rows: T.Sequence[Row[tuple]]) -> list[dict]:
        sessions_with_projects = []
        for row in rows:
            platform_session = row[0]
            project_id = row[1]
            project_title = row[2]
            project_emoji = row[3]

            session_dict = {
                "session": platform_session,
                "project_id": project_id,
                "project_title": project_title,
                "project_emoji": project_emoji,
            }
            sessions_with_projects.append(session_dict)

        return sessions_with_projects

    async def get_platform_sessions_by_creator_paginated(
        self,
        creator: str,
        platform_id: str | None = None,
        page: int = 1,
        page_size: int = 20,
        exclude_project_sessions: bool = False,
    ) -> tuple[list[dict], int]:
        """Get paginated Platform sessions for a creator with total count."""
        async with self.get_db() as session:
            session: AsyncSession
            offset = (page - 1) * page_size

            base_query = self._build_platform_sessions_query(
                creator=creator,
                platform_id=platform_id,
                exclude_project_sessions=exclude_project_sessions,
            )

            total_result = await session.execute(
                select(func.count()).select_from(base_query.subquery())
            )
            total = int(total_result.scalar_one() or 0)

            result_query = (
                base_query.order_by(
                    desc(PlatformSession.updated_at), desc(PlatformSession.session_id)
                )
                .offset(offset)
                .limit(page_size)
            )
            result = await session.execute(result_query)

            sessions_with_projects = self._rows_to_session_dicts(result.all())
            return sessions_with_projects, total

    async def update_platform_session(
        self,
        session_id: str,
        display_name: str | None = None,
    ) -> None:
        """Update a Platform session's updated_at timestamp and optionally display_name."""
        async with self.write_transaction() as session:
            values: dict[str, T.Any] = {"updated_at": datetime.now(UTC)}
            if display_name is not None:
                values["display_name"] = display_name

            await session.execute(
                update(PlatformSession)
                .where(col(PlatformSession.session_id) == session_id)
                .values(**values),
            )

    async def delete_platform_session(self, session_id: str) -> None:
        """Delete a Platform session by its ID."""
        async with self.get_db() as session:
            session: AsyncSession
            async with session.begin():
                await session.execute(
                    delete(PlatformSession).where(
                        col(PlatformSession.session_id) == session_id,
                    ),
                )

    # ====
    # UMO Alias Management
    # ====

    async def upsert_umo_alias(
        self,
        umo: str,
        creator_sender_id: str,
        auto_name: str | None,
        user_alias: str | None,
    ) -> UmoAlias:
        """Create or replace user-controlled alias metadata for a UMO.

        Args:
            umo: Unified message origin to name.
            creator_sender_id: Sender responsible for the manual alias update.
            auto_name: Latest name discovered from platform metadata.
            user_alias: User-controlled display alias.

        Returns:
            Persisted UMO alias record.
        """
        now = datetime.now(UTC)
        statement = sqlite_insert(UmoAlias).values(
            umo=umo,
            creator_sender_id=creator_sender_id,
            auto_name=auto_name,
            user_alias=user_alias,
            created_at=now,
            updated_at=now,
        )
        statement = statement.on_conflict_do_update(
            index_elements=[UmoAlias.umo],
            set_={
                "creator_sender_id": statement.excluded.creator_sender_id,
                "auto_name": statement.excluded.auto_name,
                "user_alias": statement.excluded.user_alias,
                "updated_at": now,
            },
        )
        async with self.write_transaction() as session:
            await session.execute(statement)
            result = await session.execute(
                select(UmoAlias).where(col(UmoAlias.umo) == umo)
            )
            return result.scalar_one()

    async def upsert_umo_auto_name(
        self,
        umo: str,
        creator_sender_id: str,
        auto_name: str,
    ) -> None:
        """Persist an automatic UMO name without changing its manual alias.

        Args:
            umo: Unified message origin to name.
            creator_sender_id: Sender that first caused the UMO to be recorded.
            auto_name: Name discovered from the inbound platform message.
        """
        now = datetime.now(UTC)
        statement = sqlite_insert(UmoAlias).values(
            umo=umo,
            creator_sender_id=creator_sender_id,
            auto_name=auto_name,
            user_alias=None,
            created_at=now,
            updated_at=now,
        )
        statement = statement.on_conflict_do_update(
            index_elements=[UmoAlias.umo],
            set_={
                "auto_name": statement.excluded.auto_name,
                "updated_at": now,
            },
            where=col(UmoAlias.auto_name).is_distinct_from(
                statement.excluded.auto_name
            ),
        )
        async with self.write_transaction() as session:
            await session.execute(statement)

    async def get_umo_alias(self, umo: str) -> UmoAlias | None:
        """Get alias metadata for one UMO."""
        async with self.get_db() as session:
            session: AsyncSession
            result = await session.execute(
                select(UmoAlias).where(col(UmoAlias.umo) == umo)
            )
            return result.scalar_one_or_none()

    async def get_umo_aliases(self, umos: list[str] | None = None) -> list[UmoAlias]:
        """Get alias metadata, optionally restricted to a UMO list."""
        if umos is not None and not umos:
            return []

        async with self.get_db() as session:
            session: AsyncSession
            query = select(UmoAlias)
            if umos is not None:
                query = query.where(col(UmoAlias.umo).in_(umos))
            result = await session.execute(query)
            return list(result.scalars().all())

    # ====
    # UMO Sender Management
    # ====

    async def upsert_umo_sender(
        self, umo: str, sender_id: str, sender_name: str
    ) -> None:
        """Insert a sender or update a changed, nonempty name.

        Args:
            umo: Unified message origin containing the sender.
            sender_id: Sender identifier reported by the platform.
            sender_name: Latest display name, or an empty string if unavailable.
        """
        if not sender_id:
            return
        now = datetime.now(UTC)
        statement = sqlite_insert(UmoSender).values(
            umo=umo,
            sender_id=sender_id,
            sender_name=sender_name,
            created_at=now,
            updated_at=now,
        )
        statement = statement.on_conflict_do_update(
            index_elements=[UmoSender.umo, UmoSender.sender_id],
            set_={"sender_name": statement.excluded.sender_name, "updated_at": now},
            where=(statement.excluded.sender_name != "")
            & col(UmoSender.sender_name).is_distinct_from(
                statement.excluded.sender_name
            ),
        )
        async with self.write_transaction() as session:
            await session.execute(statement)

    async def get_umo_senders(
        self,
        search: str = "",
        limit: int = 50,
        sender_ids: list[str] | None = None,
        offset: int = 0,
    ) -> list[tuple[UmoSender, UmoAlias | None]]:
        """Search sender metadata joined to session aliases.

        Args:
            search: Literal substring matched against sender and session metadata.
            limit: Maximum number of results to return.
            sender_ids: Resolve the latest record per exact sender ID when provided.
            offset: Number of deduplicated results to skip.

        Returns:
            The latest matching sender and optional alias per platform and sender
            ID, most recently updated first. Exact ID resolution returns one
            record per ID instead.
        """
        query = select(UmoSender, UmoAlias).outerjoin(
            UmoAlias, col(UmoSender.umo) == col(UmoAlias.umo)
        )
        if sender_ids is not None:
            if not sender_ids:
                return []
            query = query.where(col(UmoSender.sender_id).in_(sender_ids))
        if search:
            query = query.where(
                or_(
                    *(
                        column.icontains(search, autoescape=True)
                        for column in (
                            col(UmoSender.sender_id),
                            col(UmoSender.sender_name),
                            col(UmoSender.umo),
                            col(UmoAlias.auto_name),
                            col(UmoAlias.user_alias),
                        )
                    )
                )
            )
        # Derive the instance ID from UMO; deduplicate before limiting results.
        platform_id = func.substr(
            UmoSender.umo, 1, func.instr(col(UmoSender.umo) + ":", ":") - 1
        )
        ranked = query.with_only_columns(
            col(UmoSender.id),
            func.row_number()
            .over(
                partition_by=(
                    [UmoSender.sender_id]
                    if sender_ids is not None
                    else [platform_id, UmoSender.sender_id]
                ),
                order_by=(col(UmoSender.updated_at).desc(), col(UmoSender.id).desc()),
            )
            .label("rank"),
        ).subquery()
        query = query.where(
            col(UmoSender.id).in_(select(ranked.c.id).where(ranked.c.rank == 1))
        )
        query = (
            query.order_by(col(UmoSender.updated_at).desc(), col(UmoSender.id).desc())
            .offset(offset)
            .limit(limit)
        )
        async with self.get_db() as session:
            result = await session.execute(query)
            return [(sender, alias) for sender, alias in result.all()]

    # ====
    # ChatUI Project Management
    # ====

    async def create_chatui_project(
        self,
        creator: str,
        title: str,
        emoji: str | None = "📁",
        description: str | None = None,
        workspace_type: str = "session",
        workspace_path: str | None = None,
    ) -> ChatUIProject:
        """Create a new ChatUI project."""
        async with self.get_db() as session:
            session: AsyncSession
            async with session.begin():
                project = ChatUIProject(
                    creator=creator,
                    title=title,
                    emoji=emoji,
                    description=description,
                    workspace_type=workspace_type,
                    workspace_path=workspace_path,
                )
                session.add(project)
                await session.flush()
                await session.refresh(project)
                return project

    async def get_chatui_project_by_id(self, project_id: str) -> ChatUIProject | None:
        """Get a ChatUI project by its ID."""
        async with self.get_db() as session:
            session: AsyncSession
            result = await session.execute(
                select(ChatUIProject).where(
                    col(ChatUIProject.project_id) == project_id,
                ),
            )
            return result.scalar_one_or_none()

    async def get_chatui_projects_by_creator(
        self,
        creator: str,
        page: int = 1,
        page_size: int = 100,
    ) -> list[ChatUIProject]:
        """Get all ChatUI projects for a specific creator."""
        async with self.get_db() as session:
            session: AsyncSession
            offset = (page - 1) * page_size
            result = await session.execute(
                select(ChatUIProject)
                .where(col(ChatUIProject.creator) == creator)
                .order_by(desc(ChatUIProject.updated_at))
                .limit(page_size)
                .offset(offset),
            )
            return list(result.scalars().all())

    async def update_chatui_project(
        self,
        project_id: str,
        title: str | None = None,
        emoji: str | None = None,
        description: str | None = None,
        workspace_type: str | None = None,
        workspace_path: str | None = None,
    ) -> None:
        """Update a ChatUI project."""
        async with self.get_db() as session:
            session: AsyncSession
            async with session.begin():
                values: dict[str, T.Any] = {"updated_at": datetime.now(UTC)}
                if title is not None:
                    values["title"] = title
                if emoji is not None:
                    values["emoji"] = emoji
                if description is not None:
                    values["description"] = description
                if workspace_type is not None:
                    values["workspace_type"] = workspace_type
                    values["workspace_path"] = workspace_path

                await session.execute(
                    update(ChatUIProject)
                    .where(col(ChatUIProject.project_id) == project_id)
                    .values(**values),
                )

    async def delete_chatui_project(self, project_id: str) -> None:
        """Delete a ChatUI project by its ID."""
        async with self.get_db() as session:
            session: AsyncSession
            async with session.begin():
                # First remove all session relations
                await session.execute(
                    delete(SessionProjectRelation).where(
                        col(SessionProjectRelation.project_id) == project_id,
                    ),
                )
                # Then delete the project
                await session.execute(
                    delete(ChatUIProject).where(
                        col(ChatUIProject.project_id) == project_id,
                    ),
                )

    async def add_session_to_project(
        self,
        session_id: str,
        project_id: str,
    ) -> SessionProjectRelation:
        """Add a session to a project."""
        async with self.get_db() as session:
            session: AsyncSession
            async with session.begin():
                # First remove existing relation if any
                await session.execute(
                    delete(SessionProjectRelation).where(
                        col(SessionProjectRelation.session_id) == session_id,
                    ),
                )
                # Then create new relation
                relation = SessionProjectRelation(
                    session_id=session_id,
                    project_id=project_id,
                )
                session.add(relation)
                await session.flush()
                await session.refresh(relation)
                return relation

    async def remove_session_from_project(self, session_id: str) -> None:
        """Remove a session from its project."""
        async with self.get_db() as session:
            session: AsyncSession
            async with session.begin():
                await session.execute(
                    delete(SessionProjectRelation).where(
                        col(SessionProjectRelation.session_id) == session_id,
                    ),
                )

    async def get_project_sessions(
        self,
        project_id: str,
        page: int = 1,
        page_size: int = 100,
    ) -> list[PlatformSession]:
        """Get all sessions in a project."""
        sessions, _ = await self.get_project_sessions_paginated(
            project_id, page=page, page_size=page_size
        )
        return sessions

    async def get_project_sessions_paginated(
        self,
        project_id: str,
        page: int = 1,
        page_size: int = 100,
    ) -> tuple[list[PlatformSession], int]:
        """Get a page of project sessions and its total count.

        Args:
            project_id: Project whose sessions should be listed.
            page: One-based page number.
            page_size: Maximum number of sessions to return.

        Returns:
            The requested sessions and total number of sessions in the project.
        """
        async with self.get_db() as session:
            session: AsyncSession
            offset = (page - 1) * page_size
            base_query = (
                select(PlatformSession)
                .join(
                    SessionProjectRelation,
                    col(PlatformSession.session_id)
                    == col(SessionProjectRelation.session_id),
                )
                .where(col(SessionProjectRelation.project_id) == project_id)
            )
            total_result = await session.execute(
                select(func.count()).select_from(base_query.subquery())
            )
            total = int(total_result.scalar_one() or 0)
            result = await session.execute(
                base_query.order_by(
                    desc(PlatformSession.updated_at), desc(PlatformSession.session_id)
                )
                .limit(page_size)
                .offset(offset),
            )
            return list(result.scalars().all()), total

    async def get_project_by_session(
        self, session_id: str, creator: str
    ) -> ChatUIProject | None:
        """Get the project that a session belongs to."""
        async with self.get_db() as session:
            session: AsyncSession
            result = await session.execute(
                select(ChatUIProject)
                .join(
                    SessionProjectRelation,
                    col(ChatUIProject.project_id)
                    == col(SessionProjectRelation.project_id),
                )
                .where(
                    col(SessionProjectRelation.session_id) == session_id,
                    col(ChatUIProject.creator) == creator,
                ),
            )
            return result.scalar_one_or_none()

    # ====
    # Cron Job Management
    # ====

    async def create_cron_job(
        self,
        name: str,
        job_type: str,
        cron_expression: str | None,
        *,
        interval_seconds: int | None = None,
        interval_anchor_at: datetime | None = None,
        timezone: str | None = None,
        payload: dict | None = None,
        description: str | None = None,
        enabled: bool = True,
        persistent: bool = True,
        run_once: bool = False,
        status: str | None = None,
        job_id: str | None = None,
    ) -> CronJob:
        async with self.write_transaction() as session:
            job = CronJob(
                name=name,
                job_type=job_type,
                cron_expression=cron_expression,
                interval_seconds=interval_seconds,
                interval_anchor_at=interval_anchor_at,
                timezone=timezone,
                payload=payload or {},
                description=description,
                enabled=enabled,
                persistent=persistent,
                run_once=run_once,
                status=status or "scheduled",
            )
            if job_id:
                job.job_id = job_id
            session.add(job)
            await session.flush()
            await session.refresh(job)
            return job

    async def update_cron_job(
        self,
        job_id: str,
        *,
        name: str | None | object = CRON_FIELD_NOT_SET,
        cron_expression: str | None | object = CRON_FIELD_NOT_SET,
        interval_seconds: int | None | object = CRON_FIELD_NOT_SET,
        interval_anchor_at: datetime | None | object = CRON_FIELD_NOT_SET,
        timezone: str | None | object = CRON_FIELD_NOT_SET,
        payload: dict | None | object = CRON_FIELD_NOT_SET,
        description: str | None | object = CRON_FIELD_NOT_SET,
        enabled: bool | None | object = CRON_FIELD_NOT_SET,
        persistent: bool | None | object = CRON_FIELD_NOT_SET,
        run_once: bool | None | object = CRON_FIELD_NOT_SET,
        status: str | None | object = CRON_FIELD_NOT_SET,
        next_run_time: datetime | None | object = CRON_FIELD_NOT_SET,
        last_run_at: datetime | None | object = CRON_FIELD_NOT_SET,
        last_error: str | None | object = CRON_FIELD_NOT_SET,
    ) -> CronJob | None:
        async with self.write_transaction() as session:
            updates: dict = {}
            for key, val in {
                "name": name,
                "cron_expression": cron_expression,
                "interval_seconds": interval_seconds,
                "interval_anchor_at": interval_anchor_at,
                "timezone": timezone,
                "payload": payload,
                "description": description,
                "enabled": enabled,
                "persistent": persistent,
                "run_once": run_once,
                "status": status,
                "next_run_time": next_run_time,
                "last_run_at": last_run_at,
                "last_error": last_error,
            }.items():
                if val is CRON_FIELD_NOT_SET:
                    continue
                updates[key] = val

            stmt = (
                update(CronJob)
                .where(col(CronJob.job_id) == job_id)
                .values(**updates)
                .execution_options(synchronize_session="fetch")
            )
            await session.execute(stmt)
            result = await session.execute(
                select(CronJob).where(col(CronJob.job_id) == job_id)
            )
            return result.scalar_one_or_none()

    async def delete_cron_job(self, job_id: str) -> None:
        async with self.write_transaction() as session:
            await session.execute(delete(CronJob).where(col(CronJob.job_id) == job_id))

    async def get_cron_job(self, job_id: str) -> CronJob | None:
        async with self.get_db() as session:
            session: AsyncSession
            result = await session.execute(
                select(CronJob).where(col(CronJob.job_id) == job_id)
            )
            return result.scalar_one_or_none()

    async def list_cron_jobs(self, job_type: str | None = None) -> list[CronJob]:
        async with self.get_db() as session:
            session: AsyncSession
            query = select(CronJob)
            if job_type:
                query = query.where(col(CronJob.job_type) == job_type)
            query = query.order_by(desc(CronJob.created_at))
            result = await session.execute(query)
            return list(result.scalars().all())
