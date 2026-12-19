"""Recover stale current selections without crossing conversation ownership."""

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
import pytest_asyncio

from astrbot.core import conversation_mgr
from astrbot.core.astr_agent_runtime import AstrAgentRuntime
from astrbot.core.conversation_mgr import ConversationManager
from astrbot.core.utils.shared_preferences import SharedPreferences

OLD_UMO = "NapCat:GroupMessage:12345"
UMO = "NeroNet:GroupMessage:12345"
HISTORY = [{"role": "user", "content": "Old group history"}]


@pytest_asyncio.fixture
async def selection(database, tmp_path, monkeypatch):
    preferences = SharedPreferences(database, tmp_path / "preferences.json")
    await preferences.initialize()
    monkeypatch.setattr(conversation_mgr, "sp", preferences)
    try:
        yield ConversationManager(database), preferences
    finally:
        await preferences.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("cached", [False, True])
@pytest.mark.parametrize("missing", [False, True])
async def test_invalid_selection_is_removed_from_memory_and_storage(
    selection, database, cached, missing
):
    manager, preferences = selection
    old = await database.create_conversation(OLD_UMO, "NapCat", content=HISTORY)
    cid = "missing-conversation" if missing else old.conversation_id
    await preferences.session_put(UMO, "sel_conv_id", cid)
    if cached:
        manager.session_conversations[UMO] = cid

    assert await manager.get_curr_conversation_id(UMO) is None
    assert UMO not in manager.session_conversations
    assert await database.get_preference("umo", UMO, "sel_conv_id") is None
    assert await ConversationManager(database).get_curr_conversation_id(UMO) is None
    snapshot = await database.conversation_store.read(old.conversation_id)
    assert snapshot.conversation.umo == OLD_UMO
    assert snapshot.messages == HISTORY


@pytest.mark.asyncio
@pytest.mark.parametrize("cached", [False, True])
async def test_owned_selection_is_preserved(selection, database, cached):
    manager, preferences = selection
    conv = await database.create_conversation(UMO, "NeroNet", content=HISTORY)
    await preferences.session_put(UMO, "sel_conv_id", conv.conversation_id)
    if cached:
        manager.session_conversations[UMO] = conv.conversation_id

    assert await manager.get_curr_conversation_id(UMO) == conv.conversation_id
    assert (await database.get_preference("umo", UMO, "sel_conv_id")).value == {
        "val": conv.conversation_id
    }
    assert (
        await database.conversation_store.read(conv.conversation_id)
    ).messages == HISTORY


@pytest.mark.asyncio
async def test_runtime_recovers_migrated_selection_but_rejects_explicit_foreign_id(
    selection, database
):
    manager, preferences = selection
    old = await database.create_conversation(OLD_UMO, "NapCat", content=HISTORY)
    await preferences.session_put(UMO, "sel_conv_id", old.conversation_id)
    subagents = MagicMock()
    subagents.store.find_native_conversation.return_value = None
    runtime = AstrAgentRuntime(
        SimpleNamespace(conversation_manager=manager),
        agent_configs=MagicMock(),
        subagents=subagents,
    )

    with pytest.raises(ValueError, match="another UMO"):
        await runtime.open_session(UMO, session_id=old.conversation_id)
    assert await preferences.session_get(UMO, "sel_conv_id") == old.conversation_id

    session = await runtime.open_session(UMO)
    try:
        assert session.umo == UMO
        assert session.id != old.conversation_id
        assert await manager.get_curr_conversation_id(UMO) == session.id
        assert await session.history() == []
        assert (
            await database.conversation_store.read(old.conversation_id)
        ).messages == HISTORY
        with pytest.raises(ValueError, match="another UMO"):
            await runtime.open_session(UMO, session_id=old.conversation_id)
    finally:
        await session.close()
