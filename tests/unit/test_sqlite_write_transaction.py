"""Regression tests for SQLite write serialization and bounded lock retries."""

import asyncio
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from sqlalchemy import event, text
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.exc import TimeoutError as SQLAlchemyTimeoutError
from sqlalchemy.orm import Session
from sqlmodel import select

from astrbot.core.agent.conversation_events import ConversationEventWriter
from astrbot.core.db import sqlite
from astrbot.core.db.po import ConversationEvent, PlatformMessageHistory, PlatformStat
from astrbot.core.exceptions import ConversationPersistenceError

pytestmark = pytest.mark.asyncio


class _ObservedLock(asyncio.Lock):
    def __init__(self):
        super().__init__()
        self.waiters: asyncio.Queue[None] = asyncio.Queue()

    async def acquire(self):
        if self.locked():
            self.waiters.put_nowait(None)
        return await super().acquire()


async def test_local_writers_serialize_and_allow_concurrent_reads(database):
    store = database.conversation_store
    conv = await store.create(umo="owner", platform_id="bot")
    writer = ConversationEventWriter(store, await store.read(conv.conversation_id))
    lock = database._write_lock = _ObservedLock()
    engine = database.engine.sync_engine

    @event.listens_for(engine, "handle_error")
    def reject_contention(context):
        code = getattr(context.original_exception, "sqlite_errorcode", 0)
        if (code & 0xFF) in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
            pytest.fail("Local writers contended in SQLite")

    async with asyncio.timeout(10), asyncio.TaskGroup() as tasks:
        async with database.write_transaction():
            tasks.create_task(database.insert_platform_stats("bot", "test", count=7))
            tasks.create_task(
                database.insert_platform_message_history(
                    "bot", "owner", {"type": "user"}
                )
            )
            append = tasks.create_task(writer.append("plugin.test.result", {}))
            cancelled = asyncio.create_task(database.insert_platform_stats("bot", "x"))
            for _ in range(4):
                await lock.waiters.get()
            assert engine.pool.checkedout() == 1
            cancelled.cancel()
            with pytest.raises(asyncio.CancelledError):
                await cancelled
            assert lock.locked()
            for consistent in (False, True):
                async with database.get_db(consistent_read=consistent) as s:
                    assert await s.scalar(select(PlatformStat)) is None

    async with database.get_db() as s:
        assert (await s.scalars(select(PlatformStat))).one().count == 7
        assert (
            await s.scalars(select(PlatformMessageHistory))
        ).one().user_id == "owner"
        assert (
            await s.scalars(
                select(ConversationEvent).where(
                    ConversationEvent.event_id == append.result().event_id
                )
            )
        ).one().type == "plugin.test.result"


async def test_external_busy_retries_and_times_out_cleanly(database, monkeypatch):
    store = database.conversation_store
    conv = await store.create(umo="owner", platform_id="bot")
    writer = ConversationEventWriter(store, await store.read(conv.conversation_id))
    engine = database.engine.sync_engine
    busy = []

    with closing(sqlite3.connect(Path(database.db_path), timeout=0)) as blocker:
        blocker.execute("BEGIN IMMEDIATE")

        @event.listens_for(engine, "handle_error")
        def on_error(context):
            if context.statement == "BEGIN IMMEDIATE":
                busy.append(context.original_exception.sqlite_errorcode)
                blocker.rollback()

        async with asyncio.timeout(10):
            await database.insert_platform_stats("bot", "test", count=7)
            blocker.execute("BEGIN IMMEDIATE")
            acked = await writer.append("plugin.test.result", {}, event_id="busy-ack")
            event.remove(engine, "handle_error", on_error)
            assert busy == [sqlite3.SQLITE_BUSY, sqlite3.SQLITE_BUSY]
            assert acked.event_id == "busy-ack"

            blocker.execute("BEGIN IMMEDIATE")
            monkeypatch.setattr(sqlite, "SQLITE_WRITE_TIMEOUT", 0.2)
            with pytest.raises(SQLAlchemyTimeoutError) as timeout:
                async with database.write_transaction():
                    pytest.fail("Write body ran without a reservation")
            assert isinstance(timeout.value.__cause__, OperationalError)
            assert (
                getattr(timeout.value.__cause__.orig, "sqlite_errorcode")
                == sqlite3.SQLITE_BUSY
            )
            with pytest.raises(ConversationPersistenceError) as failure:
                await writer.append("plugin.test.result", {})
            assert isinstance(failure.value.__cause__, SQLAlchemyTimeoutError)
            assert not database._write_lock.locked()
            assert engine.pool.checkedout() == 0
            blocker.rollback()

    async with database.get_db() as s:
        assert await s.scalar(text("PRAGMA busy_timeout")) == 30_000
        assert (await s.scalars(select(PlatformStat))).one().count == 7


@pytest.mark.parametrize("failure", ["deferred_constraint", "after_commit"])
async def test_commit_failure_does_not_replay_transaction(database, failure):
    if failure == "deferred_constraint":
        with pytest.raises(IntegrityError, match="FOREIGN KEY"):
            async with database.write_transaction() as s:
                await s.execute(text("PRAGMA defer_foreign_keys=ON"))
                s.add(ConversationEvent(conversation_ref=999, seq=1, type="test"))
                await s.flush()
        await database.insert_platform_stats("bot", "test")
    else:

        def fail_after_commit(_session):
            err = sqlite3.OperationalError("Lost commit acknowledgement")
            err.sqlite_errorcode = sqlite3.SQLITE_BUSY
            raise OperationalError("COMMIT", None, err)

        event.listen(Session, "after_commit", fail_after_commit, once=True)
        try:
            with pytest.raises(OperationalError, match="Lost commit acknowledgement"):
                await database.insert_platform_stats("bot", "test")
        finally:
            event.remove(Session, "after_commit", fail_after_commit)

    async with database.get_db() as s:
        assert (await s.scalars(select(PlatformStat))).one().count == 1
