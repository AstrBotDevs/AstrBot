"""Regression tests for SQLite lock contention during concurrent writes."""

import asyncio
import sqlite3
from pathlib import Path

import pytest
from sqlalchemy import event

from astrbot.core.agent.conversation_events import ConversationEventWriter
from astrbot.core.db.sqlite import SQLiteDatabase


def _disable_busy_timeout(db: SQLiteDatabase) -> None:
    @event.listens_for(db.engine.sync_engine, "connect")
    def _set_busy_timeout_zero(connection, _record):
        cursor = connection.cursor()
        try:
            cursor.execute("PRAGMA busy_timeout=0")
        finally:
            cursor.close()


@pytest.mark.asyncio
async def test_transient_sqlite_lock_recovers_conversation_event_ack(
    tmp_path: Path,
) -> None:
    """A brief foreign writer must not fail conversation event acknowledgement."""
    db = SQLiteDatabase(str(tmp_path / "conversation.db"))
    await db.initialize()
    try:
        conv = await db.create_conversation("umo", "p")
        store = db.conversation_store
        writer = ConversationEventWriter(store, await store.read(conv.conversation_id))
        _disable_busy_timeout(db)
        await db.engine.dispose()

        blocker = sqlite3.connect(db.db_path)
        try:
            blocker.execute("BEGIN IMMEDIATE")
            pending = asyncio.create_task(
                writer.append(
                    "plugin.test.result",
                    {"value": 1},
                    event_id="locked-event",
                )
            )
            await asyncio.sleep(0.1)
            blocker.rollback()
            acknowledged = await pending
        finally:
            blocker.close()

        assert acknowledged.event_id == "locked-event"
        events = await store.events(conv.conversation_id)
        assert "locked-event" in {item.event_id for item in events}
    finally:
        await db.engine.dispose()


@pytest.mark.asyncio
async def test_transient_sqlite_lock_recovers_metrics_and_outgoing_history(
    tmp_path: Path,
) -> None:
    """Transient SQLite locks must not drop platform stats or outgoing history."""
    db = SQLiteDatabase(str(tmp_path / "siblings.db"))
    await db.initialize()
    try:
        _disable_busy_timeout(db)
        await db.engine.dispose()

        blocker = sqlite3.connect(db.db_path)
        try:
            blocker.execute("BEGIN IMMEDIATE")
            stats = asyncio.create_task(db.insert_platform_stats("bot", "onebot", 1))
            outgoing = asyncio.create_task(
                db.insert_platform_message_history(
                    "bot",
                    "group",
                    {"type": "bot", "message": [{"type": "plain", "text": "ok"}]},
                    max_messages=10,
                )
            )
            await asyncio.sleep(0.1)
            blocker.rollback()
            await stats
            record = await outgoing
        finally:
            blocker.close()

        assert record.id is not None
        assert await db.count_platform_stats() == 1
    finally:
        await db.engine.dispose()
