"""Storage contract and SQLAlchemy session management."""

import asyncio
import threading
from collections.abc import AsyncIterator
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from functools import cached_property
from typing import Protocol, runtime_checkable

from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from .chat_usage_writer import ChatUsageWriter
from .conversation import ConversationStore
from .uow import UnitOfWork


@runtime_checkable
class Database(Protocol):
    """Database access required by application services."""

    def read(
        self, *, consistent_read: bool = False
    ) -> AbstractAsyncContextManager[UnitOfWork]:
        """Open a read scope, optionally with a consistent multi-query snapshot."""
        ...

    def write(self) -> AbstractAsyncContextManager[UnitOfWork]:
        """Commit on successful exit and roll back on failure or cancellation."""
        ...


class SQLAlchemyDatabase:
    """Open short-lived sessions and manage the shared engine lazily."""

    DATABASE_URL = ""

    def __init__(self) -> None:
        self.inited = False
        self._initialize_lock = asyncio.Lock()
        self._engine: AsyncEngine | None = None
        self._engine_lock = threading.Lock()
        self.conversation_store = ConversationStore(self)
        self.chat_usage_writer = ChatUsageWriter(self)

    @property
    def engine(self) -> AsyncEngine:
        """Create one engine on first use, after the host selects its data root."""
        if self._engine is None:
            with self._engine_lock:
                if self._engine is None:
                    self._engine = self._create_engine()
        return self._engine

    def _create_engine(self) -> AsyncEngine:
        return create_async_engine(self.DATABASE_URL)

    @cached_property
    def AsyncSessionLocal(self) -> async_sessionmaker[AsyncSession]:
        """Bind the session factory to the same engine as schema initialization."""
        return async_sessionmaker(
            self.engine,
            class_=AsyncSession,
            expire_on_commit=False,
            close_resets_only=False,
        )

    async def initialize(self) -> None:
        """Initialize the database before serving requests."""

    async def _ensure_initialized(self) -> None:
        # Concurrent first reads and writes must share a single migration.
        if self.inited:
            return
        async with self._initialize_lock:
            if not self.inited:
                await self.initialize()
                self.inited = True

    @asynccontextmanager
    async def get_db(
        self, *, consistent_read: bool = False
    ) -> AsyncIterator[AsyncSession]:
        """Get a session, optionally preserving a multi-query read view.

        Args:
            consistent_read: Keep metadata, baseline and events in one database
                snapshot while concurrent writers may reclaim old payloads.

        Yields:
            A session whose uncommitted transaction is rolled back on exit.
        """
        await self._ensure_initialized()
        async with self.AsyncSessionLocal() as session:
            if consistent_read:
                await session.execute(text("BEGIN"))
            yield session

    @asynccontextmanager
    async def write_transaction(self) -> AsyncIterator[AsyncSession]:
        """Open a transaction for database mutations.

        Yields:
            A native session committed on successful exit and rolled back on failure.
        """
        async with self.get_db() as session, session.begin():
            yield session

    @asynccontextmanager
    async def read(self, *, consistent_read: bool = False) -> AsyncIterator[UnitOfWork]:
        """Open repositories for reads without reserving a writer.

        Args:
            consistent_read: Keep all queries in one database snapshot.

        Yields:
            Repositories scoped to this session. Changes are never committed.
        """
        async with self.get_db(consistent_read=consistent_read) as session:
            yield UnitOfWork(session)

    @asynccontextmanager
    async def write(self) -> AsyncIterator[UnitOfWork]:
        """Run a group of changes in the backend's write transaction.

        Yields:
            Repositories sharing one commit or rollback on context exit.
        """
        async with self.write_transaction() as session:
            yield UnitOfWork(session)
