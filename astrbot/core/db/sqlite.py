import asyncio
import json
import sqlite3
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from functools import cached_property
from pathlib import Path

from sqlalchemy import event
from sqlalchemy.exc import OperationalError
from sqlalchemy.exc import TimeoutError as SQLAlchemyTimeoutError
from sqlalchemy.ext.asyncio import (
    AsyncConnection,
    AsyncEngine,
    AsyncSession,
    create_async_engine,
)
from sqlmodel import SQLModel, text

from astrbot.core.db.legacy import BaseDatabase
from astrbot.core.db.migration.migra_conversation_events import migrate_conversations
from astrbot.core.db.models import Preference
from astrbot.core.db.repositories.cron_jobs import (
    CRON_FIELD_NOT_SET as CRON_FIELD_NOT_SET,
)
from astrbot.core.utils.astrbot_path import get_astrbot_db_path

SQLITE_WRITE_TIMEOUT = 30.0
SQLITE_BUSY_TIMEOUT_MS = 30_000
WRITE_TIMEOUT_MESSAGE = "Timed out acquiring the SQLite write transaction"


class SQLiteDatabase(BaseDatabase):
    """SQLite engine, schema upgrades and serialized write transactions."""

    def __init__(self, db_path: str | None = None) -> None:
        self._db_path = db_path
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
        engine = create_async_engine(
            self.DATABASE_URL, connect_args={"timeout": SQLITE_BUSY_TIMEOUT_MS / 1000}
        )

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
    async def write_transaction(self) -> AsyncIterator[AsyncSession]:
        """Serialize writers before checking out a pooled connection.

        Yields:
            A session with the SQLite writer reservation held until commit or rollback.

        Raises:
            SQLAlchemyTimeoutError: The shared acquisition deadline expired.
        """
        await self._ensure_initialized()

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
        # Bootstrap cannot use write() until this migration has completed.
        async with self.AsyncSessionLocal.begin() as session:
            await session.execute(text("BEGIN IMMEDIATE"))
            await migrate_conversations(self.conversation_store, session=session)
        self.inited = True

    async def _ensure_persona_columns(self, conn: AsyncConnection) -> None:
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

    async def _ensure_platform_message_history_event_columns(
        self, conn: AsyncConnection
    ) -> None:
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

    async def _ensure_chatui_project_workspace_columns(
        self, conn: AsyncConnection
    ) -> None:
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
