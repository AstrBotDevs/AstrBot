import hashlib
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from astrbot_plugin.errors import CapabilityDenied, Conflict, InvalidRequest, NotFound

from astrbot.core.conversation_mgr import ConversationManager
from astrbot.core.db.po import ConversationEvent
from astrbot.core.star.sdk_bridge.services.conversation import (
    ConversationReadService,
    ConversationWriteService,
)
from tests.test_plugin_manager import resource_preferences as resource_preferences
from tests.unit.sdk_runtime import SDKTestPlugin, core_event, write_sdk_plugin


@pytest.mark.asyncio
async def test_bridge_conversation_end_to_end(
    tmp_path, database, monkeypatch, resource_preferences
):
    monkeypatch.setattr("astrbot.core.conversation_mgr.sp", resource_preferences)
    root = tmp_path / "conversation_bridge_e2e"
    write_sdk_plugin(
        root,
        """
import json
from datetime import datetime

from astrbot_plugin import MessageEvent, Star, on

class TestPlugin(Star):
    @on.command("remember")
    async def remember(self, event: MessageEvent):
        umo = str(event.umo)
        conversations = self.context.conversations
        cid = await conversations.new_conversation(umo, title="notes")
        await conversations.add_message_pair(
            cid,
            {"role": "user", "content": "milk"},
            {"role": "assistant", "content": "got it"},
        )
        assert await conversations.get_curr_conversation_id(umo) == cid
        current = await conversations.get_conversation(umo, cid)
        (summary,) = await conversations.get_conversations()
        assert current == summary and summary.cid == cid and current.title == "notes"
        assert not hasattr(current, "history") and not hasattr(summary, "history")

        saved = await conversations.append_plugin_event(
            "notes.saved", {"count": 1}, cid=cid
        )
        recent = await conversations.get_events(cid, limit=1)
        (note,) = recent.events
        assert recent.has_more and recent.next_cursor == note.seq
        assert note.event_id == saved and note.type == "plugin.notes.saved"
        assert note.payload == {"count": 1} and isinstance(note.created_at, datetime)
        notes = await conversations.get_events(cid, event_type="plugin.notes.saved")
        assert notes.events == [note] and not notes.has_more

        earlier = await conversations.get_events(
            cid, before=recent.next_cursor, unified_msg_origin=umo
        )
        assert not earlier.has_more and earlier.next_cursor is None
        assert earlier.events[-1].seq < note.seq
        first = await conversations.get_events(
            cid, event_type="message.appended", after=0, limit=1
        )
        assert first.has_more and first.next_cursor == first.events[0].seq
        rest = await conversations.get_events(
            cid, event_type="message.appended", after=first.next_cursor
        )
        assert not rest.has_more
        assert first.events + rest.events == [
            item for item in earlier.events if item.type == "message.appended"
        ]
        messages = [item.payload["message"] for item in first.events + rest.events]
        yield event.plain_result(json.dumps(messages))
""",
        capabilities=[{"id": "conversation.read"}, {"id": "conversation.write"}],
    )
    context = MagicMock()
    context.conversation_manager = ConversationManager(database)
    bridge = SDKTestPlugin(root, context)
    try:
        await bridge.start()
        event = core_event("remember")
        await bridge.invoke("remember", event)
        messages = json.loads(event.get_result().chain[0].text)
        assert [msg["content"] for msg in messages] == ["milk", "got it"]
    finally:
        await bridge.stop()


@pytest.mark.asyncio
async def test_conversation_event_storage_and_revision(database):
    """The bridge uses the real append log, revision checks and plugin namespace."""
    umo = "webchat:FriendMessage:test-owner"
    record = await database.conversation_store.create(umo=umo, platform_id="webchat")
    context = SimpleNamespace(conversation_manager=ConversationManager(database))
    reader = ConversationReadService(context)
    writer = ConversationWriteService(context, "tester/demo")
    payload = {"unified_msg_origin": umo, "conversation_id": record.conversation_id}
    with pytest.raises(CapabilityDenied):
        await reader.handle(
            "get_conversation",
            {**payload, "conversation_id": "missing", "create_if_not_exists": True},
        )
    original = await reader.handle("get_conversation", payload)
    assert original.revision.head_seq == 1

    append = {"cid": original.cid, "content": "hello", "message_id": "sdk-message"}
    message_id = await writer.handle("append_message", append)
    assert message_id == await writer.handle("append_message", append)
    with pytest.raises(NotFound):
        await writer.handle(
            "append_message",
            {**append, "unified_msg_origin": "webchat:FriendMessage:other"},
        )
    with pytest.raises(InvalidRequest):
        await writer.handle(
            "append_message",
            {
                "cid": original.cid,
                "content": [
                    {"type": "image_url", "image_url": {"url": "/host/private.png"}}
                ],
            },
        )
    await writer.handle(
        "append_plugin_event",
        {"cid": original.cid, "event_type": "done", "data": {"success": True}},
    )
    namespace = hashlib.sha256(b"tester/demo").hexdigest()
    events = await database.conversation_store.events(
        original.cid,
        event_type=f"plugin.{namespace}.done",
    )
    assert len(events) == 1 and events[0].payload == {"success": True}
    with pytest.raises(Conflict):
        await writer.handle(
            "update_conversation",
            {**payload, "history": [], "expected_revision": original.revision},
        )
    fork_id = await writer.handle(
        "fork_conversation", {"unified_msg_origin": umo, "source_event_id": message_id}
    )
    fork = await reader.handle(
        "get_conversation", {**payload, "conversation_id": fork_id}
    )
    assert fork.cid == fork_id and not hasattr(fork, "history")
    native_fork = await context.conversation_manager.get_conversation(umo, fork_id)
    assert [part["content"] for part in json.loads(native_fork.history)] == ["hello"]

    await context.conversation_manager.append_message(
        [{"type": "image_url", "image_url": {"url": "/host/existing.png"}}],
        cid=original.cid,
    )
    current = await reader.handle("get_conversation", payload)
    history = (await database.conversation_store.read(original.cid)).messages
    await writer.handle(
        "update_conversation",
        {**payload, "history": history, "expected_revision": current.revision},
    )
    updated = await context.conversation_manager.get_conversation(umo, original.cid)
    assert json.loads(updated.history) == history


@pytest.mark.asyncio
async def test_sdk_metadata_skips_history_and_native_reads_keep_it(
    database, monkeypatch, resource_preferences
):
    monkeypatch.setattr("astrbot.core.conversation_mgr.sp", resource_preferences)
    monkeypatch.setattr("astrbot.core.session_overrides.sp", resource_preferences)
    umo = "webchat:FriendMessage:owner"
    store = database.conversation_store
    context = SimpleNamespace(conversation_manager=ConversationManager(database))
    writer = ConversationWriteService(context)
    record = await store.create(
        umo=umo, platform_id="webchat", content=[{"role": "user", "content": "hello"}]
    )
    cid = record.conversation_id
    payload = {"unified_msg_origin": umo, "conversation_id": cid}
    reader = ConversationReadService(context)
    native = await context.conversation_manager.get_conversation(umo, cid)
    (listed,) = await context.conversation_manager.get_conversations(umo)
    assert json.loads(native.history) == [{"role": "user", "content": "hello"}]
    assert listed.history == native.history
    project = AsyncMock(wraps=store.project)
    monkeypatch.setattr(store, "project", project)
    original = await reader.handle("get_conversation", payload)
    (summary,) = await reader.handle("get_conversations", {"unified_msg_origin": umo})
    assert original == summary and not hasattr(summary, "history")
    assert summary.revision.head_seq == native.revision.head_seq
    assert summary.created_at == native.created_at
    # A stale Runner cannot opt back into projecting or transferring transcripts.
    assert await reader.handle(
        "get_conversations", {"unified_msg_origin": umo, "include_history": True}
    ) == [summary]
    other = {**payload, "unified_msg_origin": "webchat:FriendMessage:other"}
    assert await reader.handle("get_conversation", other) is None
    for operation in (
        "switch_conversation",
        "update_conversation",
        "delete_conversation",
    ):
        with pytest.raises(NotFound):
            await writer.handle(operation, other)

    await writer.handle("switch_conversation", payload)
    assert await context.conversation_manager.get_curr_conversation_id(umo) == cid
    update = {
        "unified_msg_origin": umo,
        "title": "notes",
        "persona_id": "writer",
        "token_usage": 17,
        "expected_revision": original.revision,
    }
    await writer.handle("update_conversation", update)
    updated = await reader.handle("get_conversation", payload)
    assert updated.token_usage == 17 and updated.title == "notes"
    assert updated.revision.head_seq > original.revision.head_seq
    with pytest.raises(Conflict):
        await writer.handle("update_conversation", update)
    events = await store.events(cid)
    assert events[-1].payload == {
        "changes": {"title": "notes", "persona_id": "writer"},
        "token_usage": 17,
    }
    await writer.handle("delete_conversation", payload)
    assert await database.get_main_conversation_owner(cid) is None
    project.assert_not_awaited()


@pytest.mark.asyncio
async def test_sdk_create_if_missing_returns_selected_metadata(
    database, monkeypatch, resource_preferences
):
    monkeypatch.setattr("astrbot.core.conversation_mgr.sp", resource_preferences)
    umo = "webchat:FriendMessage:owner"
    manager = ConversationManager(database)
    reader = ConversationReadService(
        SimpleNamespace(conversation_manager=manager), allow_create=True
    )
    payload = {
        "unified_msg_origin": umo,
        "conversation_id": "missing",
        "create_if_not_exists": True,
    }
    created = await reader.handle("get_conversation", payload)
    assert created.cid == await manager.get_curr_conversation_id(umo)
    assert created.user_id == umo and not hasattr(created, "history")
    other = "webchat:FriendMessage:other"
    assert (
        await reader.handle(
            "get_conversation",
            {**payload, "unified_msg_origin": other, "conversation_id": created.cid},
        )
        is None
    )
    assert await manager.get_curr_conversation_id(other) is None


@pytest.mark.asyncio
async def test_event_pages_hide_prompts_rebase_contents_and_other_plugins(database):
    """Filter at the Host even when the caller knows a different plugin's event name."""
    umo = "webchat:FriendMessage:owner"
    store = database.conversation_store
    record = await store.create(
        umo=umo, platform_id="webchat", content=[{"role": "user", "content": "secret"}]
    )
    context = SimpleNamespace(conversation_manager=ConversationManager(database))
    reader = ConversationReadService(context, plugin_id="tester/reader")
    writer = ConversationWriteService(context, plugin_id="tester/other")
    payload = {"unified_msg_origin": umo, "cid": record.conversation_id}
    await store.append(
        record.conversation_id,
        [{"type": "system_prompt.snapshot", "payload": {"sections": []}}],
    )
    await writer.handle(
        "append_plugin_event",
        {**payload, "event_type": "private", "data": {"note": "secret"}},
    )
    page = await reader.handle("get_events", payload)
    assert [event.type for event in page.events] == [
        "conversation.created",
        "context.rebased",
    ]
    assert "messages" not in (page.events[-1].payload or {})
    filtered = await reader.handle(
        "get_events", {**payload, "event_type": "plugin.private"}
    )
    assert filtered.events == [] and not filtered.has_more


@pytest.mark.asyncio
async def test_event_pages_cross_hidden_rows_and_concurrent_appends(
    database, monkeypatch
):
    """Neither the page limit nor the lookahead should count hidden records."""
    umo = "webchat:FriendMessage:owner"
    store = database.conversation_store
    record = await store.create(umo=umo, platform_id="webchat")
    context = SimpleNamespace(conversation_manager=ConversationManager(database))
    reader = ConversationReadService(context)
    query = {
        "unified_msg_origin": umo,
        "cid": record.conversation_id,
        "event_type": "message.appended",
        "limit": 2,
    }
    # Some older conversations contain a raw row before its filtered copy.
    async with database.get_db() as session:
        session.add(
            ConversationEvent(
                conversation_ref=record.id,
                seq=2,
                type="message.appended",
                payload={
                    "message": {"role": "user", "content": "raw"},
                    "include_in_context": False,
                },
            )
        )
        await session.commit()
    messages = [
        {"role": "user", "content": "first"},
        {"role": "user", "content": "temporary", "_no_save": True},
        {
            "role": "assistant",
            "content": [
                {"type": "think", "think": "internal"},
                {"type": "text", "text": "temporary", "_no_save": True},
                {"type": "text", "text": "second"},
            ],
        },
        {"role": "system", "content": "instructions"},
        {"role": "user", "content": "third"},
    ]
    await store.append(
        record.conversation_id,
        [
            {"type": "message.appended", "payload": {"message": message}}
            for message in messages
        ],
    )
    project = AsyncMock(wraps=store.project)
    monkeypatch.setattr(store, "project", project)
    latest = await reader.handle("get_events", query)
    assert [event.seq for event in latest.events] == [5, 7]
    assert latest.events[0].payload["message"]["content"] == [
        {"type": "text", "text": "second"}
    ]
    assert latest.next_cursor == 5
    await context.conversation_manager.append_message(
        "fourth", cid=record.conversation_id
    )
    earlier = await reader.handle("get_events", {**query, "before": latest.next_cursor})
    assert [event.seq for event in earlier.events] == [3]
    assert not earlier.has_more
    forward = await reader.handle("get_events", {**query, "after": 0})
    assert [event.seq for event in forward.events] == [3, 5]
    assert forward.next_cursor == 5
    rest = await reader.handle("get_events", {**query, "after": forward.next_cursor})
    assert [event.seq for event in rest.events] == [7, 8]
    assert not rest.has_more
    project.assert_not_awaited()


@pytest.mark.asyncio
async def test_event_page_byte_limit_keeps_one_event_and_a_usable_cursor(
    database, monkeypatch
):
    umo = "webchat:FriendMessage:owner"
    record = await database.conversation_store.create(umo=umo, platform_id="webchat")
    context = SimpleNamespace(conversation_manager=ConversationManager(database))
    reader = ConversationReadService(context)
    await context.conversation_manager.append_message(
        "large", cid=record.conversation_id
    )
    monkeypatch.setattr(
        "astrbot.core.star.sdk_bridge.services.conversation._PAGE_BYTES", 1
    )
    query = {"unified_msg_origin": umo, "cid": record.conversation_id}
    page = await reader.handle("get_events", query)
    assert [event.seq for event in page.events] == [2]
    assert page.next_cursor == 2
    last = await reader.handle("get_events", {**query, "before": page.next_cursor})
    assert [event.seq for event in last.events] == [1]
    assert not last.has_more
    monkeypatch.setattr(
        "astrbot.core.star.sdk_bridge.services.conversation.MAX_FRAME_BYTES", 1100
    )
    with pytest.raises(InvalidRequest, match="event 2 exceeds"):
        await reader.handle("get_events", query)


@pytest.mark.asyncio
async def test_event_reads_validate_scope_and_page_arguments(database):
    """Reject cross-session event reads and malformed requests from raw Runners."""
    umo = "webchat:FriendMessage:owner"
    record = await database.conversation_store.create(umo=umo, platform_id="webchat")
    reader = ConversationReadService(
        SimpleNamespace(conversation_manager=ConversationManager(database))
    )
    payload = {"unified_msg_origin": umo, "cid": record.conversation_id}
    for inaccessible in (
        {"unified_msg_origin": "webchat:FriendMessage:other"},
        {"cid": "missing"},
    ):
        with pytest.raises(NotFound):
            await reader.handle("get_events", {**payload, **inaccessible})
    for invalid in (
        {"limit": True},
        {"limit": 101},
        {"before": 0},
        {"after": -1},
        {"after": 2**63},
        {"before": 2, "after": 0},
        {"event_type": "system_prompt.snapshot"},
    ):
        with pytest.raises(InvalidRequest):
            await reader.handle("get_events", {**payload, **invalid})


@pytest.mark.asyncio
async def test_append_rejects_inaccessible_conversations_without_history(
    database, monkeypatch
):
    umo = "webchat:FriendMessage:owner"
    record = await database.conversation_store.create(umo=umo, platform_id="webchat")
    writer = ConversationWriteService(
        SimpleNamespace(conversation_manager=ConversationManager(database))
    )
    payload = {"cid": record.conversation_id, "content": "note"}
    monkeypatch.setattr(
        database.conversation_store,
        "project",
        lambda *args, **kwargs: pytest.fail("ownership checks must not read messages"),
    )
    with pytest.raises(NotFound):
        await writer.handle(
            "append_message",
            {**payload, "unified_msg_origin": "webchat:FriendMessage:other"},
        )

    with pytest.raises(NotFound):
        await writer.handle("append_message", {**payload, "cid": "missing"})

    await database.insert_preference_or_update(
        "subagent_session",
        umo,
        "child",
        {"runtime": "astrbot", "conversation_id": record.conversation_id},
    )
    with pytest.raises(NotFound):
        await writer.handle("append_message", payload)
    reader = ConversationReadService(
        SimpleNamespace(conversation_manager=ConversationManager(database))
    )
    with pytest.raises(NotFound):
        await reader.handle("get_events", {**payload, "unified_msg_origin": umo})
