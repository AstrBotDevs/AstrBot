import json
from datetime import datetime, timezone
from pathlib import Path

import pytest
from sqlalchemy import event, text

from astrbot.core.conversation_mgr import ConversationManager
from astrbot.core.db.po import ConversationV2, ConversationV3, PlatformSession
from astrbot.core.db.sqlite import SQLiteDatabase


async def seed_conversations(db, rows):
    """Seed current storage through its public API, plus display session fixtures.

    Args:
        db: Test database.
        rows: Legacy-shaped conversation or platform session fixtures.
    """
    for row in rows:
        if isinstance(row, ConversationV2):
            await db.create_conversation(
                user_id=row.user_id, platform_id=row.platform_id,
                content=row.content, title=row.title, persona_id=row.persona_id,
                cid=row.conversation_id, created_at=row.created_at, updated_at=row.updated_at,
            )
        else:
            async with db.get_db() as session:
                session.add(row)
                await session.commit()


@pytest.mark.asyncio
async def test_filtered_conversations_summary_skips_content_and_applies_filters(
    tmp_path: Path,
):
    db = SQLiteDatabase(str(tmp_path / "conversations.db"))
    await db.initialize()

    conversations = [
        ConversationV2(
            conversation_id="group",
            platform_id="qq",
            user_id="qq:GroupMessage:1",
            content=[{"role": "user", "content": "x" * 10_000}],
            created_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
            updated_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
        ),
        ConversationV2(
            conversation_id="friend",
            platform_id="qq",
            user_id="qq:FriendMessage:2",
            title="中文标题",
            content=[{"role": "assistant", "content": "中文正文 😀"}],
            created_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
            updated_at=datetime(2026, 1, 2, tzinfo=timezone.utc),
        ),
        ConversationV2(
            conversation_id="other",
            platform_id="telegram",
            user_id="telegram:FriendMessage:3",
            content=[{"role": "assistant", "content": "ordinary"}],
            created_at=datetime(2025, 1, 1, tzinfo=timezone.utc),
            updated_at=datetime(2025, 1, 1, tzinfo=timezone.utc),
        ),
        ConversationV2(
            conversation_id="webchat",
            platform_id="webchat",
            user_id="webchat:FriendMessage:4",
            content=[{"role": "assistant", "content": "excluded"}],
            created_at=datetime(2024, 1, 1, tzinfo=timezone.utc),
            updated_at=datetime(2024, 1, 1, tzinfo=timezone.utc),
        ),
        ConversationV2(
            conversation_id="astrbot",
            platform_id="qq",
            user_id="astrbot:FriendMessage:5",
            content=[{"role": "assistant", "content": "excluded"}],
            created_at=datetime(2023, 1, 1, tzinfo=timezone.utc),
            updated_at=datetime(2023, 1, 1, tzinfo=timezone.utc),
        ),
        ConversationV2(
            conversation_id="astrbotweb",
            platform_id="astrbotweb",
            user_id="astrbotweb:GroupMessage:9",
            content=[{"role": "assistant", "content": "kept"}],
            created_at=datetime(2025, 6, 1, tzinfo=timezone.utc),
            updated_at=datetime(2025, 6, 1, tzinfo=timezone.utc),
        ),
        ConversationV2(
            conversation_id="astrbot-legacy",
            platform_id="astrbot",
            user_id="astrbot",
            content=[{"role": "assistant", "content": "excluded"}],
            created_at=datetime(2022, 1, 1, tzinfo=timezone.utc),
            updated_at=datetime(2022, 1, 1, tzinfo=timezone.utc),
        ),
    ]
    await seed_conversations(db, conversations)

    summary, total = await db.get_filtered_conversations(
        page=1,
        page_size=10,
        include_history=False,
        message_types=["GroupMessage", "FriendMessage"],
        exclude_ids=["astrbot"],
        exclude_platforms=["webchat"],
    )

    assert total == 4
    assert [item.conversation_id for item in summary] == [
        "friend",
        "group",
        "astrbotweb",
        "other",
    ]
    assert all(item.content is None for item in summary)

    manager_summary, manager_total = await ConversationManager(
        db,
    ).get_filtered_conversations(
        page=1,
        page_size=10,
        include_history=False,
        message_types=["GroupMessage", "FriendMessage"],
        exclude_ids=["astrbot"],
        exclude_platforms=["webchat"],
    )
    assert manager_total == total
    assert all(item.history == "[]" for item in manager_summary)
    assert all(json.loads(item.history) == [] for item in manager_summary)

    # exclude_ids must match only the exact user_id or its platform segment,
    # so "astrbot" does not swallow "astrbotweb", while a colon-less legacy
    # user_id "astrbot" is still matched exactly.
    segment_matches, segment_total = await db.get_filtered_conversations(
        page=1,
        page_size=10,
        include_history=False,
        exclude_ids=["astrbot"],
    )
    assert segment_total == 5
    assert [item.conversation_id for item in segment_matches] == [
        "friend",
        "group",
        "astrbotweb",
        "other",
        "webchat",
    ]

    # LIKE wildcards inside an exclude id must stay literal.
    _, wildcard_total = await db.get_filtered_conversations(
        page=1,
        page_size=10,
        include_history=False,
        exclude_ids=["%"],
    )
    assert wildcard_total == 7

    title_matches, _ = await db.get_filtered_conversations(
        search_query="中文标题",
        include_history=False,
    )
    content_matches, _ = await db.get_filtered_conversations(
        search_query="中文正文",
        include_history=False,
    )
    assert [item.conversation_id for item in title_matches] == ["friend"]
    assert [item.conversation_id for item in content_matches] == ["friend"]

    keyword_matches, _ = await db.get_filtered_conversations(
        keyword_query="中文正文",
        include_history=False,
    )
    keyword_does_not_match_umo, _ = await db.get_filtered_conversations(
        keyword_query="FriendMessage:2",
        include_history=False,
    )
    assert [item.conversation_id for item in keyword_matches] == ["friend"]
    assert keyword_does_not_match_umo == []

    full, full_total = await db.get_filtered_conversations(page_size=10)
    assert full_total == 7
    assert all(item.content is not None for item in full)
    friend = next(item for item in full if item.conversation_id == "friend")
    history = ConversationManager(db).to_legacy_conversation(friend).history
    assert "中文正文 😀" in history
    assert json.loads(history) == friend.content

    umo_matches, _ = await db.get_filtered_conversations(
        umo_query="FriendMessage:2",
        include_history=False,
    )
    assert [item.conversation_id for item in umo_matches] == ["friend"]

    updated_ascending, _ = await db.get_filtered_conversations(
        page_size=10,
        sort_by="updated_at",
        sort_order="asc",
        include_history=False,
    )
    assert [item.conversation_id for item in updated_ascending] == [
        "astrbot-legacy",
        "astrbot",
        "webchat",
        "other",
        "astrbotweb",
        "group",
        "friend",
    ]

    assert await db.get_conversation_platform_ids() == [
        "astrbot",
        "astrbotweb",
        "qq",
        "telegram",
        "webchat",
    ]


@pytest.mark.asyncio
async def test_conversation_search_treats_like_wildcards_literally(database):
    for cid, name, progress in [
        ("doc_id", "file_name", "100%"),
        ("docXid", "fileXname", "1000"),
    ]:
        session_id = f"session-{name}"
        await database.create_platform_session(
            creator="user", session_id=session_id, display_name=f"Upload {progress}"
        )
        await database.create_conversation(
            cid=cid,
            platform_id="webchat",
            user_id=f"webchat:FriendMessage:webchat!user!{session_id}",
            title=f"Report {progress}",
            content=[
                {"role": "user", "content": rf"Open {name} at C:\{progress}"},
                {
                    "role": "assistant",
                    "content": [{"type": "text", "text": f'路径 "{name}"'}],
                },
            ],
        )

    for filters in [
        {"keyword_query": "open file_name"},
        {"keyword_query": r"C:\100%"},
        {"keyword_query": '路径 "file_name"'},
        {"keyword_query": "Report 100%"},
        {"keyword_query": "Upload 100%"},
        {"search_query": "doc_id", "platform_ids": ["webchat", "qq"]},
        {"umo_query": "file_name"},
    ]:
        matches, total = await database.get_filtered_conversations(**filters)
        assert total == 1, filters
        assert [item.conversation_id for item in matches] == ["doc_id"]


@pytest.mark.asyncio
async def test_filtered_conversations_can_paginate_complete_session_groups(
    tmp_path: Path,
):
    db = SQLiteDatabase(str(tmp_path / "grouped-conversations.db"))
    await db.initialize()

    def conversation(cid: str, user_id: str, day: int) -> ConversationV2:
        """Build a dated conversation fixture.

        Args:
            cid: Conversation ID.
            user_id: Unified message origin.
            day: Day used for the created and updated timestamps.

        Returns:
            Conversation fixture.
        """
        timestamp = datetime(2026, 1, day, tzinfo=timezone.utc)
        return ConversationV2(
            conversation_id=cid,
            platform_id=user_id.split(":", 1)[0],
            user_id=user_id,
            content=[{"role": "user", "content": cid}],
            created_at=timestamp,
            updated_at=timestamp,
        )

    await seed_conversations(
        db,
        [
            conversation("a-old", "qq:FriendMessage:a", 1),
            conversation("a-new", "qq:FriendMessage:a", 2),
            conversation("b-old", "qq:FriendMessage:b", 3),
            conversation("b-new", "qq:FriendMessage:b", 4),
            conversation("c-only", "qq:FriendMessage:c", 5),
            conversation("web-old", "webchat:FriendMessage:webchat!user!session-1", 2),
            conversation("web-new", "webchat:FriendMessage:webchat!user!session-2", 6),
        ],
    )

    first_page, total_sessions = await db.get_filtered_conversations(
        page=1,
        page_size=2,
        sort_by="updated_at",
        sort_order="desc",
        group_by_session=True,
        group_webchat=True,
        include_history=False,
    )
    second_page, second_total = await db.get_filtered_conversations(
        page=2,
        page_size=2,
        sort_by="updated_at",
        sort_order="desc",
        group_by_session=True,
        group_webchat=True,
        include_history=False,
    )

    assert total_sessions == second_total == 4
    assert [item.conversation_id for item in first_page] == [
        "web-new",
        "web-old",
        "c-only",
    ]
    assert [item.conversation_id for item in second_page] == [
        "b-new",
        "b-old",
        "a-new",
        "a-old",
    ]
    assert all(item.content is None for item in first_page)

    default_groups, default_total = await db.get_filtered_conversations(
        page=1, page_size=2, group_by_session=True, include_history=False
    )
    assert default_total == 5
    assert [item.conversation_id for item in default_groups] == ["web-new", "c-only"]

    filtered, filtered_total = await db.get_filtered_conversations(
        group_by_session=True,
        group_webchat=True,
        umo_query="session-2",
        include_history=False,
    )
    assert filtered_total == 1
    assert [item.conversation_id for item in filtered] == ["web-new"]


@pytest.mark.asyncio
async def test_conversation_indexes_are_idempotent_and_support_ordered_list(
    tmp_path: Path,
):
    db = SQLiteDatabase(str(tmp_path / "conversations.db"))
    await db.initialize()
    await db.initialize()

    async with db.get_db() as session:
        index_rows = (
            await session.execute(text("PRAGMA index_list(conversations_v3)"))
        ).all()
        index_names = {row[1] for row in index_rows}
        plan = (
            await session.execute(
                text(
                    "EXPLAIN QUERY PLAN "
                    "SELECT conversation_id FROM conversations_v3 "
                    "ORDER BY created_at DESC, id DESC LIMIT 20"
                )
            )
        ).all()

    expected_indexes = {
        "ix_conversations_v3_created_id",
        "ix_conversations_v3_platform_created_id",
    }
    assert expected_indexes.issubset(index_names)
    assert expected_indexes.issubset(
        {index.name for index in ConversationV3.__table__.indexes}
    )
    assert "ix_conversations_platform_user_id" not in index_names
    assert not any("TEMP B-TREE" in str(row) for row in plan)


@pytest.mark.asyncio
async def test_multi_platform_summary_uses_global_order_index_and_batches_usage(
    tmp_path: Path,
):
    db = SQLiteDatabase(str(tmp_path / "multi-platform.db"))
    await db.initialize()

    await seed_conversations(db, [
                    ConversationV2(
                        conversation_id=f"conversation-{index}",
                        platform_id="qq" if index % 2 else "telegram",
                        user_id=f"platform:FriendMessage:{index}",
                        content=[{"role": "user", "content": "x" * 1000}],
                        created_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
                    )
                    for index in range(20)
                ])

    await db.conversation_store.append(
        "conversation-19",
        [
            {"type": "conversation.updated", "payload": {"token_usage": 42}},
            {
                "type": "conversation.updated",
                "payload": {"changes": {"title": "Renamed"}},
            },
        ],
    )
    await db.conversation_store.append(
        "conversation-18",
        [
            {"type": "conversation.updated", "payload": {"token_usage": 77}},
            {"type": "conversation.updated", "payload": {"token_usage": 0}},
        ],
    )

    statements = []

    def capture_statement(_conn, _cursor, statement, _parameters, _context, _many):
        statements.append(statement)

    event.listen(db.engine.sync_engine, "before_cursor_execute", capture_statement)
    try:
        conversations, total = await db.get_filtered_conversations(
            page=1,
            page_size=5,
            platforms=["qq", "telegram"],
            include_history=False,
        )
    finally:
        event.remove(
            db.engine.sync_engine,
            "before_cursor_execute",
            capture_statement,
        )

    assert total == 20
    assert [conversation.conversation_id for conversation in conversations] == [
        "conversation-19",
        "conversation-18",
        "conversation-17",
        "conversation-16",
        "conversation-15",
    ]
    assert all(item.content is None for item in conversations)
    assert [item.token_usage for item in conversations] == [42, 0, 0, 0, 0]
    assert statements[0] == "BEGIN"
    assert len(statements[1:]) == 3

    ordered_queries = [statement for statement in statements if "ORDER BY" in statement and "FROM conversations_v3" in statement]
    assert len(ordered_queries) == 1
    assert (
        "FROM conversations_v3 INDEXED BY ix_conversations_v3_created_id"
        in ordered_queries[0]
    )
    assert "content" not in ordered_queries[0].split("FROM", 1)[0]


@pytest.mark.asyncio
async def test_webchat_session_title_matches_search_and_keyword(tmp_path: Path):
    """WebChat session titles participate in both search paths."""
    db = SQLiteDatabase(str(tmp_path / "webchat_titles.db"))
    await db.initialize()

    matched_session_id = "session-with-title"
    await seed_conversations(db, [
                    ConversationV2(
                        conversation_id="webchat-titled",
                        platform_id="webchat",
                        user_id=(
                            "webchat:FriendMessage:"
                            f"webchat!astrbot!{matched_session_id}"
                        ),
                        content=[{"role": "user", "content": "hello"}],
                        created_at=datetime(2026, 1, 2, tzinfo=timezone.utc),
                        updated_at=datetime(2026, 1, 2, tzinfo=timezone.utc),
                    ),
                    ConversationV2(
                        conversation_id="webchat-other",
                        platform_id="webchat",
                        user_id="webchat:FriendMessage:webchat!astrbot!other-session",
                        content=[{"role": "user", "content": "hello"}],
                        created_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
                        updated_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
                    ),
                    PlatformSession(
                        session_id=matched_session_id,
                        platform_id="webchat",
                        creator="astrbot",
                        display_name="美食推荐晚餐食谱",
                    ),
                    PlatformSession(
                        session_id="other-session",
                        platform_id="webchat",
                        creator="astrbot",
                        display_name="成都旅行三日游计划",
                    ),
                ])

    conversations, total = await db.get_filtered_conversations(
        page=1,
        page_size=10,
        search_query="美食",
        include_history=False,
    )
    assert total == 1
    assert [item.conversation_id for item in conversations] == ["webchat-titled"]

    conversations, total = await db.get_filtered_conversations(
        page=1,
        page_size=10,
        keyword_query="成都",
        include_history=False,
    )
    assert total == 1
    assert [item.conversation_id for item in conversations] == ["webchat-other"]

    conversations, total = await db.get_filtered_conversations(
        page=1,
        page_size=10,
        search_query="不存在的会话标题",
        include_history=False,
    )
    assert total == 0
    assert conversations == []
