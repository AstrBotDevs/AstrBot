import asyncio
import copy
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
import pytest_asyncio

from astrbot.builtin_stars.astrbot.group_chat_context import GroupChatContext
from astrbot.builtin_stars.astrbot.main import Main as CorePlugin
from astrbot.builtin_stars.builtin_commands.commands import conversation as commands
from astrbot.builtin_stars.builtin_commands.commands.context import ContextCommands
from astrbot.builtin_stars.builtin_commands.main import Main
from astrbot.core import conversation_mgr
from astrbot.core.config.astrbot_config import AstrBotConfig
from astrbot.core.config.default import (
    CONFIG_METADATA_2,
    CONFIG_METADATA_3,
    DEFAULT_CONFIG,
)
from astrbot.core.event_bus import UNIQUE_SESSION_ID_BUILDERS, EventBus
from astrbot.core.message.components import Plain
from astrbot.core.pipeline.waking_check import stage as waking
from astrbot.core.platform.astr_message_event import AstrMessageEvent
from astrbot.core.platform.astrbot_message import AstrBotMessage, MessageMember
from astrbot.core.platform.message_type import MessageType
from astrbot.core.platform.platform_metadata import PlatformMetadata
from astrbot.core.provider.entities import LLMResponse
from astrbot.core.provider.provider import Provider
from astrbot.core.star import base as star_base
from astrbot.core.star import star_handler
from astrbot.core.star.filter.permission import (
    COMMAND_PERMISSION_TYPES,
    PermissionTypeFilter,
)
from astrbot.core.star.register import star_handler as handler_registration
from astrbot.core.star.star import StarMetadata
from astrbot.core.star.star_handler import StarHandlerRegistry
from astrbot.core.utils.llm_metadata import LLM_METADATAS


@pytest.fixture
def restart_handlers(monkeypatch):
    """Load real command decorators into isolated registries.

    Args:
        monkeypatch: Fixture used to restore registration targets after loading.

    Returns:
        Fresh built-in command handlers indexed by handler name.
    """
    registry = StarHandlerRegistry()
    path = (
        Path(__file__).resolve().parents[2]
        / "astrbot/builtin_stars/builtin_commands/main.py"
    )
    spec = importlib.util.spec_from_file_location(Main.__module__, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    with monkeypatch.context() as patch:
        patch.setattr(handler_registration, "star_handlers_registry", registry)
        patch.setattr(star_base, "star_map", {})
        patch.setattr(star_base, "star_registry", [])
        # Execute the decorators without replacing the cached production module.
        spec.loader.exec_module(module)
    return {handler.handler_name: handler for handler in registry}


@pytest.fixture
def restart(monkeypatch):
    context = MagicMock()
    config = {
        "agent": {"runtime": "astrbot"},
        "platform_settings": {},
    }
    context.get_config.return_value = config
    context.get_locale = AsyncMock(return_value="en-US")
    manager = SimpleNamespace(
        get_curr_conversation_id=AsyncMock(return_value="old-id"),
        get_conversation=AsyncMock(return_value=SimpleNamespace(persona_id="persona")),
        new_conversation=AsyncMock(return_value="new-id"),
        update_conversation=AsyncMock(),
    )
    context.conversation_manager = manager
    plugin = Main.__new__(Main)
    plugin.conversation_c = commands.ConversationCommands(context)
    plugin.context_c = ContextCommands(context)
    event = MagicMock()
    event.unified_msg_origin = "qq:GroupMessage:member_group"
    event.get_group_id.return_value = "group"
    event.get_platform_id.return_value = "qq"
    event.is_admin.return_value = True
    extras = {}
    event.set_extra.side_effect = extras.__setitem__
    event.get_extra.side_effect = extras.get
    stop = MagicMock()
    monkeypatch.setattr(commands.active_event_registry, "stop_all", stop)
    return SimpleNamespace(
        plugin=plugin,
        event=event,
        context=context,
        manager=manager,
        config=config,
        stop=stop,
        extras=extras,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("entry", ["new_conv", "reset"])
@pytest.mark.parametrize("group", [False, True])
@pytest.mark.parametrize("admin", [False, True])
@pytest.mark.parametrize("isolated", [False, True])
async def test_restart_permission_matrix(
    restart, restart_handlers, entry, group, admin, isolated
):
    restart.event.get_group_id.return_value = "group" if group else ""
    restart.event.is_admin.return_value = admin
    restart.config["platform_settings"] = {
        "unique_session": isolated,
    }
    restart.extras["_session_isolated"] = isolated
    handler = restart_handlers[entry]
    permission = next(
        f for f in handler.event_filters if isinstance(f, PermissionTypeFilter)
    )
    allowed = permission.filter(restart.event, restart.config)
    assert allowed == (admin or not group or isolated)
    if allowed:
        await handler.handler(restart.plugin, restart.event)
    if not allowed:
        restart.stop.assert_not_called()
        restart.manager.get_curr_conversation_id.assert_not_awaited()
        restart.manager.new_conversation.assert_not_awaited()
        restart.manager.update_conversation.assert_not_awaited()
        assert restart.extras == {"_session_isolated": isolated}
    else:
        restart.stop.assert_called_once_with(
            restart.event.unified_msg_origin, exclude=restart.event
        )
        if entry == "reset":
            restart.manager.update_conversation.assert_awaited_once_with(
                restart.event.unified_msg_origin,
                "old-id",
                history=[],
            )
            restart.manager.new_conversation.assert_not_awaited()
        else:
            restart.manager.new_conversation.assert_awaited_once_with(
                restart.event.unified_msg_origin,
                "qq",
                persona_id="persona",
            )
            restart.manager.update_conversation.assert_not_awaited()
        assert restart.extras["_clean_group_context_session"] is True


@pytest.mark.asyncio
@pytest.mark.parametrize("entry", ["new_conv", "reset"])
@pytest.mark.parametrize(
    "platform",
    ["aiocqhttp", "qq_official", "qq_official_webhook", "telegram", "discord"],
)
@pytest.mark.parametrize("override", [None, *COMMAND_PERMISSION_TYPES])
async def test_restart_permissions_follow_pipeline_isolation(
    restart, restart_handlers, monkeypatch, entry, platform, override
):
    handler = restart_handlers[entry]
    permission = next(
        f for f in handler.event_filters if isinstance(f, PermissionTypeFilter)
    )
    if override is not None:
        permission.permission_type = COMMAND_PERMISSION_TYPES[override]
    original_permission = permission.permission_type
    registry = StarHandlerRegistry()
    registry.append(handler)
    monkeypatch.setattr(waking, "star_handlers_registry", registry)
    for target in (waking, star_handler):
        monkeypatch.setattr(
            target,
            "star_map",
            {handler.handler_module_path: StarMetadata(name="builtin_commands")},
        )
    profiles = {}
    # Interleave profiles and reload one of them, without changing global filters.
    for profile, enabled in [
        ("shared", False),
        ("isolated", True),
        ("shared", False),
        ("isolated", False),
        ("isolated", True),
    ]:
        config = {
            "platform_settings": {"unique_session": enabled},
            "admins_id": [],
            "wake_prefix": ["/"],
        }
        if profile not in profiles or profiles[profile].ctx.astrbot_config != config:
            stage = waking.WakingCheckStage()
            await stage.initialize(
                SimpleNamespace(
                    astrbot_config=config,
                    astrbot_config_id=profile,
                    db_helper=MagicMock(),
                )
            )
            stage.ctx.plugin_manager = SimpleNamespace(
                context=SimpleNamespace(
                    get_config=lambda stage=stage, **_: stage.ctx.astrbot_config
                )
            )
            stage._umo_auto_name_recorder = MagicMock()
            profiles[profile] = stage
        message = AstrBotMessage()
        message.type = MessageType.GROUP_MESSAGE
        message.group_id = "group"
        message.self_id = "bot"
        message.sender = MessageMember(user_id="member")
        text = "/new" if entry == "new_conv" else "/reset"
        message.message = [Plain(text)]
        event = AstrMessageEvent(
            text, message, PlatformMetadata(platform, "test", "qq"), "group"
        )
        event.send = AsyncMock()
        # A stale marker must never grant access on a shared-group event.
        event.set_extra("_session_isolated", True)
        stage = profiles[profile]
        queue = AsyncMock()
        queue.get.side_effect = [event, asyncio.CancelledError]
        config_manager = MagicMock()
        config_manager.get_conf_info.return_value = {"id": profile}
        scheduler = SimpleNamespace(ctx=stage.ctx, execute=stage.process)
        bus = EventBus(queue, {profile: scheduler}, config_manager)
        with pytest.raises(asyncio.CancelledError):
            await bus.dispatch()
        await asyncio.gather(*bus._pending_tasks)
        isolated = enabled and platform in UNIQUE_SESSION_ID_BUILDERS
        assert event.get_extra("_session_isolated") is isolated
        assert event.session_id == ("member_group" if isolated else "group")
        allowed = override == "member" or (
            override in (None, "shared_group_admin") and isolated
        )
        assert event.is_stopped() is not allowed
        assert event.get_extra("activated_handlers", []) == (
            [handler] if allowed else []
        )
        assert permission.permission_type == original_permission
        restart.manager.new_conversation.reset_mock()
        restart.manager.update_conversation.reset_mock()
        if allowed:
            await handler.handler(restart.plugin, event)
            if entry == "reset":
                restart.manager.update_conversation.assert_awaited_once_with(
                    event.unified_msg_origin,
                    "old-id",
                    history=[],
                )
                restart.manager.new_conversation.assert_not_awaited()
            else:
                restart.manager.new_conversation.assert_awaited_once_with(
                    event.unified_msg_origin, "qq", persona_id="persona"
                )
                restart.manager.update_conversation.assert_not_awaited()
        else:
            restart.manager.new_conversation.assert_not_awaited()
            restart.manager.update_conversation.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("entry", ["new_conv", "reset"])
async def test_restart_without_provider_or_current_conversation(restart, entry):
    restart.manager.get_curr_conversation_id.return_value = None
    restart.context.get_using_provider_async = AsyncMock(return_value=None)
    await getattr(restart.plugin, entry)(restart.event)
    restart.stop.assert_called_once_with(
        restart.event.unified_msg_origin, exclude=restart.event
    )
    if entry == "new_conv":
        restart.manager.new_conversation.assert_awaited_once_with(
            restart.event.unified_msg_origin,
            "qq",
            persona_id=None,
        )
        restart.manager.update_conversation.assert_not_awaited()
    else:
        restart.manager.new_conversation.assert_not_awaited()
        restart.manager.update_conversation.assert_not_awaited()
        result = restart.event.set_result.call_args.args[0]
        assert result.get_plain_text() == (
            "✅ The current conversation context has been cleared."
        )
    assert restart.extras["_clean_group_context_session"] is True
    restart.context.get_using_provider_async.assert_not_awaited()


@pytest.mark.asyncio
async def test_reset_reports_context_cleared(restart):
    await restart.plugin.reset(restart.event)

    result = restart.event.set_result.call_args.args[0]
    assert result.get_plain_text() == (
        "✅ The current conversation context has been cleared."
    )


@pytest.mark.asyncio
async def test_reset_order_and_clearing_failure(restart):
    calls = []
    restart.stop.side_effect = lambda *a, **kw: calls.append("stop")
    restart.manager.get_curr_conversation_id.side_effect = lambda *a: (
        calls.append("read") or "old-id"
    )

    async def fail(*args, **kwargs):
        calls.append("clear")
        raise RuntimeError("database unavailable")

    restart.manager.update_conversation.side_effect = fail
    with pytest.raises(RuntimeError, match="database unavailable"):
        await restart.plugin.reset(restart.event)
    assert calls == ["stop", "read", "clear"]
    restart.event.set_result.assert_not_called()
    assert not restart.extras


@pytest.mark.asyncio
@pytest.mark.parametrize("entry", ["new_conv", "reset"])
@pytest.mark.parametrize("runner", commands.THIRD_PARTY_AGENT_RUNNER_KEY)
async def test_external_runner_restart(restart, monkeypatch, entry, runner):
    restart.config["agent"]["runtime"] = runner
    remove = AsyncMock()
    cleanup = AsyncMock()
    monkeypatch.setattr(commands.sp, "remove_async", remove)
    monkeypatch.setattr(commands, "_cleanup_deerflow_thread_if_present", cleanup)
    await getattr(restart.plugin, entry)(restart.event)
    remove.assert_awaited_once_with(
        scope="umo",
        scope_id=restart.event.unified_msg_origin,
        key=commands.THIRD_PARTY_AGENT_RUNNER_KEY[runner],
    )
    assert cleanup.await_count == (runner == commands.DEERFLOW_PROVIDER_TYPE)
    restart.manager.update_conversation.assert_not_awaited()
    if entry == "new_conv":
        restart.manager.new_conversation.assert_awaited_once_with(
            restart.event.unified_msg_origin,
            "qq",
            persona_id="persona",
        )
    else:
        restart.manager.new_conversation.assert_not_awaited()
    assert restart.extras["_clean_group_context_session"] is True


@pytest_asyncio.fixture
async def compact_chat(restart, temp_db):
    await temp_db.initialize()
    umo = restart.event.unified_msg_origin
    chat = await temp_db.create_conversation(
        umo,
        "qq",
        content=[
            {"role": "user", "content": "Old task " * 200},
            {"role": "assistant", "content": "Done"},
            {"role": "user", "content": "New task"},
            {"role": "assistant", "content": "Recent answer"},
        ],
    )
    manager = conversation_mgr.ConversationManager(temp_db)
    manager.session_conversations[umo] = chat.conversation_id
    restart.context.conversation_manager = manager
    provider = MagicMock(spec=Provider)
    provider.get_model.return_value = "test-chat"
    provider.provider_config = {"max_context_tokens": 150000}
    restart.context.get_using_provider_async = AsyncMock(return_value=provider)
    return chat.conversation_id, provider


@pytest.mark.asyncio
async def test_manual_compaction_replaces_only_older_history(
    restart, compact_chat, temp_db, monkeypatch
):
    cid, provider = compact_chat
    await temp_db.update_conversation(cid, token_usage=2000)
    await restart.plugin.context_usage(restart.event)
    status = restart.event.set_result.call_args.args[0]
    assert "2,000 / 150,000" in status and "121,000" in status
    provider.provider_config["max_context_tokens"] = 0
    monkeypatch.setitem(LLM_METADATAS, "selected-chat", {"limit": {"context": 400000}})
    restart.event.set_extra("selected_model", "selected-chat")
    await restart.plugin.context_usage(restart.event)
    status = restart.event.set_result.call_args.args[0]
    assert "selected-chat" in status and "400,000" in status and "328,000" in status
    provider.text_chat.assert_not_awaited()

    provider.text_chat.return_value = LLMResponse(
        role="assistant", completion_text="Earlier work"
    )
    await restart.plugin.compact(restart.event, "Keep decisions")
    assert provider.text_chat.call_args.kwargs["model"] == "selected-chat"
    assert (
        "Keep decisions"
        in provider.text_chat.call_args.kwargs["contexts"][-1]["content"]
    )
    saved = await temp_db.get_conversation_by_id(cid)
    assert "Earlier work" in saved.content[0]["content"]
    assert [m["content"] for m in saved.content[2:]] == ["New task", "Recent answer"]
    assert saved.token_usage == 0


@pytest.mark.asyncio
async def test_compact_all_summarizes_even_the_latest_completed_turn(
    restart, compact_chat, temp_db
):
    cid, provider = compact_chat
    provider.text_chat.return_value = LLMResponse(
        role="assistant", completion_text="All work"
    )
    await restart.plugin.compact(restart.event, "--all Keep decisions")
    sent = provider.text_chat.await_args.kwargs["contexts"]
    assert any(m["content"] == "Recent answer" for m in sent)
    assert (
        "Keep decisions" in sent[-1]["content"] and "--all" not in sent[-1]["content"]
    )
    saved = await temp_db.get_conversation_by_id(cid)
    assert "All work" in saved.content[0]["content"]
    assert all(m["content"] != "Recent answer" for m in saved.content)


@pytest.mark.asyncio
async def test_compact_preserves_configured_summary_model(restart, compact_chat):
    _, provider = compact_chat
    restart.event.set_extra("selected_model", "selected-chat")
    restart.config["agent"]["config"] = {
        "compression": {"provider_id": "summary", "keep_recent_ratio": None}
    }
    # Even the same provider can have a different default model.
    restart.context.get_provider_by_id.return_value = provider
    provider.text_chat.return_value = LLMResponse(
        role="assistant", completion_text="Earlier work"
    )
    await restart.plugin.compact(restart.event, "")
    assert provider.text_chat.await_args.kwargs.get("model") is None
    assert "Context compacted" in restart.event.set_result.call_args.args[0]


@pytest.mark.asyncio
@pytest.mark.parametrize("during", ["summary", "commit"])
async def test_compact_serializes_selection_only_at_commit(
    restart, compact_chat, temp_db, monkeypatch, during
):
    cid, provider = compact_chat
    manager = restart.context.conversation_manager
    umo = restart.event.unified_msg_origin
    before = await temp_db.get_conversation_by_id(cid)
    other = await temp_db.create_conversation(umo, "qq")
    monkeypatch.setattr(conversation_mgr.sp, "session_put", AsyncMock())
    ready, resume = asyncio.Event(), asyncio.Event()

    async def summarize(**kwargs):
        if during == "summary":
            ready.set()
            await resume.wait()
        return LLMResponse(role="assistant", completion_text="Earlier work")

    provider.text_chat.side_effect = summarize
    store = temp_db.conversation_store
    append = store.append

    async def pause_commit(cid, drafts, **kwargs):
        if any(d["type"] == "context.rebased" for d in drafts):
            ready.set()
            await resume.wait()
        return await append(cid, drafts, **kwargs)

    monkeypatch.setattr(store, "append", pause_commit)
    async with asyncio.timeout(5), asyncio.TaskGroup() as tasks:
        tasks.create_task(restart.plugin.compact(restart.event, ""))
        await ready.wait()
        switch = tasks.create_task(
            manager.switch_conversation(umo, other.conversation_id)
        )
        if during == "summary":
            await switch
        else:
            await asyncio.wait({switch}, timeout=0.1)
            assert not switch.done()
        resume.set()

    assert await manager.get_curr_conversation_id(umo) == other.conversation_id
    saved = await temp_db.get_conversation_by_id(cid)
    if during == "summary":
        assert saved.content == before.content
        assert "conversation changed" in restart.event.set_result.call_args.args[0]
    else:
        assert "Earlier work" in saved.content[0]["content"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("reason", "focus"),
    [
        ("length", ""),
        ("max_output_tokens", ""),
        ("model_context_window_exceeded", "--all"),
    ],
)
async def test_truncated_summary_cannot_replace_longer_history(
    restart, compact_chat, temp_db, reason, focus
):
    cid, provider = compact_chat
    await temp_db.update_conversation(cid, token_usage=2345)
    before = await temp_db.get_conversation_by_id(cid)
    provider.text_chat.return_value = LLMResponse(
        role="assistant", completion_text="The user asked for", finish_reason=reason
    )
    await restart.plugin.compact(restart.event, focus)
    assert "output limit" in restart.event.set_result.call_args.args[0]
    saved = await temp_db.get_conversation_by_id(cid)
    assert saved.content == before.content
    assert saved.token_usage == 2345


@pytest.mark.asyncio
@pytest.mark.parametrize("during", ["summary", "waiting_for_write"])
async def test_stop_cancels_manual_compaction_without_replacing_history(
    restart, compact_chat, temp_db, during, monkeypatch
):
    cid, provider = compact_chat
    started = asyncio.Event()

    async def summarize(**kwargs):
        started.set()
        await asyncio.Future()

    if during == "summary":
        provider.text_chat.side_effect = summarize
    else:
        provider.text_chat.return_value = LLMResponse(
            role="assistant", completion_text="Earlier work"
        )
        store = temp_db.conversation_store
        append = store.append

        async def wait_for_write(cid, drafts, **kwargs):
            if any(d["type"] == "context.rebased" for d in drafts):
                started.set()
                await asyncio.Future()
            return await append(cid, drafts, **kwargs)

        monkeypatch.setattr(store, "append", wait_for_write)

    before = await temp_db.get_conversation_by_id(cid)
    async with asyncio.timeout(3):
        task = asyncio.create_task(restart.plugin.compact(restart.event, ""))
        await started.wait()
        # A single stop must release the chat even when SQLite has another writer.
        async with temp_db.write_transaction():
            await restart.plugin.stop(
                MagicMock(unified_msg_origin=restart.event.unified_msg_origin)
            )
            await task
    assert (await temp_db.get_conversation_by_id(cid)).content == before.content
    restart.event.set_result.assert_not_called()


@pytest.mark.asyncio
async def test_new_preserves_history_and_late_writes(restart, temp_db, monkeypatch):
    await temp_db.initialize()
    selections = {}
    monkeypatch.setattr(
        conversation_mgr.sp,
        "session_put",
        AsyncMock(
            side_effect=lambda umo, key, value: selections.__setitem__(
                (umo, key), value
            ),
        ),
    )
    monkeypatch.setattr(
        conversation_mgr.sp,
        "session_get",
        AsyncMock(
            side_effect=lambda umo, key, default=None: selections.get(
                (umo, key), default
            ),
        ),
    )
    manager = conversation_mgr.ConversationManager(temp_db)
    restart.context.conversation_manager = manager
    umo = restart.event.unified_msg_origin
    history = [{"role": "user", "content": "Keep this history"}]
    old_id = await manager.new_conversation(
        umo, "qq", content=history, persona_id="persona"
    )
    await restart.plugin.new_conv(restart.event)
    new_id = await manager.get_curr_conversation_id(umo)
    assert new_id != old_id
    assert json.loads((await manager.get_conversation(umo, old_id)).history) == history
    new = await manager.get_conversation(umo, new_id)
    assert json.loads(new.history) == []
    assert new.persona_id == "persona"
    restored = conversation_mgr.ConversationManager(temp_db)
    assert await restored.get_curr_conversation_id(umo) == new_id
    # A request started earlier saves using its captured conversation ID.
    await manager.update_conversation(
        umo, old_id, history + [{"role": "assistant", "content": "Late reply"}]
    )
    assert json.loads((await manager.get_conversation(umo, new_id)).history) == []
    assert await manager.get_curr_conversation_id(umo) == new_id


@pytest.mark.asyncio
async def test_reset_clears_history_but_preserves_conversation_metadata(
    restart, temp_db, monkeypatch
):
    await temp_db.initialize()
    selections = {}
    monkeypatch.setattr(
        conversation_mgr.sp,
        "session_put",
        AsyncMock(
            side_effect=lambda umo, key, value: selections.__setitem__(
                (umo, key), value
            ),
        ),
    )
    monkeypatch.setattr(
        conversation_mgr.sp,
        "session_get",
        AsyncMock(
            side_effect=lambda umo, key, default=None: selections.get(
                (umo, key), default
            ),
        ),
    )
    manager = conversation_mgr.ConversationManager(temp_db)
    restart.context.conversation_manager = manager
    umo = restart.event.unified_msg_origin
    history = [{"role": "user", "content": "Clear this history"}]
    old_id = await manager.new_conversation(
        umo,
        "qq",
        content=history,
        title="Keep this title",
        persona_id="persona",
    )
    await temp_db.update_conversation(cid=old_id, token_usage=42)

    await restart.plugin.reset(restart.event)

    assert await manager.get_curr_conversation_id(umo) == old_id
    conversation = await manager.get_conversation(umo, old_id)
    assert conversation is not None
    assert json.loads(conversation.history) == []
    assert conversation.title == "Keep this title"
    assert conversation.persona_id == "persona"
    assert conversation.token_usage == 42


@pytest.mark.asyncio
async def test_update_conversation_clear_survives_concurrent_event(temp_db):
    await temp_db.initialize()
    conv = await temp_db.create_conversation(
        "umo", "qq", content=[{"role": "user", "content": "hi"}]
    )
    orig_append = temp_db.conversation_store.append

    async def interleave(cid, drafts, **kwargs):
        temp_db.conversation_store.append = orig_append
        await orig_append(cid, [{"type": "plugin.test.concurrent", "payload": {}}])
        return await orig_append(cid, drafts, **kwargs)

    temp_db.conversation_store.append = interleave
    updated = await temp_db.update_conversation(cid=conv.conversation_id, content=[])
    assert updated is not None and updated.content == []


@pytest.mark.asyncio
async def test_external_new_creates_local_conversation_and_keeps_old_record(
    restart, temp_db, monkeypatch
):
    await temp_db.initialize()
    selections = {}
    monkeypatch.setattr(
        conversation_mgr.sp,
        "session_put",
        AsyncMock(
            side_effect=lambda umo, key, value: selections.__setitem__(
                (umo, key), value
            ),
        ),
    )
    monkeypatch.setattr(
        conversation_mgr.sp,
        "session_get",
        AsyncMock(
            side_effect=lambda umo, key, default=None: selections.get(
                (umo, key), default
            ),
        ),
    )
    remove = AsyncMock()
    monkeypatch.setattr(commands.sp, "remove_async", remove)
    manager = conversation_mgr.ConversationManager(temp_db)
    restart.context.conversation_manager = manager
    restart.config["agent"]["runtime"] = "dify"
    umo = restart.event.unified_msg_origin
    history = [{"role": "user", "content": "Keep this record"}]
    old_id = await manager.new_conversation(
        umo,
        "qq",
        content=history,
        title="Old conversation",
        persona_id="persona",
    )

    await restart.plugin.new_conv(restart.event)

    new_id = await manager.get_curr_conversation_id(umo)
    assert new_id != old_id
    remove.assert_awaited_once_with(
        scope="umo",
        scope_id=umo,
        key="dify_conversation_id",
    )
    old = await manager.get_conversation(umo, old_id)
    new = await manager.get_conversation(umo, new_id)
    assert old is not None and new is not None
    assert json.loads(old.history) == history
    assert old.title == "Old conversation"
    assert new.persona_id == "persona"
    assert json.loads(new.history) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("entry", ["reset", "new_conv"])
async def test_restart_cleans_only_target_group_cache(restart, entry):
    cache = GroupChatContext(MagicMock(), restart.context)
    target = restart.event.unified_msg_origin
    other = "qq:GroupMessage:another-member_group"
    cache.raw_records[target].append("old target context")
    cache.raw_records[other].append("other context")
    core = CorePlugin.__new__(CorePlugin)
    core.group_chat_context = cache
    core.group_context_enabled = lambda event: True
    await getattr(restart.plugin, entry)(restart.event)
    assert target in cache.raw_records
    await core.after_message_sent(restart.event)
    assert target not in cache.raw_records
    assert list(cache.raw_records[other]) == ["other context"]


@pytest.mark.parametrize(
    ("entry", "description"),
    [
        ("reset", "Clear the context of the current conversation."),
        ("new_conv", "Create a new conversation."),
    ],
)
def test_restart_command_descriptions(restart_handlers, entry, description):
    assert restart_handlers[entry].desc == description


def test_config_preserves_isolation(tmp_path):
    path = tmp_path / "config.json"
    config = copy.deepcopy(DEFAULT_CONFIG)
    config["platform_settings"]["unique_session"] = True
    path.write_text(json.dumps(config), encoding="utf-8")
    loaded = AstrBotConfig(str(path))
    assert loaded["platform_settings"]["unique_session"] is True


@pytest.mark.parametrize("locale", ["zh-CN", "en-US", "ru-RU", "ja-JP"])
def test_restart_config_metadata_and_translations(locale):
    key = "allow_member_new_conversation"
    assert key not in DEFAULT_CONFIG["platform_settings"]
    assert (
        key
        not in CONFIG_METADATA_2["platform_group"]["metadata"]["platform_settings"][
            "items"
        ]
    )
    assert (
        f"platform_settings.{key}"
        not in CONFIG_METADATA_3["platform_group"]["metadata"]["general"]["items"]
    )
    path = (
        Path(__file__).resolve().parents[2]
        / "dashboard/src/i18n/locales"
        / locale
        / "features"
    )
    metadata = json.loads((path / "config-metadata.json").read_text(encoding="utf-8"))
    settings = metadata["platform_group"]["general"]["platform_settings"]
    assert key not in settings
    assert settings["unique_session"]["description"]
    assert settings["unique_session"]["hint"]
    if locale == "zh-CN":
        assert (
            settings["unique_session"]["hint"]
            == CONFIG_METADATA_3["platform_group"]["metadata"]["general"]["items"][
                "platform_settings.unique_session"
            ]["hint"]
        )
    permissions = json.loads((path / "command.json").read_text(encoding="utf-8-sig"))[
        "permission"
    ]
    assert permissions["groupAdmin"]
    assert permissions["groupAdminHint"]
    assert permissions["followIsolation"]
    assert permissions["followIsolationHint"]
    assert permissions["adminHint"]


@pytest.mark.parametrize(("locale", "language"), [("zh-CN", "zh"), ("en-US", "en")])
def test_restart_docs_use_current_permission_labels(locale, language):
    root = Path(__file__).resolve().parents[2]
    translations = json.loads(
        (
            root / "dashboard/src/i18n/locales" / locale / "features/command.json"
        ).read_text(encoding="utf-8-sig")
    )
    guide = (root / "docs" / language / "use/command.md").read_text(encoding="utf-8")
    for key in ("everyone", "admin", "groupAdmin", "followIsolation"):
        assert translations["permission"][key] in guide
    assert translations["filters"]["showSystemPlugins"] in guide
    assert "allow_member_new_conversation" not in guide
    assert "Allow Non-Administrators to Start Group Conversations" not in guide
    assert "允许非管理员在群聊中新建对话" not in guide
    if language == "zh":
        assert "清空当前对话的上下文" in guide
        assert "创建并切换到一个新对话" in guide
        assert "执行相同的新建对话流程" not in guide
    else:
        assert "Clear the context of the current conversation." in guide
        assert "Create and switch to a new conversation." in guide
        assert "use the same restart flow" not in guide
