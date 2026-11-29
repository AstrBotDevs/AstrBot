import sqlite3

import pytest
from sqlalchemy import event

from astrbot.core.db.sqlite import SQLiteDatabase


@pytest.mark.asyncio
async def test_initialize_upgrades_legacy_columns_and_indexes(tmp_path):
    """Legacy tables gain expected forward-compatible columns, renames, and indexes."""
    db_path = tmp_path / "legacy.db"
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            """
            CREATE TABLE personas (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                persona_id VARCHAR(255) NOT NULL,
                system_prompt TEXT NOT NULL,
                begin_dialogs JSON,
                tools JSON,
                created_at DATETIME NOT NULL,
                updated_at DATETIME NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE platform_message_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                platform_id VARCHAR NOT NULL,
                user_id VARCHAR NOT NULL,
                sender_id VARCHAR,
                sender_name VARCHAR,
                content JSON NOT NULL,
                llm_checkpoint_id VARCHAR,
                created_at DATETIME NOT NULL,
                updated_at DATETIME NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE webchat_threads (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                thread_id VARCHAR(36) NOT NULL,
                creator VARCHAR NOT NULL,
                parent_session_id VARCHAR NOT NULL,
                parent_message_id INTEGER NOT NULL,
                base_checkpoint_id VARCHAR NOT NULL,
                selected_text TEXT NOT NULL,
                created_at DATETIME NOT NULL,
                updated_at DATETIME NOT NULL
            )
            """
        )
        conn.execute(
            """
            INSERT INTO platform_message_history (
                platform_id,
                user_id,
                content,
                llm_checkpoint_id,
                created_at,
                updated_at
            ) VALUES (
                'webchat',
                'user-1',
                '[]',
                'legacy-turn-1',
                '2026-01-01 00:00:00',
                '2026-01-01 00:00:00'
            )
            """
        )
        conn.execute(
            """
            INSERT INTO webchat_threads (
                thread_id,
                creator,
                parent_session_id,
                parent_message_id,
                base_checkpoint_id,
                selected_text,
                created_at,
                updated_at
            ) VALUES (
                'thread-1',
                'user-1',
                'session-1',
                1,
                'legacy-base-event-1',
                'quoted',
                '2026-01-01 00:00:00',
                '2026-01-01 00:00:00'
            )
            """
        )
        conn.commit()

    db = SQLiteDatabase(str(db_path))
    try:
        await db.initialize()
    finally:
        await db.engine.dispose()

    with sqlite3.connect(db_path) as conn:
        persona_cols = {
            row[1] for row in conn.execute("PRAGMA table_info(personas)").fetchall()
        }
        pmh_cols = {
            row[1]
            for row in conn.execute(
                "PRAGMA table_info(platform_message_history)"
            ).fetchall()
        }
        thread_cols = {
            row[1]
            for row in conn.execute("PRAGMA table_info(webchat_threads)").fetchall()
        }
        pmh_indexes = {
            row[1]
            for row in conn.execute(
                "PRAGMA index_list(platform_message_history)"
            ).fetchall()
        }
        turn_ids = [
            row[0]
            for row in conn.execute(
                "SELECT turn_id FROM platform_message_history"
            ).fetchall()
        ]
        base_event_ids = [
            row[0]
            for row in conn.execute(
                "SELECT base_event_id FROM webchat_threads"
            ).fetchall()
        ]

    assert {"folder_id", "sort_order", "skills", "custom_error_message"} <= persona_cols
    assert "llm_checkpoint_id" not in pmh_cols
    assert {"turn_id", "is_active", "context_event_id"} <= pmh_cols
    assert "base_checkpoint_id" not in thread_cols
    assert "base_event_id" in thread_cols
    assert turn_ids == ["legacy-turn-1"]
    assert base_event_ids == ["legacy-base-event-1"]
    assert {
        "ix_platform_message_history_turn_id",
        "ix_platform_message_history_context_event_id",
        "ix_platform_message_history_platform_user_id",
    } <= pmh_indexes


@pytest.mark.asyncio
async def test_initialize_queries_table_info_once_per_table(tmp_path):
    """Schema initialization inspects personas and platform_message_history once each."""
    db = SQLiteDatabase(str(tmp_path / "fresh.db"))
    statements: list[str] = []

    def record_sql(_conn, _cursor, statement, _parameters, _context, _executemany):
        statements.append(statement.strip())

    event.listen(db.engine.sync_engine, "before_cursor_execute", record_sql)
    try:
        await db.initialize()
    finally:
        event.remove(db.engine.sync_engine, "before_cursor_execute", record_sql)
        await db.engine.dispose()

    assert statements.count("PRAGMA table_info(personas)") == 1
    assert statements.count("PRAGMA table_info(platform_message_history)") == 1
