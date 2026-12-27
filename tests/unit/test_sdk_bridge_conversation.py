import hashlib
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from astrbot_plugin.errors import CapabilityDenied, Conflict, InvalidRequest, NotFound

from astrbot.core.conversation_mgr import ConversationManager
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

from astrbot_plugin import MessageEvent, Star, on
from astrbot_plugin.errors import Conflict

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
        summary, = await conversations.get_conversations()
        assert summary.cid == cid and summary.history is None
        full, = await conversations.get_conversations(include_history=True)
        assert full.history == current.history

        recent = await conversations.get_history(cid, limit=1)
        assert recent.has_more and recent.next_cursor
        older = await conversations.get_history(
            cid, before=recent.next_cursor, unified_msg_origin=umo
        )
        assert not older.has_more and older.next_cursor is None
        assert older.messages + recent.messages == json.loads(current.history)

        await conversations.update_conversation(umo, cid, history=[])
        try:
            await conversations.get_history(cid, before=recent.next_cursor)
        except Conflict:
            pass
        else:
            raise AssertionError("history reset must invalidate the cursor")
        yield event.plain_result(current.history)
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
    assert [part["content"] for part in json.loads(fork.history)] == ["hello"]

    await context.conversation_manager.append_message(
        [{"type": "image_url", "image_url": {"url": "/host/existing.png"}}],
        cid=original.cid,
    )
    current = await reader.handle("get_conversation", payload)
    history = json.loads(current.history)
    await writer.handle(
        "update_conversation",
        {**payload, "history": history, "expected_revision": current.revision},
    )
    updated = await reader.handle("get_conversation", payload)
    assert json.loads(updated.history) == history


@pytest.mark.asyncio
async def test_metadata_writes_skip_history(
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
    original = await reader.handle("get_conversation", payload)
    project = AsyncMock(wraps=store.project)
    monkeypatch.setattr(store, "project", project)
    (summary,) = await reader.handle("get_conversations", {"unified_msg_origin": umo})
    assert summary.history is None and summary.revision == original.revision
    other = {**payload, "unified_msg_origin": "webchat:FriendMessage:other"}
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
async def test_history_reads_validate_scope_and_page_arguments(database):
    """Reject cross-session history reads and malformed requests from raw Runners."""
    umo = "webchat:FriendMessage:owner"
    record = await database.conversation_store.create(umo=umo, platform_id="webchat")
    reader = ConversationReadService(
        SimpleNamespace(conversation_manager=ConversationManager(database))
    )
    payload = {"unified_msg_origin": umo, "cid": record.conversation_id}
    with pytest.raises(NotFound):
        await reader.handle(
            "get_history",
            {**payload, "unified_msg_origin": "webchat:FriendMessage:other"},
        )
    with pytest.raises(InvalidRequest):
        await reader.handle("get_conversations", {**payload, "include_history": "no"})
    for invalid in (
        {"limit": True},
        {"limit": 101},
        {"before": 1},
        {"before": "invalid"},
    ):
        with pytest.raises(InvalidRequest):
            await reader.handle("get_history", {**payload, **invalid})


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
