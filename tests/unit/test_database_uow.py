"""Transaction boundaries shared by the host and the plugin database API."""

import asyncio

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError, InvalidRequestError

from astrbot.core.config_bindings import BINDING_KEY
from astrbot.core.conversation_mgr import ConversationManager
from astrbot.core.db.conversation_context import ContextUnavailableError, EventBatch
from astrbot.core.db.migration.migra_token_usage import migrate_token_usage
from astrbot.core.db.models import ConversationEvent
from astrbot.core.db.sqlite import SQLiteDatabase
from astrbot.core.db.uow import UnitOfWork
from astrbot.core.utils.shared_preferences import SharedPreferences

ORIGIN = "test:FriendMessage:42"


@pytest.mark.asyncio
async def test_replay_cannot_rewrite_an_event_or_its_legacy_snapshot(database):
    store = database.conversation_store
    conv = await store.create(umo=ORIGIN, platform_id="test")
    cid = conv.conversation_id
    message = {"role": "user", "content": "original"}
    draft = {
        "event_id": "input",
        "type": "message.appended",
        "payload": {"message": message},
    }
    snapshot = {
        "reason": "snapshot",
        "origin": "system",
        "source_event_id": "input",
        "messages": [{"id": "input", "message": message}],
    }
    await store.append(cid, [draft])
    await store.append(cid, [{"type": "context.rebased", "payload": snapshot}])

    async with database.write() as uow:
        replay = await uow.conversation_events.append(cid, EventBatch([draft]))
        assert replay.replayed
        event, baseline = replay.events
        event.payload = {"message": {"role": "user", "content": "changed"}}
        baseline.payload = None

    stored = await store.events(cid, after_seq=1)
    assert [event.payload for event in stored] == [draft["payload"], snapshot]


@pytest.mark.asyncio
async def test_pruning_invalidates_an_already_loaded_baseline(database):
    store = database.conversation_store
    conv = await store.create(umo=ORIGIN, platform_id="test")
    cid = conv.conversation_id
    payload = {
        "reason": "legacy_replace",
        "origin": "plugin",
        "messages": [{"id": "old", "message": {"role": "user", "content": "old"}}],
    }
    result = await store.append(cid, [{"type": "context.rebased", "payload": payload}])
    old = result.events[0]

    async with database.write_transaction() as session:
        events = UnitOfWork(session).conversation_events
        loaded = await session.get(ConversationEvent, (old.conversation_ref, old.seq))
        assert loaded is not None and loaded.payload == payload
        await events.append(cid, EventBatch([]), history=[], origin="plugin")

        status = await events.get_context_availability(cid, [old.event_id])
        assert status[old.event_id] == "pruned"
        with pytest.raises(ContextUnavailableError):
            await events.restore_context(conv, old.event_id)
        assert loaded.payload is None


@pytest.mark.asyncio
async def test_schema_change_and_its_migration_marker_roll_back_together(database):
    key = "migration_done_token_usage_1"
    async with database.write_transaction() as session:
        await session.execute(
            text("CREATE TABLE conversations(id INTEGER PRIMARY KEY)")
        )
        await session.execute(text("INSERT INTO conversations (id) VALUES (1)"))
        await session.execute(
            text("""
                CREATE TRIGGER reject_marker BEFORE INSERT ON preferences
                WHEN NEW.key = 'migration_done_token_usage_1'
                BEGIN
                    SELECT RAISE(ABORT, 'marker rejected');
                END
            """)
        )

    with pytest.raises(IntegrityError, match="marker rejected"):
        await migrate_token_usage(database)
    assert await database.get_preference("global", "global", key) is None
    async with database.write_transaction() as session:
        columns = await session.execute(text("PRAGMA table_info(conversations)"))
        assert [row[1] for row in columns] == ["id"]
        await session.execute(text("DROP TRIGGER reject_marker"))

    await migrate_token_usage(database)
    await migrate_token_usage(database)
    async with database.get_db() as session:
        rows = await session.execute(text("SELECT id, token_usage FROM conversations"))
        assert rows.all() == [(1, 0)]
    marker = await database.get_preference("global", "global", key)
    assert marker is not None and marker.value == {"val": True}


@pytest.mark.asyncio
async def test_selection_failure_rolls_back_history_and_keeps_previous_selection(
    database,
):
    preferences = SharedPreferences(database)
    manager = ConversationManager(database, preferences=preferences)
    try:
        previous = await manager.new_conversation(ORIGIN)
        # Include the overlay populated by a legacy plugin write.
        await preferences.session_put(ORIGIN, "sel_conv_id", previous)
        async with database.write_transaction() as session:
            await session.execute(
                text("""
                CREATE TRIGGER reject_selection BEFORE UPDATE ON preferences
                WHEN NEW.key = 'sel_conv_id'
                BEGIN
                    SELECT RAISE(ABORT, 'selection rejected');
                END
            """)
            )
        with pytest.raises(IntegrityError, match="selection rejected"):
            await manager.new_conversation(
                ORIGIN, content=[{"role": "user", "content": "discard"}]
            )

        assert await manager.get_curr_conversation_id(ORIGIN) == previous
        assert await preferences.session_get(ORIGIN, "sel_conv_id") == previous
        restored = ConversationManager(database)
        assert await restored.get_curr_conversation_id(ORIGIN) == previous
        assert [c.cid for c in await restored.get_conversations(ORIGIN)] == [previous]
        async with database.get_db() as session:
            assert (
                await session.scalar(
                    select(func.count()).select_from(ConversationEvent)
                )
                == 1
            )
    finally:
        await preferences.close()


@pytest.mark.asyncio
async def test_persona_event_failure_restores_session_binding_and_history(database):
    preferences = SharedPreferences(database)
    manager = ConversationManager(database, preferences=preferences)
    try:
        cid = await manager.new_conversation(ORIGIN)
        await manager.update_conversation(ORIGIN, cid, persona_id="before")
        binding = await preferences.session_get(ORIGIN, BINDING_KEY)
        assert isinstance(binding, dict)
        assert binding["overrides"]["agent.config.persona.persona_id"] == "before"
        await preferences.session_put(ORIGIN, BINDING_KEY, binding)

        async with database.write_transaction() as session:
            await session.execute(
                text("""
                CREATE TRIGGER reject_persona BEFORE INSERT ON conversation_events
                WHEN NEW.type = 'conversation.updated'
                BEGIN
                    SELECT RAISE(ABORT, 'persona rejected');
                END
                """)
            )
        with pytest.raises(IntegrityError, match="persona rejected"):
            await manager.update_conversation(ORIGIN, cid, persona_id="after")

        assert await preferences.session_get(ORIGIN, BINDING_KEY) == binding
        stored = await database.get_preference("umo", ORIGIN, BINDING_KEY)
        assert stored is not None and stored.value == {"val": binding}
        restored = await ConversationManager(database).get_conversation(ORIGIN, cid)
        assert restored is not None and restored.persona_id == "before"
    finally:
        await preferences.close()


@pytest.mark.asyncio
async def test_cancellation_rolls_back_all_repositories_and_releases_writer(database):
    with pytest.raises(asyncio.CancelledError):
        async with database.write() as uow:
            await uow.conversations.create(ORIGIN, "test", cid="cancelled")
            await uow.preferences.set("umo", ORIGIN, "key", {"val": "temporary"})
            assert await uow.preferences.get("umo", ORIGIN, "key") is not None
            raise asyncio.CancelledError

    assert await database.get_conversation_by_id("cancelled") is None
    assert await database.get_preference("umo", ORIGIN, "key") is None
    async with database.write() as uow:
        await uow.preferences.set("umo", ORIGIN, "key", {"val": "committed"})
    saved = await database.get_preference("umo", ORIGIN, "key")
    assert saved is not None and saved.value == {"val": "committed"}

    with pytest.raises(InvalidRequestError):
        await uow.preferences.get("umo", ORIGIN, "key")


@pytest.mark.asyncio
async def test_selection_is_local_to_the_injected_database(database, tmp_path):
    other = SQLiteDatabase(str(tmp_path / "other.db"))
    try:
        left = ConversationManager(database)
        right = ConversationManager(other)
        left_id = await left.new_conversation(ORIGIN)
        right_id = await right.new_conversation(ORIGIN)
        assert left_id != right_id
        assert (
            await ConversationManager(database).get_curr_conversation_id(ORIGIN)
            == left_id
        )
        assert (
            await ConversationManager(other).get_curr_conversation_id(ORIGIN)
            == right_id
        )
        with pytest.raises(ValueError):
            await right.switch_conversation(ORIGIN, left_id)
        with pytest.raises(ValueError):
            await left.delete_conversation("test:FriendMessage:other", left_id)
        await right.delete_conversation(ORIGIN)
        assert await ConversationManager(other).get_curr_conversation_id(ORIGIN) is None
        assert await database.get_conversation_by_id(left_id) is not None
    finally:
        await other.engine.dispose()


@pytest.mark.asyncio
async def test_webchat_fork_is_atomic_and_concurrent_retries_share_one_thread(
    database, monkeypatch, tmp_path
):
    from unittest.mock import MagicMock

    from astrbot.dashboard.services.chat_service import (
        ChatService,
        build_thread_unified_msg_origin,
    )

    monkeypatch.setattr(
        "astrbot.dashboard.services.chat_service.get_astrbot_data_path",
        lambda: str(tmp_path),
    )
    service = ChatService(database, MagicMock())
    await database.create_platform_session(creator="alice", session_id="parent")
    parent = await database.create_conversation(
        "webchat:FriendMessage:webchat!alice!parent",
        "webchat",
        content=[{"role": "assistant", "content": "original"}],
    )
    message = await database.insert_platform_message_history(
        "webchat", "parent", {"type": "bot", "message": []}
    )
    async with database.write_transaction() as session:
        message.context_event_id = parent.revision.leaf_event_id
        session.add(message)
        await session.execute(
            text("""
            CREATE TRIGGER reject_fork BEFORE INSERT ON preferences
            WHEN NEW.key = 'sel_conv_id'
            BEGIN
                SELECT RAISE(ABORT, 'fork rejected');
            END
        """)
        )
    payload = {
        "session_id": "parent",
        "parent_message_id": message.id,
        "selected_text": "original",
    }
    with pytest.raises(IntegrityError, match="fork rejected"):
        await service.create_thread("alice", payload)
    assert await database.get_webchat_threads_by_parent_session("parent") == []
    assert len(await database.get_all_conversations()) == 1

    async with database.write_transaction() as session:
        await session.execute(text("DROP TRIGGER reject_fork"))
    first, second = await asyncio.gather(
        service.create_thread("alice", payload),
        service.create_thread("alice", payload),
    )
    assert first["thread_id"] == second["thread_id"]
    assert len(await database.get_all_conversations()) == 2
    origin = build_thread_unified_msg_origin("alice", first["thread_id"])
    selected = await ConversationManager(database).get_curr_conversation_id(origin)
    assert selected is not None
    fork = await database.get_conversation_by_id(selected)
    assert fork is not None and fork.content == parent.content


@pytest.mark.asyncio
async def test_empty_conversation_id_never_expands_to_an_owner_wide_delete(database):
    conv = await database.create_conversation(ORIGIN, "test")
    await database.conversation_store.delete(cid="", umo=ORIGIN)
    with pytest.raises(ValueError):
        await database.conversation_store.delete()
    assert await database.get_conversation_by_id(conv.conversation_id) is not None


@pytest.mark.asyncio
async def test_upsert_sees_prior_changes_in_the_same_unit_of_work(database):
    async with database.write() as uow:
        first = await uow.umo.upsert_alias(ORIGIN, "42", "old", "manual")
        await uow.umo.upsert_auto_name(ORIGIN, "42", "updated")
        refreshed = await uow.umo.get_alias(ORIGIN)
        assert refreshed is not None and refreshed.auto_name == "updated"
        assert refreshed.user_alias == "manual"
        updated = await uow.umo.upsert_alias(ORIGIN, "42", "updated", "new alias")
        assert updated.id == first.id
        assert updated.user_alias == "new alias"
