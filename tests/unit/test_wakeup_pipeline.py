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
from astrbot.core.pipeline import context_utils
from astrbot.core.pipeline.context import PipelineContext
from astrbot.core.pipeline.process_stage.method.agent_sub_stages import internal
from astrbot.core.pipeline.scheduler import PipelineScheduler
from astrbot.core.platform.agent_wakeup_event import AgentWakeupEvent
from astrbot.core.platform.astr_message_event import (
    AstrMessageEvent,
    current_message_event,
    event_context,
)
from astrbot.core.platform.astrbot_message import AstrBotMessage, MessageMember
from astrbot.core.platform.message_type import MessageType
from astrbot.core.platform.platform_metadata import PlatformMetadata
from astrbot.core.provider.entities import LLMResponse
from astrbot.core.provider.func_tool_manager import FunctionToolManager
from astrbot.core.star import base as star_base
from astrbot.core.star.base import Star
from astrbot.core.star.star import StarMetadata, star_map
from astrbot.core.star.star_handler import (
    EventType,
    StarHandlerMetadata,
    StarHandlerRegistry,
    star_handlers_registry,
)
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

            def __init__(self, context):
                session = kwargs["chat"].turn.session
                context.agent_session = AgentSessionRef(session.runtime_name, session.id)
                super().__init__(context)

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


@pytest.fixture
def continuation_plugins(runtime, monkeypatch):
    """Provide loaded plugin instances and an ordinary event for managed requests."""
    monkeypatch.setattr(star_base, "star_registry", [])
    plugins = {}
    for name in ("A", "B", "C", "D"):
        module = f"fixture.continuation.{name}"
        metadata = StarMetadata(name=name)
        monkeypatch.setitem(star_map, module, metadata)
        cls = type(f"Plugin{name}", (Star,), {"__module__": module})
        plugins[name] = metadata.star_cls = cls(runtime.context)

    message = AstrBotMessage()
    message.type = MessageType.FRIEND_MESSAGE
    message.self_id = "bot"
    message.sender = MessageMember(user_id="alice")
    initial = AstrMessageEvent(
        "start",
        message,
        PlatformMetadata(id="target", name="aiocqhttp", description="Target"),
        "user",
    )
    return plugins, initial


@pytest.mark.asyncio
async def test_host_checks_continuation_ownership_without_hiding_turns(
    runtime, monkeypatch, continuation_plugins
):
    """Other plugins can observe managed turns but cannot re-arm them."""
    registry = StarHandlerRegistry()
    monkeypatch.setattr(context_utils, "star_handlers_registry", registry)
    plugins, initial = continuation_plugins

    attempts = []
    observations = []

    async def check(event, *_):
        if event.message_str != "C next":
            # A child task inherits the host's turn ownership.
            accepted = await asyncio.create_task(
                plugins["C"].schedule_continuation("C next")
            )
            attempts.append((event.message_str, accepted))
            if event.message_str == "A":
                for source in ("plugin", "cron", "background_task"):
                    with pytest.raises(PermissionError):
                        await wake_main_agent(
                            runtime.context,
                            umo=event.unified_msg_origin,
                            user_prompt="Unmanaged bypass",
                            source=source,
                            source_id="A",
                        )

    async def observe(event, *_):
        observations.append(event.message_str)
        if event.message_str == "A":
            # An observer must not be able to borrow the owner's Star instance.
            attempts.append(
                ("borrow", await plugins["A"].schedule_continuation("borrowed"))
            )

    for owner, callback in [("C", check), ("D", observe)]:
        registry.append(
            StarHandlerMetadata(
                event_type=EventType.OnAgentDoneEvent,
                handler_full_name=f"fixture.continuation.{owner}.done",
                handler_name="done",
                handler_module_path=f"fixture.continuation.{owner}",
                handler=callback,
                event_filters=[],
            )
        )

    with event_context(initial):
        assert await asyncio.gather(
            *(plugins[name].schedule_continuation(name) for name in ("A", "B", "C"))
        ) == [True, True, True]
    await asyncio.wait_for(runtime.drain(), 3)

    assert attempts == [("A", False), ("borrow", False), ("B", False), ("C", True)]
    assert observations == ["A", "B", "C", "C next"]
    assert len(runtime.requests) == 4
    assert {
        "role": "assistant",
        "content": [{"type": "text", "text": "Reply 1"}],
    } in runtime.requests[1]


@pytest.mark.asyncio
async def test_managed_continuation_fifo_stays_with_queued_conversation(
    runtime, monkeypatch, continuation_plugins
):
    """Hold the first pipeline before admission and switch conversations."""
    plugins, initial = continuation_plugins
    first_entered = asyncio.Event()
    unblock = asyncio.Event()
    starts = []
    execute = runtime.scheduler.execute

    async def delayed(event):
        starts.append(event.message_str)
        if event.message_str == "first":
            first_entered.set()
            await unblock.wait()
        await execute(event)

    monkeypatch.setattr(runtime.scheduler, "execute", delayed)
    with event_context(initial):
        assert await plugins["A"].schedule_continuation("first")
        assert await plugins["B"].schedule_continuation("second")

    await asyncio.wait_for(first_entered.wait(), 2)
    umo = initial.unified_msg_origin
    runtime.conversation.user_id = umo
    other = SimpleNamespace(cid="other", user_id=umo, history="[]", token_usage=0)
    conversations = {"conversation": runtime.conversation, "other": other}
    manager = runtime.context.conversation_manager
    manager.get_curr_conversation_id.return_value = "other"
    manager.get_conversation.side_effect = lambda _, cid: conversations.get(cid)
    for _ in range(20):
        await asyncio.sleep(0)
    assert starts == ["first"]
    unblock.set()
    await asyncio.wait_for(runtime.drain(), 3)

    assert starts == ["first", "second"]
    assert len(runtime.requests) == 2
    assert {
        "role": "assistant",
        "content": [{"type": "text", "text": "Reply 1"}],
    } in runtime.requests[1]
    assert "second" in runtime.conversation.history
    assert other.history == "[]"
    assert manager.get_curr_conversation_id.return_value == "other"


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["disable", "unload", "reload"])
async def test_managed_continuation_skips_stale_waiting_plugin(
    runtime, continuation_plugins, change
):
    """Recheck the plugin instance when its FIFO turn starts."""
    plugins, initial = continuation_plugins
    with event_context(initial):
        assert await plugins["A"].schedule_continuation("first")
        assert await plugins["B"].schedule_continuation("stale")
        assert await plugins["C"].schedule_continuation("third")

    runtime.gate.clear()
    await asyncio.wait_for(runtime.started.wait(), 2)
    module = type(plugins["B"]).__module__
    if change == "disable":
        star_map[module].activated = False
    elif change == "unload":
        del star_map[module]
    else:
        star_map[module].star_cls = type(plugins["B"])(runtime.context)

    runtime.gate.set()
    await asyncio.wait_for(runtime.drain(), 3)
    assert [event.message_str for event in runtime.events] == ["first", "third"]
    assert len(runtime.requests) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("setting", "value"),
    [("plugin_set", ["A", "C"]), ("disabled_plugins", ["B"])],
)
async def test_managed_continuation_rechecks_session_plugin_policy(
    runtime, continuation_plugins, setting, value
):
    """Skip queued input from an owner no longer enabled by the session."""
    plugins, initial = continuation_plugins
    runtime.gate.clear()
    with event_context(initial):
        assert await plugins["A"].schedule_continuation("first")
        assert await plugins["B"].schedule_continuation("excluded continuation")
        assert await plugins["C"].schedule_continuation("third")
    await asyncio.wait_for(runtime.started.wait(), 2)

    runtime.context.get_config(umo=initial.unified_msg_origin)[setting] = value
    runtime.gate.set()
    await asyncio.wait_for(runtime.drain(), 3)

    assert len(runtime.requests) == 2
    assert "excluded continuation" not in runtime.conversation.history
    assert "third" in runtime.conversation.history


@pytest.mark.asyncio
async def test_managed_continuation_uses_running_conversation_after_switch(
    runtime, monkeypatch, continuation_plugins
):
    """A regular turn's completion targets its own conversation after a switch."""
    plugins, initial = continuation_plugins
    initial.message_str = "/llm First"
    initial.message_obj.message = []
    registry = StarHandlerRegistry()
    monkeypatch.setattr(context_utils, "star_handlers_registry", registry)

    async def continue_first(event, *_):
        if event is initial:
            child = ChatCallbacks(
                SimpleNamespace(
                    event=copy.copy(event),
                    is_subagent=True,
                    agent_session=AgentSessionRef("astrbot", "delegated"),
                )
            )
            with child._activate(ContextWrapper(context=None)):
                assert await plugins["A"].schedule_continuation("child follow-up")
            assert await plugins["A"].schedule_continuation("follow-up")

    registry.append(
        StarHandlerMetadata(
            event_type=EventType.OnAgentDoneEvent,
            handler_full_name="fixture.continuation.A.done",
            handler_name="done",
            handler_module_path=type(plugins["A"]).__module__,
            handler=continue_first,
            event_filters=[],
        )
    )
    runtime.gate.clear()
    await runtime.context.get_event_queue().put(initial)
    await asyncio.wait_for(runtime.started.wait(), 2)

    umo = initial.unified_msg_origin
    other = SimpleNamespace(cid="other", user_id=umo, history="[]", token_usage=0)
    conversations = {"conversation": runtime.conversation, "other": other}
    manager = runtime.context.conversation_manager
    manager.get_curr_conversation_id.return_value = "other"
    manager.get_conversation.side_effect = lambda _, cid: conversations.get(cid)
    saved = {}

    async def save(_, cid, *, history, **kwargs):
        saved[cid] = json.dumps(history)
        conversations[cid].history = saved[cid]

    manager.update_conversation.side_effect = save
    runtime.gate.set()
    await asyncio.wait_for(runtime.drain(), 3)
    assert len(runtime.requests) == 3
    assert "follow-up" in saved["conversation"]
    assert "child follow-up" not in saved["conversation"]
    assert "child follow-up" in saved["other"]


@pytest.mark.asyncio
@pytest.mark.parametrize("stop_when", ["queued", "waiting-for-fifo"])
@pytest.mark.parametrize("stop_method", ["request_agent_stop_all", "stop_all"])
async def test_stop_cancels_pending_managed_continuations(
    runtime, continuation_plugins, monkeypatch, stop_when, stop_method
):
    """A stop reaches managed work even before its pipeline is registered."""
    from astrbot.core.utils.active_event_registry import active_event_registry

    plugins, initial = continuation_plugins
    runtime.gate.clear()
    waiting = asyncio.Event()
    execute = runtime.bus._execute

    async def mark_waiting(scheduler, event):
        if event.message_str == "pending":
            waiting.set()
        await execute(scheduler, event)

    monkeypatch.setattr(runtime.bus, "_execute", mark_waiting)
    if stop_when == "waiting-for-fifo":
        with event_context(initial):
            assert await plugins["A"].schedule_continuation("active")
        await asyncio.wait_for(runtime.started.wait(), 2)

    with event_context(initial):
        assert await plugins["B"].schedule_continuation("pending")
        if stop_when == "waiting-for-fifo":
            await asyncio.wait_for(waiting.wait(), 2)

        stop = getattr(active_event_registry, stop_method)
        assert stop(initial.unified_msg_origin, exclude=initial) == (
            2 if stop_when == "waiting-for-fifo" else 1
        )
        assert await plugins["C"].schedule_continuation("after stop")

    runtime.gate.set()
    await asyncio.wait_for(runtime.drain(), 3)
    expected = (
        ["active", "after stop"] if stop_when == "waiting-for-fifo" else ["after stop"]
    )
    assert [event.message_str for event in runtime.events] == expected
    assert len(runtime.requests) == len(expected)


@pytest.mark.asyncio
async def test_managed_continuation_rejects_expired_event(
    runtime, continuation_plugins
):
    plugins, initial = continuation_plugins
    release = asyncio.Event()

    async def continue_later():
        await release.wait()
        return await plugins["A"].schedule_continuation("expired")

    with event_context(initial):
        task = asyncio.create_task(continue_later())
    release.set()
    with pytest.raises(RuntimeError, match="active message event"):
        await task

    await asyncio.wait_for(runtime.drain(), 3)
    assert runtime.events == []


@pytest.mark.asyncio
@pytest.mark.parametrize("source_ends", [False, True])
async def test_managed_continuation_rechecks_source_after_resolving_target(
    runtime, continuation_plugins, monkeypatch, source_ends
):
    from astrbot.core.utils.active_event_registry import active_event_registry

    plugins, initial = continuation_plugins
    started = asyncio.Event()
    release = asyncio.Event()
    resolve = runtime.context.agent.open_chat_session

    async def resolve_later(*args, **kwargs):
        started.set()
        await release.wait()
        return await resolve(*args, **kwargs)

    monkeypatch.setattr(runtime.context.agent, "open_chat_session", resolve_later)
    with event_context(initial):
        task = asyncio.create_task(plugins["A"].schedule_continuation("expired"))
        await asyncio.wait_for(started.wait(), 2)
        if not source_ends:
            assert (
                active_event_registry.request_agent_stop_all(initial.unified_msg_origin)
                == 1
            )
            release.set()
            assert await task is False
    if source_ends:
        release.set()
        with pytest.raises(RuntimeError, match="active message event"):
            await task

    await asyncio.wait_for(runtime.drain(), 3)
    assert runtime.events == []


@pytest.mark.asyncio
async def test_continuation_uses_host_registration_without_a_star(
    runtime, continuation_plugins, monkeypatch
):
    """A proxy registration retains caller restrictions and expires on replacement."""
    _, initial = continuation_plugins
    path = "bridge.example"
    plugin = StarMetadata(name="example", module_path=path)
    plugin.initialized = True
    monkeypatch.setitem(star_map, path, plugin)
    initial.role = "admin"
    initial.set_extra("_api_key_allow_admin_role", False)
    runtime.gate.clear()
    with event_context(initial):
        schedule = runtime.context.agent._schedule_continuation
        assert await schedule(plugin, initial, "run")
        assert await schedule(plugin, initial, "stale")
    await asyncio.wait_for(runtime.started.wait(), 2)
    star_map[path] = copy.copy(plugin)
    runtime.gate.set()
    await asyncio.wait_for(runtime.drain(), 3)

    (event,) = runtime.events
    assert event.message_str == "run"
    assert event.source_id == plugin.name
    assert event.role == "member"
    assert event.get_sender_id() == "alice"
    assert event.get_extra("_api_key_allow_admin_role") is False


@pytest.mark.asyncio
async def test_dropped_continuation_leaves_no_stop_registration(
    runtime, continuation_plugins
):
    """A missing route must not leave an unreachable pending event."""
    from astrbot.core.utils.active_event_registry import active_event_registry

    plugins, initial = continuation_plugins
    runtime.bus.pipeline_scheduler_mapping.clear()
    with event_context(initial):
        assert await plugins["A"].schedule_continuation("no route")
    await asyncio.wait_for(runtime.drain(), 3)
    assert runtime.events == []
    assert active_event_registry.request_agent_stop_all(initial.unified_msg_origin) == 0
