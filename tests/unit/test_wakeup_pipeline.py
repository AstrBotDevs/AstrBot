"""Wakeup regressions using the real bus, pipeline, request collector, and runner."""

import asyncio
import copy
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
import pytest_asyncio
from mcp.types import (
    BlobResourceContents,
    CallToolResult,
    EmbeddedResource,
    ImageContent,
    TextContent,
)
from opentelemetry.trace import format_trace_id, get_current_span

from astrbot.builtin_stars.builtin_commands.commands.conversation import (
    ConversationCommands,
)
from astrbot.core.agent.run_context import ContextWrapper
from astrbot.core.agent.runtime import AgentSessionRef
from astrbot.core.agent.tool_image_cache import tool_image_cache
from astrbot.core.agent_service import AgentService
from astrbot.core.agent_wakeup import wake_main_agent
from astrbot.core.astr_agent_runtime import AstrAgentRuntime
from astrbot.core.astr_agent_runtime.hooks import ChatCallbacks
from astrbot.core.astr_agent_runtime.main_agent import MainAgentBuildResult, settlement
from astrbot.core.astr_agent_runtime.main_agent import builder as native_builder
from astrbot.core.astr_agent_runtime.main_agent.request import prepare_request
from astrbot.core.astr_agent_runtime.runner import AgentRunner
from astrbot.core.astr_agent_runtime.subagents.service import SubAgentService
from astrbot.core.config.default import DEFAULT_CONFIG
from astrbot.core.event_bus import EventBus
from astrbot.core.log import _log_context
from astrbot.core.message.message_event_result import MessageChain
from astrbot.core.pipeline.context import PipelineContext
from astrbot.core.pipeline.process_stage.method.agent_sub_stages import internal
from astrbot.core.pipeline.scheduler import PipelineScheduler
from astrbot.core.platform.agent_wakeup_event import AgentWakeupEvent
from astrbot.core.platform.astr_message_event import (
    AstrMessageEvent,
    current_message_event,
)
from astrbot.core.platform.astrbot_message import AstrBotMessage, MessageMember
from astrbot.core.platform.message_type import MessageType
from astrbot.core.platform.platform_metadata import PlatformMetadata
from astrbot.core.provider.entities import LLMResponse
from astrbot.core.provider.func_tool_manager import FunctionToolManager
from astrbot.core.star.star_handler import star_handlers_registry
from astrbot.core.utils import trace as trace_module


@pytest.fixture(autouse=True)
def isolate_star_handlers():
    """Keep handlers registered by other test modules out of the offline pipeline.

    Importing a star class in a test registers its unbound handlers globally;
    without plugin activation the pipeline must not dispatch them.
    """
    handlers = list(star_handlers_registry)
    star_handlers_registry.clear()
    try:
        yield
    finally:
        star_handlers_registry.clear()
        for handler in handlers:
            star_handlers_registry.append(handler)


@pytest_asyncio.fixture
async def runtime(monkeypatch):
    """Wire real execution components to an offline provider and in-memory history.

    Args:
        monkeypatch: Patch manager for external services and background metrics.

    Yields:
        Controls for provider execution, delivery, and pipeline completion.
    """
    config = copy.deepcopy(DEFAULT_CONFIG)
    config["provider_settings"]["streaming_response"] = False
    config["provider_settings"]["wake_prefix"] = "/llm "
    config["provider_settings"]["datetime_system_prompt"] = False
    config["platform_settings"]["unique_session"] = True
    config["admins_id"] = ["astrbot"]
    conversation = SimpleNamespace(cid="conversation", history="[]", token_usage=0)
    queue = asyncio.Queue()
    metadata = PlatformMetadata(id="target", name="aiocqhttp", description="Target")
    control = SimpleNamespace(
        started=asyncio.Event(),
        gate=asyncio.Event(),
        cleaned=asyncio.Event(),
        requests=[],
        events=[],
        deliver=False,
        fail=False,
    )
    control.gate.set()

    async def save(*args, **kwargs):
        conversation.history = json.dumps(kwargs["history"])

    async def get_conversation(umo, cid):
        conversation.cid = cid
        conversation.user_id = umo
        return conversation

    context = SimpleNamespace(
        get_event_queue=lambda: queue,
        get_platform_inst=lambda _: SimpleNamespace(meta=lambda: metadata),
        get_config=lambda **_: config,
        get_locale=AsyncMock(return_value=config["platform_settings"].get("locale", "zh-CN")),
        astrbot_config_mgr=SimpleNamespace(
            _create_message_config=lambda _: (copy.deepcopy(config), frozenset())
        ),
        conversation_manager=SimpleNamespace(
            get_curr_conversation_id=AsyncMock(return_value=conversation.cid),
            get_conversation=AsyncMock(side_effect=get_conversation),
            update_conversation=AsyncMock(side_effect=save),
        ),
        get_using_tts_provider_async=AsyncMock(return_value=None),
        get_llm_tool_manager=lambda: FunctionToolManager(),
        send_message=AsyncMock(return_value=True),
    )

    async def read_history(cid, *, main_only=False):
        event = current_message_event.get()
        umo = event.unified_msg_origin if event else conversation.user_id
        record = await context.conversation_manager.get_conversation(umo, cid)
        if record is None:
            return None
        return SimpleNamespace(
            **vars(record),
            conversation_id=record.cid,
            umo=record.user_id,
            content=json.loads(record.history),
        )

    async def read_execution(cid):
        record = await read_history(cid)
        return (record, None) if record is not None else None

    context.conversation_manager.db = SimpleNamespace(
        get_conversation_by_id=AsyncMock(side_effect=read_history),
        conversation_store=SimpleNamespace(
            get_metadata=AsyncMock(side_effect=read_history),
            read_for_execution=AsyncMock(side_effect=read_execution),
        ),
    )
    context.conversation_manager.to_legacy_conversation = lambda record: record

    async def respond(**kwargs):
        assert current_message_event.get() is None
        event = control.events[-1]
        assert _log_context.get().platform_id == event.get_platform_id()
        assert (
            format_trace_id(get_current_span().get_span_context().trace_id)
            == event.trace.trace_id
        )
        control.requests.append(kwargs["contexts"])
        control.started.set()
        try:
            await control.gate.wait()
            return LLMResponse(
                role="err" if control.fail else "assistant",
                completion_text=f"Reply {len(control.requests)}",
            )
        finally:
            control.cleaned.set()

    async def respond_stream(**kwargs):
        response = await respond(**kwargs)
        if response.role != "err":
            for text in ("Reply ", str(len(control.requests))):
                yield LLMResponse(role="assistant", completion_text=text, is_chunk=True)
        yield response

    provider = SimpleNamespace(
        provider_config={"id": "offline", "modalities": ["text"]},
        get_model=lambda: "offline",
        meta=lambda: SimpleNamespace(type="test"),
        text_chat=respond,
        text_chat_stream=respond_stream,
    )

    async def build(
        *, event, plugin_context, config, req=None, collected_input=None, **kwargs
    ):
        prepared = await prepare_request(
            event, plugin_context, config, provider, req, collected_input
        )
        assert prepared is not None
        control.events.append(event)

        class Hooks(ChatCallbacks):
            async def on_llm_response(self, run_context, llm_response):
                if control.deliver:
                    await event.send(MessageChain().message("Explicit delivery"))

        runner = AgentRunner()
        await runner.reset(
            provider=provider,
            request=prepared.request,
            run_context=ContextWrapper(context=None),
            tool_executor=MagicMock(),
            agent_hooks=Hooks(SimpleNamespace(context=plugin_context, event=event)),
            streaming=config.streaming_response,
        )
        return MainAgentBuildResult(runner, prepared.request, provider)

    monkeypatch.setattr(native_builder, "build_main_agent", build)
    monkeypatch.setattr(settlement.Metric, "upload", AsyncMock())
    monkeypatch.setattr(trace_module, "is_trace_enabled", lambda: True)
    monkeypatch.setattr(
        trace_module,
        "get_trace_store",
        lambda *_: SimpleNamespace(append=lambda *args, **kwargs: True),
    )
    monkeypatch.setattr(trace_module, "_get_log_broker", lambda: None)
    subagents = MagicMock(spec=SubAgentService)
    subagents.store = MagicMock()
    subagents.store.find_native_conversation.return_value = None
    native = AstrAgentRuntime(context)
    runtimes = {"astrbot": native}
    context.agent = AgentService(context, runtimes)
    context.agent.subagents = subagents
    scheduler = PipelineScheduler(
        PipelineContext(
            config, SimpleNamespace(context=context), "profile", agent_runtimes=runtimes
        )
    )
    await scheduler.initialize()
    bus = EventBus(
        queue,
        {"profile": scheduler},
        SimpleNamespace(get_conf_info=lambda _: {"id": "profile"}),
    )
    dispatcher = asyncio.create_task(bus.dispatch())

    async def drain():
        while not queue.empty() or bus._pending_tasks:
            await asyncio.sleep(0)
            await asyncio.gather(*list(bus._pending_tasks), return_exceptions=True)

    control.native = native
    control.context, control.conversation = context, conversation
    control.bus, control.scheduler, control.drain = bus, scheduler, drain
    control.agent_stage = next(
        s for s in scheduler.stages if type(s).__name__ == "ProcessStage"
    ).agent_sub_stage.agent_sub_stage
    yield control
    dispatcher.cancel()
    pending = [dispatcher, *bus._pending_tasks]
    for task in pending:
        task.cancel()
    await asyncio.gather(*pending, return_exceptions=True)
    await native.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["cron", "background_task", "plugin"])
async def test_wakeup_output_policy_preserves_explicit_sends_and_history(runtime, source):
    """Keep explicit sends and history when automatic replies are disabled.

    Args:
        runtime: Real pipeline and offline model host.
        source: Mechanism initiating the wakeup.
    """
    runtime.deliver = True
    history = [{"role": "user", "content": "Existing context"}]
    runtime.conversation.history = json.dumps(history)
    umo = "target:GroupMessage:user_group"
    await wake_main_agent(
        runtime.context, umo=umo, user_prompt="Continue", source=source
    )
    await asyncio.wait_for(runtime.drain(), 1)
    event = runtime.events[0]
    assert event.unified_msg_origin == umo
    assert event.role == "member"
    assert event.get_self_id() == "astrbot"
    assert event.get_sender_id() == "user_group"
    assert event.get_extra("provider_request").conversation.cid == "conversation"
    assert event.get_extra("provider_request").prompt == "Continue"
    assert runtime.requests[0][0] == history[0]
    assert json.loads(runtime.conversation.history) == history + [
        {"role": "user", "content": [{"type": "text", "text": "Continue"}]},
        {"role": "assistant", "content": [{"type": "text", "text": "Reply 1"}]},
    ]
    delivered_texts = [
        call.args[1].get_plain_text()
        for call in runtime.context.send_message.await_args_list
    ]
    assert delivered_texts == ["Explicit delivery"] + (
        ["Reply 1"] if source == "plugin" else []
    )
    assert event.trace._summary["state"] == "completed"
    assert not event.trace._summary["has_errors"]
    assert current_message_event.get() is None and _log_context.get() is None


@pytest.mark.asyncio
async def test_wakeup_runs_normal_whitelist_check(runtime):
    """Reject a target before constructing an agent when the allowlist denies it."""
    stage = next(
        s for s in runtime.scheduler.stages if type(s).__name__ == "WhitelistCheckStage"
    )
    stage.enable_whitelist_check = True
    stage.whitelist = ["another:FriendMessage:user"]
    await wake_main_agent(
        runtime.context,
        umo="target:FriendMessage:user",
        user_prompt="Run",
        source="plugin",
    )
    await asyncio.wait_for(runtime.drain(), 1)
    assert not runtime.events
    runtime.context.conversation_manager.get_conversation.assert_not_awaited()


@pytest.mark.asyncio
async def test_targetless_cron_isolation_and_explicit_cron_checks(runtime):
    """Isolate targetless cron sessions from real adapters while guarding explicit targets."""
    from astrbot.core.astr_agent_runtime.tools.message_tools import (
        SendMessageToUserTool,
    )

    stage = next(
        s for s in runtime.scheduler.stages if type(s).__name__ == "WhitelistCheckStage"
    )
    stage.enable_whitelist_check = True
    stage.whitelist = {"another:FriendMessage:user"}

    # Missing adapter fails for explicit targets; targetless rejects non-cron UMOs.
    runtime.context.get_platform_inst = lambda _: None
    with pytest.raises(ValueError, match="Platform adapter 'cron' not found"):
        await wake_main_agent(
            runtime.context,
            umo="cron:GroupMessage:unlisted",
            user_prompt="Explicit missing",
            source="cron",
            source_id="job-explicit",
            role="member",
        )
    with pytest.raises(ValueError, match="Targetless wakeups require"):
        await wake_main_agent(
            runtime.context,
            umo="qq:GroupMessage:123",
            user_prompt="Bad targetless",
            source="cron",
            source_id="job-bad",
            role="admin",
            targetless=True,
        )

    # Targetless cron runs cleanly when no adapter exists and whitelist is enabled.
    umo = "cron:OtherMessage:job-1"
    await wake_main_agent(
        runtime.context,
        umo=umo,
        user_prompt="Run without adapter",
        source="cron",
        source_id="job-1",
        role="admin",
        targetless=True,
    )
    await asyncio.wait_for(runtime.drain(), 1)
    assert len(runtime.events) == 1
    assert runtime.events[0].unified_msg_origin == umo

    # A colliding real adapter named "cron" must still enforce whitelist for explicit jobs,
    # and stopping it must not block targetless cron jobs or receive their deliveries.
    colliding_meta = PlatformMetadata(name="aiocqhttp", description="real", id="cron")
    runtime.context.get_platform_inst = lambda pid: (
        SimpleNamespace(meta=lambda: colliding_meta) if pid == "cron" else None
    )
    await wake_main_agent(
        runtime.context,
        umo="cron:GroupMessage:unlisted",
        user_prompt="Explicit unlisted",
        source="cron",
        source_id="job-explicit",
        role="member",
    )
    await asyncio.wait_for(runtime.drain(), 1)
    assert len(runtime.events) == 1

    runtime.bus.stopped_platforms.add("cron")
    await wake_main_agent(
        runtime.context,
        umo=umo,
        user_prompt="Run independently",
        source="cron",
        source_id="job-1",
        role="admin",
        targetless=True,
    )
    await asyncio.wait_for(runtime.drain(), 1)

    assert len(runtime.events) == 2
    event = runtime.events[-1]
    assert event.targetless is True and event.platform_meta.name == "cron"
    await event.send(MessageChain().message("Should not deliver"))
    tool_ctx = ContextWrapper(
        context=SimpleNamespace(context=runtime.context, event=event)
    )
    tool_res = await SendMessageToUserTool().call(
        tool_ctx, messages=[{"type": "text", "text": "hi"}]
    )
    assert "no default delivery target" in tool_res
    runtime.context.send_message.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("follow_up", ["wakeup", "user_message"])
async def test_wakeup_queues_while_a_user_message_steers(runtime, follow_up):
    """Only a user follow-up preempts model generation on the active turn."""
    runtime.gate.clear()
    message = AstrBotMessage()
    message.type = MessageType.FRIEND_MESSAGE
    message.self_id = "bot"
    message.sender = MessageMember(user_id="alice")
    message.message = []
    first = AstrMessageEvent(
        "/llm First input",
        message,
        PlatformMetadata(id="target", name="aiocqhttp", description="Target"),
        "user",
    )
    await runtime.context.get_event_queue().put(first)
    await asyncio.wait_for(runtime.started.wait(), 1)
    if follow_up == "wakeup":
        await asyncio.wait_for(
            wake_main_agent(
                runtime.context,
                umo=first.unified_msg_origin,
                user_prompt="Next input",
                source="background_task",
            ),
            1,
        )
        for _ in range(20):
            await asyncio.sleep(0)
        assert not runtime.cleaned.is_set()
    else:
        steering = AstrMessageEvent(
            "Next input", copy.deepcopy(message), first.platform_meta, "user"
        )
        await runtime.context.get_event_queue().put(steering)
        await asyncio.wait_for(runtime.cleaned.wait(), 1)
    runtime.gate.set()
    await asyncio.wait_for(runtime.drain(), 1)
    assert len(runtime.requests) == 2
    earlier_reply = {
        "role": "assistant",
        "content": [{"type": "text", "text": "Reply 1"}],
    }
    assert (earlier_reply in runtime.requests[1]) == (follow_up == "wakeup")
    model_input = runtime.requests[1][-1]
    assert model_input["role"] == "user"
    assert model_input["content"][0] == {"type": "text", "text": "Next input"}
    reminders = model_input["content"][1:]
    if follow_up == "wakeup":
        assert reminders == []
    else:
        assert len(reminders) == 1
        assert "a steer for the current turn" in reminders[0]["text"]
    assert len(runtime.events) == (2 if follow_up == "wakeup" else 1)
    history = json.loads(runtime.conversation.history)
    assert history[-2]["content"] == [{"type": "text", "text": "Next input"}]
    assert history[-1]["content"] == [{"type": "text", "text": "Reply 2"}]


@pytest.mark.asyncio
async def test_follow_up_mode_queue_does_not_steer_the_active_turn(runtime, monkeypatch):
    """Use the UMO's queue mode and do not run inputs above its waiting limit."""
    monkeypatch.setattr(internal, "_MAX_PENDING_QUEUE_TURNS", 1)
    runtime.gate.clear()
    message = AstrBotMessage()
    message.type = MessageType.FRIEND_MESSAGE
    message.self_id = "bot"
    message.sender = MessageMember(user_id="alice")
    message.message = []
    first = AstrMessageEvent(
        "/llm First input",
        message,
        PlatformMetadata(id="target", name="aiocqhttp", description="Target"),
        "user",
    )
    umo = first.unified_msg_origin
    config_manager = runtime.context.astrbot_config_mgr
    create_snapshot = config_manager._create_message_config

    def snapshot_for_umo(target):
        snapshot, override_paths = create_snapshot(target)
        if target == umo:
            snapshot["agent"]["config"]["misc"]["follow_up_mode"] = "queue"
        return snapshot, override_paths

    config_manager._create_message_config = snapshot_for_umo
    assert (
        runtime.agent_stage.ctx.astrbot_config["agent"]["config"]["misc"][
            "follow_up_mode"
        ]
        == "steer"
    )
    await runtime.context.get_event_queue().put(first)
    await asyncio.wait_for(runtime.started.wait(), 1)
    chat = await runtime.context.agent.find_active_chat(runtime.events[-1], "astrbot")
    assert chat is not None
    active = chat.turn
    steer = MagicMock(wraps=active.steer)
    active.steer = steer
    queued = AstrMessageEvent(
        "/llm Next input", copy.deepcopy(message), first.platform_meta, "user"
    )
    await runtime.context.get_event_queue().put(queued)

    for _ in range(1000):
        if steer.called or active.session.pending_turn_count:
            break
        await asyncio.sleep(0)
    else:
        pytest.fail("The queued input was not processed")
    steer.assert_not_called()
    assert not runtime.cleaned.is_set()
    assert active.session.pending_turn_count == 1

    overflow = AstrMessageEvent(
        "/llm Overflow", copy.deepcopy(message), first.platform_meta, "user"
    )
    overflow_finished = asyncio.Event()
    overflow.stop_typing = AsyncMock(side_effect=overflow_finished.set)
    overflow.send = AsyncMock()
    await runtime.context.get_event_queue().put(overflow)
    await asyncio.wait_for(overflow_finished.wait(), 1)
    overflow.send.assert_not_awaited()
    assert active.session.pending_turn_count == 1
    steer.assert_not_called()

    runtime.gate.set()
    await asyncio.wait_for(runtime.drain(), 1)
    assert len(runtime.requests) == 2
    assert {
        "role": "assistant",
        "content": [{"type": "text", "text": "Reply 1"}],
    } in runtime.requests[1]
    assert runtime.requests[1][-1]["content"] == [
        {"type": "text", "text": "Next input"}
    ]
    assert len(runtime.events) == 2
    history = json.loads(runtime.conversation.history)
    assert history[-2]["content"] == [{"type": "text", "text": "Next input"}]
    assert history[-1]["content"] == [{"type": "text", "text": "Reply 2"}]


@pytest.mark.asyncio
async def test_platform_stop_cancels_the_wakeup_provider_and_preserves_history(runtime):
    """Finish provider cleanup through the ordinary event-bus cancellation path."""
    runtime.gate.clear()
    await wake_main_agent(
        runtime.context,
        umo="target:FriendMessage:user",
        user_prompt="Run",
        source="cron",
    )
    await asyncio.wait_for(runtime.started.wait(), 1)
    await runtime.bus.stop_platform("target")
    assert runtime.cleaned.is_set()
    assert not runtime.bus._pending_tasks
    runtime.context.conversation_manager.update_conversation.assert_not_awaited()


@pytest.mark.asyncio
async def test_switching_conversations_does_not_steer_the_previous_active_turn(runtime):
    umo = "target:FriendMessage:user"
    runtime.gate.clear()
    await wake_main_agent(runtime.context, umo=umo, user_prompt="First", source="cron")
    await asyncio.wait_for(runtime.started.wait(), 1)
    chat = await runtime.context.agent.find_active_chat(runtime.events[-1], "astrbot")
    assert chat is not None
    active = chat.turn
    active.steer = MagicMock(side_effect=AssertionError("Wrong conversation"))
    second = SimpleNamespace(
        cid="second",
        user_id=umo,
        token_usage=0,
        history=json.dumps([{"role": "user", "content": "Second history"}]),
    )
    conversations = {"conversation": runtime.conversation, "second": second}
    manager = runtime.context.conversation_manager
    manager.get_curr_conversation_id.return_value = "second"
    manager.get_conversation.side_effect = lambda source, cid: conversations[cid]

    async def save(source, cid, **kwargs):
        conversations[cid].history = json.dumps(kwargs["history"])

    manager.update_conversation.side_effect = save
    await wake_main_agent(runtime.context, umo=umo, user_prompt="Next", source="cron")
    runtime.gate.set()
    await asyncio.wait_for(runtime.drain(), 1)
    active.steer.assert_not_called()
    assert runtime.requests[1][0] == {"role": "user", "content": "Second history"}
    assert "Second history" not in runtime.conversation.history
    assert "First" not in second.history


@pytest.mark.asyncio
@pytest.mark.parametrize("streaming", [False, True])
async def test_wakeup_failure_is_traced_and_delivered(runtime, streaming):
    """Deliver the provider error while retaining the failed trace and history."""
    runtime.fail = True
    runtime.agent_stage.streaming_response = streaming
    await wake_main_agent(
        runtime.context,
        umo="target:FriendMessage:user",
        user_prompt="Run",
        source="plugin",
    )
    await asyncio.wait_for(runtime.drain(), 1)
    assert runtime.events[0].trace._summary["has_errors"]
    runtime.context.send_message.assert_awaited_once()
    assert (
        runtime.context.send_message.await_args.args[1].get_plain_text()
        == "LLM 响应错误: Reply 1"
    )
    runtime.context.conversation_manager.update_conversation.assert_not_awaited()


@pytest.mark.asyncio
async def test_targeted_wakeup_queues_on_its_parent_after_conversation_switch(runtime):
    umo = "target:FriendMessage:user"
    runtime.gate.clear()
    await wake_main_agent(runtime.context, umo=umo, user_prompt="First", source="cron")
    await asyncio.wait_for(runtime.started.wait(), 1)
    chat = await runtime.context.agent.find_active_chat(runtime.events[-1], "astrbot")
    assert chat is not None
    parent = chat.turn
    parent.steer = MagicMock(
        side_effect=AssertionError("Fallback must queue a new turn")
    )
    other = SimpleNamespace(cid="other", user_id=umo, history="[]", token_usage=0)
    conversations = {"conversation": runtime.conversation, "other": other}
    runtime.context.conversation_manager.get_curr_conversation_id.return_value = "other"
    runtime.context.conversation_manager.get_conversation.side_effect = (
        lambda source, cid: conversations.get(cid)
    )
    await wake_main_agent(
        runtime.context,
        umo=umo,
        user_prompt="Child result",
        source="background_task",
        agent_session=AgentSessionRef("astrbot", "conversation"),
    )
    runtime.gate.set()
    await asyncio.wait_for(runtime.drain(), 1)
    parent.steer.assert_not_called()
    assert len(runtime.requests) == 2
    assert {
        "role": "assistant",
        "content": [{"type": "text", "text": "Reply 1"}],
    } in runtime.requests[1]
    assert "Child result" in runtime.conversation.history
    assert other.history == "[]"
    assert (
        runtime.context.conversation_manager.get_curr_conversation_id.return_value
        == "other"
    )


@pytest.mark.asyncio
async def test_model_chunk_hook_observes_live_deltas_only(runtime, monkeypatch):
    """Observe a streamed reply without replaying the final or a later non-streamed reply."""
    from functools import partial

    from astrbot.api.event import filter as event_filter
    from astrbot.api.provider import LLMChunk
    from astrbot.core.star.star import StarMetadata, star_map

    seen = []

    class Observer:
        @event_filter.on_llm_chunk()
        async def observe(self, event, chunk: LLMChunk):
            seen.append(chunk)

    handler = next(iter(star_handlers_registry))
    handler.handler = partial(handler.handler, Observer())
    monkeypatch.setitem(star_map, __name__, StarMetadata(name="observer"))
    for streaming in (True, False):
        message = AstrBotMessage()
        message.type = MessageType.FRIEND_MESSAGE
        message.self_id = "bot"
        message.sender = MessageMember(user_id="alice")
        message.message = []
        event = AstrMessageEvent(
            "/llm Continue",
            message,
            runtime.context.get_platform_inst("target").meta(),
            "user",
        )
        event.set_extra("enable_streaming", streaming)
        await runtime.context.get_event_queue().put(event)
        await asyncio.wait_for(runtime.drain(), 2)
        assert seen == [LLMChunk("Reply "), LLMChunk("1")]
    assert "Reply 2" in runtime.conversation.history


@pytest.mark.asyncio
async def test_waiting_hook_streaming_override_is_resolved_after_admission(
    runtime, monkeypatch
):
    """Preserve waiting hooks that change this input's output preferences.

    Args:
        runtime: Real pipeline and offline model host.
        monkeypatch: Core hook and native builder patch manager.
    """
    from astrbot.core.pipeline import context_utils
    from astrbot.core.star.star_handler import EventType

    original = native_builder.build_main_agent
    streaming = []

    async def hook(event, kind, *args):
        if kind == EventType.OnWaitingLLMRequestEvent:
            event.set_extra("enable_streaming", True)
        return False

    async def build(**kwargs):
        streaming.append(kwargs["config"].streaming_response)
        return await original(**kwargs)

    monkeypatch.setattr(context_utils, "call_event_hook", hook)
    monkeypatch.setattr(native_builder, "build_main_agent", build)
    await wake_main_agent(
        runtime.context,
        umo="target:FriendMessage:alice",
        user_prompt="Continue",
        source="plugin",
    )
    await asyncio.wait_for(runtime.drain(), 1)
    assert streaming == [True]


@pytest.mark.asyncio
async def test_sdk_handle_keeps_permissions_and_follow_up_under_core_admission(runtime):
    """Expose session status without exposing raw input submission."""
    from astrbot.api.agents import PlainInput
    from astrbot.core.platform.message_session import MessageSession

    umo = "target:FriendMessage:user"
    context = runtime.context
    service = AgentService(context, {"astrbot": runtime.native})
    source = AgentWakeupEvent(
        context=context,
        session=MessageSession.from_str(umo),
        platform_meta=context.get_platform_inst("target").meta(),
        source="plugin",
        prompt="Continue",
        role="admin",
    )
    source.set_extra("_api_key_allow_admin_role", False)
    run = await service.run_turn(
        umo=umo,
        input_message=[PlainInput(text="First input")],
        send_to_user=False,
        source_event=source,
    )
    assert not hasattr(run, "runtime_turn")
    session = await run.get_session()
    assert not hasattr(session, "run_turn")
    assert session.ref == AgentSessionRef("astrbot", "conversation")
    assert (await asyncio.wait_for(run.result(), 1)).text == "Reply 1"
    assert runtime.events[0].role == "member"

    context.get_config()["provider_settings"]["enable"] = False
    follow_up = await run.follow_up(input_message=[PlainInput(text="Second input")])
    assert (await follow_up.get_session()).ref == session.ref
    assert (await asyncio.wait_for(follow_up.result(), 1)).reason == "skipped"
    assert len(runtime.requests) == 1


@pytest.mark.asyncio
async def test_empty_background_tool_result_reaches_model(
    runtime: SimpleNamespace,
) -> None:
    await wake_main_agent(
        runtime.context,
        umo="target:FriendMessage:alice",
        user_prompt="Review the background result.",
        source="background_task",
        tool_result=(
            "lookup",
            CallToolResult(content=[TextContent(type="text", text="")]),
        ),
    )
    await asyncio.wait_for(runtime.drain(), 3)
    (request,) = runtime.requests
    assert "The tool returned no content." in request[-1]["content"][-1]["text"]


@pytest.mark.asyncio
@pytest.mark.parametrize("vision", [False, True])
async def test_background_output_uses_normal_overflow_and_image_handling(
    runtime, monkeypatch, tmp_path, database, vision
):
    """Typed wakeup output follows the foreground storage and modality policy."""
    from astrbot.core.agent.conversation_events import ConversationEventWriter

    original = native_builder.build_main_agent
    store = database.conversation_store
    conversation = await store.create(umo="target:FriendMessage:alice", platform_id="target")
    writer = ConversationEventWriter(store, await store.read(conversation.conversation_id))

    async def build(**kwargs):
        result = await original(**kwargs)
        runner = result.agent_runner
        runner.tool_result_overflow_dir = str(tmp_path)
        runner.read_tool = SimpleNamespace(name="astrbot_file_read_tool")
        runner.TOOL_RESULT_MAX_ESTIMATED_TOKENS = 100
        runner.TOOL_RESULT_PREVIEW_MAX_ESTIMATED_TOKENS = 20
        result.provider.provider_config["modalities"] = (
            ["text", "image"] if vision else ["text"]
        )
        runner._conversation_event_sink = writer.consume
        result.conversation_events = writer
        return result

    monkeypatch.setattr(native_builder, "build_main_agent", build)
    monkeypatch.setattr(tool_image_cache, "_cache_dir", str(tmp_path / "images"))
    image_data = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jRZkAAAAASUVORK5CYII="
    output = "large background output " * 1000
    await wake_main_agent(
        runtime.context,
        umo="target:FriendMessage:alice",
        user_prompt="A background task completed. Review its output.",
        source="background_task",
        source_id="background-test",
        tool_result=(
            "slow_tool",
            CallToolResult(
                content=[
                    TextContent(type="text", text=output),
                    ImageContent(type="image", data=image_data, mimeType="image/png"),
                    EmbeddedResource(
                        type="resource",
                        resource=BlobResourceContents(
                            uri="file:///result.png",
                            blob=image_data,
                            mimeType="image/png",
                        ),
                    ),
                ]
            ),
        ),
    )
    await asyncio.wait_for(runtime.drain(), 3)
    assert len(runtime.requests) == 1
    files = list(tmp_path.glob("background-test_*.txt"))
    assert len(files) == 1
    saved = files[0].read_text(encoding="utf-8")
    assert saved.startswith(output)
    assert "Image returned and cached at path=" in saved
    assert image_data not in saved
    assert len(list((tmp_path / "images").glob("*.png"))) == 2
    contexts = runtime.requests[0]
    user_messages = [message for message in contexts if message["role"] == "user"]
    assert len(user_messages) == 1
    assert "A background task completed." in user_messages[0]["content"][0]["text"]
    text_parts, image_parts = [], []
    for message in contexts:
        content = message.get("content", "")
        if isinstance(content, str):
            text_parts.append(content)
        else:
            for part in content or []:
                if part.get("type") == "text":
                    text_parts.append(part["text"])
                elif part.get("type") == "image_url":
                    image_parts.append(part)
    text = "\n".join(text_parts)
    assert str(files[0]) in text
    assert "Use `astrbot_file_read_tool` to inspect it." in text
    assert output not in text
    assert image_data not in text
    assert len(image_parts) == (2 if vision else 0)
    if vision:
        assert all(
            part["image_url"]["url"].endswith(image_data) for part in image_parts
        )
    history = (await store.read(conversation.conversation_id)).messages
    saved_users = [message for message in history if message["role"] == "user"]
    assert saved_users == user_messages
    assert output not in json.dumps(history)
    events = await store.events(conversation.conversation_id)
    assert not any(event.type == "context.rebased" for event in events)
    assert sum(
        event.type == "message.appended" and event.payload["message"]["role"] == "user"
        for event in events
    ) == 1


def _message_event(name: str, session_id: str = "user") -> AstrMessageEvent:
    """Build an ordinary private message that asks the main agent for a reply."""
    message = AstrBotMessage()
    message.type = MessageType.FRIEND_MESSAGE
    message.self_id = "bot"
    message.sender = MessageMember(user_id="alice")
    message.message = []
    return AstrMessageEvent(
        f"/llm {name}",
        message,
        PlatformMetadata(id="target", name="aiocqhttp", description="Target"),
        session_id,
    )


async def _submit_reply(runtime, name, deliver, session_id="user"):
    """Run one model turn to completion without waiting for platform delivery."""
    event = _message_event(name, session_id)

    async def send(_chain):
        await deliver(name)

    async def send_streaming(chains, _use_fallback=False):
        async for _ in chains:
            pass
        await deliver(name)

    event.send = send
    event.send_streaming = send_streaming
    # Capture the active turn while the offline provider is paused. Its result
    # tells us exactly when generation has finished, even for a queued reply.
    runtime.started.clear()
    runtime.gate.clear()
    await runtime.context.get_event_queue().put(event)
    await runtime.started.wait()
    chat = await runtime.context.agent.find_active_chat(event, "astrbot")
    assert chat is not None
    runtime.gate.set()
    await chat.turn.result()
    return event


@pytest.mark.asyncio
@pytest.mark.parametrize("streaming", [False, True])
async def test_reply_waits_until_the_previous_reply_is_delivered(runtime, streaming):
    """The same chat can generate the next reply while other chats deliver."""
    runtime.agent_stage.streaming_response = streaming
    runtime.context.conversation_manager.get_curr_conversation_id = AsyncMock(
        side_effect=lambda umo: f"conversation of {umo}"
    )
    sending, release, other_sent = asyncio.Event(), asyncio.Event(), asyncio.Event()
    delivered = []

    async def deliver(name):
        if name == "first":
            sending.set()
            await release.wait()
        delivered.append(name)
        if name == "other":
            other_sent.set()

    async with asyncio.timeout(5):
        await _submit_reply(runtime, "first", deliver)
        await sending.wait()
        await _submit_reply(runtime, "second", deliver)
        await _submit_reply(runtime, "other", deliver, "another-user")
        await other_sent.wait()
        assert delivered == ["other"]
        release.set()
        await runtime.drain()
    assert delivered == ["other", "first", "second"]


@pytest.mark.asyncio
@pytest.mark.parametrize("ending", ["delivery_error", "cancelled"])
async def test_unfinished_delivery_does_not_block_later_replies(runtime, ending):
    """Release the current sender and remove a cancelled waiter from the queue."""
    runtime.agent_stage.streaming_response = True
    sending, release, delivered = asyncio.Event(), asyncio.Event(), []

    async def deliver(name):
        if name == "first":
            sending.set()
            await release.wait()
            raise ConnectionError("platform disconnected")
        delivered.append(name)

    async with asyncio.timeout(5):
        first = await _submit_reply(runtime, "first", deliver)
        await sending.wait()
        second = await _submit_reply(runtime, "second", deliver)
        await _submit_reply(runtime, "third", deliver)
        assert delivered == []
        if ending == "cancelled":
            tasks = {event: task for task, event in runtime.bus._pending_tasks.items()}
            tasks[second].cancel()
            tasks[first].cancel()
        else:
            release.set()
        await runtime.drain()
    assert delivered == (["third"] if ending == "cancelled" else ["second", "third"])


@pytest.mark.asyncio
async def test_fallback_error_keeps_its_place_in_delivery_order(runtime):
    """An error during presentation still belongs to the first reply."""
    sending, release = asyncio.Event(), asyncio.Event()
    delivered = []

    async def deliver(name):
        if name == "first":
            sending.set()
            await release.wait()
        delivered.append(name)

    async with asyncio.timeout(5):
        runtime.context.get_locale.side_effect = ValueError("failed to present")
        await _submit_reply(runtime, "first", deliver)
        await sending.wait()
        runtime.context.get_locale.side_effect = None
        await _submit_reply(runtime, "second", deliver)
        release.set()
        await runtime.drain()
    assert delivered == ["first", "second"]


@pytest.mark.asyncio
@pytest.mark.parametrize("streaming", [False, True])
async def test_stalled_delivery_releases_the_next_reply(runtime, monkeypatch, streaming):
    """A stalled platform send must release the next reply in the same chat."""
    monkeypatch.setattr(internal, "_DELIVERY_TIMEOUT", 0.1)
    runtime.agent_stage.streaming_response = streaming
    sending, cancelled = asyncio.Event(), asyncio.Event()
    delivered = []

    async def deliver(name):
        if name == "first":
            sending.set()
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()
        delivered.append(name)

    async with asyncio.timeout(5):
        await _submit_reply(runtime, "first", deliver)
        await sending.wait()
        await _submit_reply(runtime, "second", deliver)
        await runtime.drain()
    assert cancelled.is_set()
    assert delivered == ["second"]


@pytest.mark.asyncio
@pytest.mark.parametrize("live", [False, True])
async def test_stop_during_reply_preparation_skips_delivery(runtime, live):
    """Do not hand a stopped reply to the adapter after a slow lookup."""
    event = _message_event("waiting")
    event.send = AsyncMock()
    event.send_streaming = AsyncMock()
    lookup = runtime.context.get_locale
    if live:
        event.set_extra("action_type", "live")
        lookup = runtime.context.get_using_tts_provider_async
    preparing, release = asyncio.Event(), asyncio.Event()

    async def pause_lookup(umo):
        preparing.set()
        await release.wait()
        return lookup.return_value

    lookup.side_effect = pause_lookup
    runtime.gate.clear()
    async with asyncio.timeout(5):
        await runtime.context.get_event_queue().put(event)
        await preparing.wait()
        await runtime.started.wait()
        chat = await runtime.context.agent.find_active_chat(event, "astrbot")
        assert chat is not None
        runtime.gate.set()
        await chat.turn.result()
        lookup.side_effect = None
        await ConversationCommands(runtime.context).stop(_message_event("stop"))
        release.set()
        await runtime.drain()
    event.send.assert_not_awaited()
    event.send_streaming.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("command, streaming", [("stop", False), ("reset", True)])
async def test_stop_discards_a_completed_reply_waiting_for_delivery(
    runtime, command, streaming
):
    """Discard an unsent reply on stop or reset and let the next one through."""
    runtime.agent_stage.streaming_response = streaming
    sending, release, delivered = asyncio.Event(), asyncio.Event(), []

    async def deliver(name):
        if name == "first":
            sending.set()
            await release.wait()
            return
        delivered.append(name)

    async with asyncio.timeout(5):
        await _submit_reply(runtime, "first", deliver)
        await sending.wait()
        await _submit_reply(runtime, "waiting", deliver)
        assert delivered == []
        commands = ConversationCommands(runtime.context)
        await getattr(commands, command)(_message_event(command))
        release.set()
        await runtime.drain()
        await _submit_reply(runtime, "new", deliver)
        await runtime.drain()
    assert delivered == ["new"]


@pytest.mark.asyncio
@pytest.mark.parametrize("command", ["stop", "reset"])
async def test_stopped_reply_with_pending_history_write(runtime, command):
    """Let /stop finish the pending write and /reset clear it afterwards."""
    sending, release, writing = asyncio.Event(), asyncio.Event(), asyncio.Event()
    delivered = []

    async def deliver(name):
        if name == "first":
            sending.set()
            await release.wait()
        delivered.append(name)

    async with asyncio.timeout(5):
        first = await _submit_reply(runtime, "first", deliver)
        await sending.wait()
        first_task = next(
            task for task, event in runtime.bus._pending_tasks.items() if event is first
        )
        update = runtime.context.conversation_manager.update_conversation
        save = update.side_effect

        async def save_during_delivery(*args, **kwargs):
            if kwargs["history"]:  # Only pause the reply's write, not the reset.
                writing.set()
                await asyncio.shield(first_task)
            await save(*args, **kwargs)

        update.side_effect = save_during_delivery
        waiting = _message_event("waiting")
        waiting.send = AsyncMock()
        await runtime.context.get_event_queue().put(waiting)
        await writing.wait()
        stopped = internal.active_event_registry.get_background_stop_signal(waiting)
        commands = ConversationCommands(runtime.context)
        async with asyncio.TaskGroup() as group:
            group.create_task(getattr(commands, command)(_message_event(command)))
            await stopped.wait()
            release.set()
        await runtime.drain()

        waiting.send.assert_not_awaited()
        if command == "reset":
            assert json.loads(runtime.conversation.history) == []
        update.side_effect = save
        await _submit_reply(runtime, "new", deliver)
        await runtime.drain()

    assert delivered == ["first", "new"]
    stopped_input = {"role": "user", "content": [{"type": "text", "text": "waiting"}]}
    assert (stopped_input in runtime.requests[-1]) == (command == "stop")
