"""Programmatic main turns using real Core policy, native loops and output stages."""

import asyncio
import copy
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio

from astrbot.api.agents import (
    FileInput,
    ImageInput,
    PlainInput,
    SessionState,
    TurnStatus,
)
from astrbot.core.agent.run_context import ContextWrapper
from astrbot.core.agent.tool import FunctionTool
from astrbot.core.astr_agent_runtime.context import AstrAgentContext
from astrbot.core.astr_agent_runtime.main_agent import settlement
from astrbot.core.astr_agent_runtime.tools.message_tools import SendMessageToUserTool
from astrbot.core.config.default import DEFAULT_CONFIG
from astrbot.core.message.components import Image
from astrbot.core.message.message_event_result import MessageChain
from astrbot.core.platform.astr_message_event import (
    current_message_event,
    event_context,
)
from astrbot.core.provider.entities import LLMResponse
from astrbot.core.star.star import StarMetadata
from astrbot.core.star.star_handler import EventType


@pytest_asyncio.fixture
async def sdk(environment, monkeypatch):
    """Use actual request construction and history writes with an offline model.

    Args:
        environment: Existing native runtime and Context fixture.
        monkeypatch: External service and telemetry patch manager.

    Yields:
        The configured SDK host and observable platform sends.
    """
    env = environment
    config = copy.deepcopy(DEFAULT_CONFIG)
    config["provider_settings"]["streaming_response"] = False
    config["provider_settings"]["datetime_system_prompt"] = False
    config["agent"]["config"]["subagents"]["enabled"] = False
    env.config = config
    env.context.get_config = lambda **kwargs: config
    env.context.astrbot_config_mgr = SimpleNamespace(
        _create_message_config=lambda _: (copy.deepcopy(config), frozenset())
    )
    env.context.get_using_provider_async = AsyncMock(return_value=env.provider)
    env.context.get_using_tts_provider_async = AsyncMock(return_value=None)
    env.context._star_manager = SimpleNamespace(context=env.context)
    env.context.persona_manager.resolve_selected_persona = AsyncMock(
        return_value=(None, None, False)
    )
    env.conversation.persona_id = None
    env.conversations = {env.conversation.cid: env.conversation}
    env.context.conversation_manager.get_conversation.side_effect = lambda umo, cid: (
        env.conversations.get(cid)
    )

    async def save(umo, cid, *, history, **kwargs):
        env.conversations[cid].history = json.dumps(history)

    env.context.conversation_manager.update_conversation.side_effect = save
    env.platform_send = AsyncMock()
    env.context.platform_manager.platform_insts[0].send_by_session = env.platform_send
    monkeypatch.setattr(settlement.Metric, "upload", AsyncMock())
    try:
        yield env
    finally:
        await env.context.agent.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("send_to_user", [True, False])
async def test_output_observers_do_not_change_delivery_or_history(sdk, send_to_user):
    """Save both modes and allow independent event readers without duplicate sends."""
    run = await sdk.context.agent.run_turn(
        umo=sdk.event.unified_msg_origin,
        input_message=[PlainInput(text="Video analysis complete")],
        send_to_user=send_to_user,
    )
    result = await asyncio.wait_for(run.result(), 3)
    assert result.status == TurnStatus.COMPLETED
    assert result.text == "Done"
    assert sdk.platform_send.await_count == int(send_to_user)
    events = [event async for event in run.events()]
    assert events[-2].type == "output.ready"
    assert events[-2].payload.source == "reply"
    assert events[-2].payload.content == result.content
    assert [event async for event in run.events()] == events
    assert events[-1].type == "turn.finished"
    assert events[-1].payload.result == result
    history = json.loads(sdk.conversation.history)
    assert history[0]["role"] == "user"
    assert history[-1]["content"] == [{"type": "text", "text": "Done"}]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("options", "model_calls", "turn_sends", "fallback_sends"),
    [
        ({}, 2, 0, 1),
        ({"send_to_user": True}, 1, 1, 0),
        ({"send_to_user": True, "conversation_id": "missing"}, 1, 0, 1),
    ],
    ids=["default", "deliver", "rejected"],
)
async def test_only_accepted_delivery_replaces_default_reply(
    sdk, monkeypatch, options, model_calls, turn_sends, fallback_sends
):
    """Let later handlers run and keep fallback unless a turn takes over delivery."""
    from astrbot.core.pipeline.context import PipelineContext
    from astrbot.core.pipeline.process_stage.stage import ProcessStage
    from astrbot.core.pipeline.respond.stage import RespondStage
    from astrbot.core.pipeline.scheduler import PipelineScheduler
    from astrbot.core.platform.astr_message_event import AstrMessageEvent
    from astrbot.core.star.star import star_map
    from astrbot.core.star.star_handler import StarHandlerMetadata

    seen = []

    async def submit(event):
        submission = sdk.context.agent.run_turn(
            umo=event.unified_msg_origin,
            input_message=[PlainInput(text="Plugin turn")],
            **options,
        )
        if options.get("conversation_id") == "missing":
            with pytest.raises(ValueError, match="missing"):
                await submission
            return
        run = await submission
        assert (await run.result()).text == "Done"

    async def observe(event):
        seen.append(event)

    monkeypatch.setitem(star_map, __name__, StarMetadata(name="delivery"))
    event = AstrMessageEvent(
        sdk.event.message_str,
        sdk.event.message_obj,
        sdk.event.platform_meta,
        sdk.event.session_id,
    )
    event.is_at_or_wake_command = True
    event.send = AsyncMock()
    event.set_extra(
        "activated_handlers",
        [
            StarHandlerMetadata.create(EventType.AdapterMessageEvent, handler)
            for handler in (submit, observe)
        ],
    )
    ctx = PipelineContext(
        sdk.config, sdk.context._star_manager, "test", agent_runtimes=sdk.runtimes
    )
    scheduler = PipelineScheduler(ctx)
    scheduler.stages = [ProcessStage(), RespondStage()]
    for stage in scheduler.stages:
        await stage.initialize(ctx)
    await scheduler.execute(event)

    assert seen == [event]
    assert not event.is_stopped()
    assert sdk.provider.text_chat.await_count == model_calls
    assert sdk.platform_send.await_count == turn_sends
    assert event.send.await_count == fallback_sends


@pytest.mark.asyncio
async def test_follow_up_queues_and_retains_conversation_and_output_policy(sdk):
    """Bind follow-ups to their original conversation and read newly saved history."""
    entered, release = asyncio.Queue(), asyncio.Event()

    async def respond(**kwargs):
        await entered.put(copy.deepcopy(kwargs["contexts"]))
        await release.wait()
        return LLMResponse(role="assistant", completion_text="First reply")

    sdk.provider.text_chat.side_effect = respond
    first = await sdk.context.agent.run_turn(
        umo=sdk.event.unified_msg_origin,
        input_message=[PlainInput(text="First input")],
        send_to_user=False,
    )
    await asyncio.wait_for(entered.get(), 3)
    sdk.conversations["other"] = SimpleNamespace(
        cid="other", user_id=sdk.event.unified_msg_origin, history="[]", persona_id=None
    )
    sdk.context.conversation_manager.get_curr_conversation_id.return_value = "other"
    second = await first.follow_up(input_message=[PlainInput(text="Second input")])
    session = await first.get_session()
    assert (await second.get_session()).ref == session.ref
    assert session.state == SessionState.RUNNING
    assert session.pending_turn_count == 1
    assert not second.send_to_user
    release.set()
    await asyncio.wait_for(first.result(), 3)
    next_history = await asyncio.wait_for(entered.get(), 3)
    assert "First reply" in json.dumps(next_history)
    await asyncio.wait_for(second.result(), 3)
    session = await first.get_session()
    assert session.state == SessionState.IDLE
    assert session.pending_turn_count == 0
    assert sdk.conversations["other"].history == "[]"
    sdk.platform_send.assert_not_awaited()


@pytest.mark.asyncio
async def test_queued_input_rechecks_ai_admission(sdk):
    """An input waiting behind another turn must respect newly disabled AI."""
    entered, release = asyncio.Event(), asyncio.Event()

    async def respond(**kwargs):
        entered.set()
        await release.wait()
        return LLMResponse(role="assistant", completion_text="Done")

    sdk.provider.text_chat.side_effect = respond
    first = await sdk.context.agent.run_turn(
        umo=sdk.event.unified_msg_origin,
        input_message=[PlainInput(text="First")],
        send_to_user=False,
    )
    await asyncio.wait_for(entered.wait(), 3)
    second = await first.follow_up(input_message=[PlainInput(text="Second")])
    sdk.config["provider_settings"]["enable"] = False
    release.set()
    await asyncio.wait_for(first.result(), 3)
    assert (await asyncio.wait_for(second.result(), 3)).reason == "skipped"
    assert sdk.provider.text_chat.await_count == 1
    assert "Second" not in sdk.conversation.history


@pytest.mark.asyncio
async def test_disabled_automatic_output_does_not_intercept_explicit_sends(
    sdk, monkeypatch
):
    """Keep event, tool and Context sends explicit when automatic output is off."""

    from astrbot.core.astr_agent_runtime import hooks

    async def send_at_begin(event, kind, *args, **kwargs):
        if kind != EventType.OnAgentBeginEvent:
            return False
        assert current_message_event.get() is event
        wrapper = ContextWrapper(
            context=AstrAgentContext(context=sdk.context, event=event)
        )
        await SendMessageToUserTool().call(
            wrapper,
            messages=[
                {"type": "plain", "text": "Builtin message"},
                {"type": "image", "url": "https://example.invalid/result.png"},
            ],
        )
        assert await sdk.context.send_message(
            event.unified_msg_origin, MessageChain().message("Explicit plugin message")
        )
        return False

    monkeypatch.setattr(hooks, "call_event_hook", send_at_begin)
    sdk.provider.text_chat.return_value = LLMResponse(
        role="assistant", completion_text="Final reply"
    )
    run = await sdk.context.agent.run_turn(
        umo=sdk.event.unified_msg_origin,
        input_message=[PlainInput(text="Deliver results")],
        send_to_user=False,
    )
    assert (await asyncio.wait_for(run.result(), 3)).status == TurnStatus.COMPLETED
    chains = [call.args[1] for call in sdk.platform_send.await_args_list]
    assert [chain.get_plain_text() for chain in chains] == [
        "Builtin message",
        "Explicit plugin message",
    ]
    assert isinstance(chains[0].chain[1], Image)


@pytest.mark.asyncio
@pytest.mark.parametrize("stop_at", [None, "waiting", "request"])
async def test_core_and_request_hooks_run_once_and_can_stop_input(
    sdk, monkeypatch, stop_at
):
    """Preserve event/ProviderRequest hooks for SDK input and honor termination."""
    from astrbot.core.astr_agent_runtime.main_agent import builder
    from astrbot.core.pipeline import context_utils

    calls = []

    async def hook(event, kind, *args, context_observer=None):
        calls.append(kind)
        if kind == EventType.OnLLMRequestEvent:
            args[0].prompt += " with plugin context"
        stop = (
            stop_at == "waiting"
            and kind == EventType.OnWaitingLLMRequestEvent
            or stop_at == "request"
            and kind == EventType.OnLLMRequestEvent
        )
        if stop:
            event.stop_event()
        return stop

    monkeypatch.setattr(context_utils, "call_event_hook", hook)
    monkeypatch.setattr(builder, "call_event_hook", hook)
    run = await sdk.context.agent.run_turn(
        umo=sdk.event.unified_msg_origin,
        input_message=[PlainInput(text="Analyze")],
        send_to_user=False,
    )
    result = await asyncio.wait_for(run.result(), 3)
    assert calls.count(EventType.OnWaitingLLMRequestEvent) == 1
    assert calls.count(EventType.OnLLMRequestEvent) == int(stop_at != "waiting")
    if stop_at is not None:
        assert result.reason == "skipped"
        sdk.provider.text_chat.assert_not_awaited()
        assert sdk.conversation.history == "[]"
    else:
        assert "Analyze with plugin context" in sdk.conversation.history


@pytest.mark.asyncio
@pytest.mark.parametrize("send_to_user", [True, False])
async def test_metadata_reaches_hooks_without_becoming_model_input(
    sdk, monkeypatch, send_to_user
):
    """Expose namespaced metadata throughout execution without changing policy."""
    from astrbot.core.astr_agent_runtime import hooks
    from astrbot.core.astr_agent_runtime.main_agent import builder
    from astrbot.core.pipeline import context_utils
    from astrbot.core.pipeline.respond import stage as respond
    from astrbot.core.pipeline.result_decorate import stage as decorate

    metadata = {
        "companion": {"kind": "proactive", "attempt_id": "metadata-only-sentinel"},
        "provider_request": "must stay nested",
        "_role_resolved": False,
        "role": "admin",
    }
    observed = []

    async def hook(event, kind, *args, **kwargs):
        observed.append((kind, event.get_extra("agent_metadata"), event.role, event))
        return False

    for module in (context_utils, builder, hooks, respond):
        monkeypatch.setattr(module, "call_event_hook", hook)

    async def decorate_hook(event):
        await hook(event, EventType.OnDecoratingResultEvent)

    handler = SimpleNamespace(
        handler_module_path="metadata_test",
        handler_name="decorate_hook",
        handler=decorate_hook,
    )
    monkeypatch.setattr(
        decorate,
        "star_handlers_registry",
        SimpleNamespace(get_handlers_by_event_type=lambda *args, **kwargs: [handler]),
    )
    monkeypatch.setattr(
        decorate, "star_map", {"metadata_test": StarMetadata(name="metadata_test")}
    )
    run = await sdk.context.agent.run_turn(
        umo=sdk.event.unified_msg_origin,
        input_message=[PlainInput(text="Check in")],
        metadata=metadata,
        send_to_user=send_to_user,
    )
    result = await asyncio.wait_for(run.result(), 3)

    assert result.status == TurnStatus.COMPLETED
    kinds = [item[0] for item in observed]
    assert kinds[0] == EventType.OnWaitingLLMRequestEvent
    for kind in (
        EventType.OnLLMRequestEvent,
        EventType.OnAgentBeginEvent,
        EventType.OnLLMResponseEvent,
        EventType.OnAgentDoneEvent,
    ):
        assert kinds.count(kind) == 1
    for kind in (
        EventType.OnDecoratingResultEvent,
        EventType.OnAfterMessageSentEvent,
    ):
        assert (kind in kinds) == send_to_user
    assert all(item[1] == metadata and item[2] == "member" for item in observed)
    event = observed[0][3]
    assert all(item[3] is event for item in observed)
    assert event.get_extra("_role_resolved") is True
    assert event.get_extra("provider_request") != metadata["provider_request"]
    assert "metadata-only-sentinel" not in repr(sdk.provider.text_chat.call_args_list)
    assert "metadata-only-sentinel" not in sdk.conversation.history
    assert sdk.platform_send.await_count == int(send_to_user)


@pytest.mark.asyncio
async def test_queued_metadata_is_isolated_and_follow_up_starts_empty(sdk, monkeypatch):
    """Snapshot nested data per submission without inheriting source-event extras."""
    from astrbot.core.pipeline import context_utils

    entered, release = asyncio.Event(), asyncio.Event()
    observed = {}

    async def respond(**kwargs):
        entered.set()
        await release.wait()
        return LLMResponse(role="assistant", completion_text="Done")

    async def hook(event, kind, *args, **kwargs):
        if kind == EventType.OnWaitingLLMRequestEvent:
            metadata = event.get_extra("agent_metadata")
            observed[event.message_str] = copy.deepcopy(metadata)
            if event.message_str == "Second":
                metadata["companion"]["tags"].append("hook mutation")
        return False

    sdk.provider.text_chat.side_effect = respond
    monkeypatch.setattr(context_utils, "call_event_hook", hook)
    sdk.event.set_extra("agent_metadata", {"source": "must not be inherited"})
    first = await sdk.context.agent.run_turn(
        umo=sdk.event.unified_msg_origin,
        source_event=sdk.event,
        input_message=[PlainInput(text="First")],
        send_to_user=False,
    )
    await asyncio.wait_for(entered.wait(), 3)
    metadata = {"companion": {"tags": ["submitted"]}}
    queued = []
    for prompt in ("Second", "Third"):
        queued.append(
            await sdk.context.agent.run_turn(
                umo=sdk.event.unified_msg_origin,
                input_message=[PlainInput(text=prompt)],
                metadata=metadata,
                send_to_user=False,
            )
        )
    metadata["companion"]["tags"].append("caller mutation")
    release.set()
    await asyncio.wait_for(
        asyncio.gather(first.result(), *(run.result() for run in queued)), 3
    )
    follow_up = await queued[0].follow_up(input_message=[PlainInput(text="Follow-up")])
    await asyncio.wait_for(follow_up.result(), 3)

    assert observed == {
        "First": {},
        "Second": {"companion": {"tags": ["submitted"]}},
        "Third": {"companion": {"tags": ["submitted"]}},
        "Follow-up": {},
    }
    assert metadata == {"companion": {"tags": ["submitted", "caller mutation"]}}


@pytest.mark.asyncio
async def test_bridge_turns_never_inherit_admin_permissions(sdk, monkeypatch):
    """Keep SDK turns and their follow-ups separate from in-process authority."""
    from astrbot_plugin import agents
    from astrbot_plugin.events import UMO, MessageType

    from astrbot.core.agent.runtime import AgentPermissions, Principal, PrincipalType
    from astrbot.core.star.sdk_bridge.services.agent_session import AgentSessionService

    observed = []

    from astrbot.core.astr_agent_runtime import hooks

    async def observe(event, kind, *args, **kwargs):
        if kind == EventType.OnAgentBeginEvent:
            observed.append(args[0].context.permissions)
        return False

    monkeypatch.setattr(hooks, "call_event_hook", observe)

    async def respond(**kwargs):
        assert current_message_event.get() is None
        return LLMResponse(role="assistant", completion_text="Done")

    sdk.provider.text_chat.side_effect = respond
    sdk.event.role = "admin"
    plugin = Principal(PrincipalType.PLUGIN, "test/weather")
    bridge = AgentSessionService(
        sdk.context, None, {"active": sdk.event}, plugin, tools=None
    )
    content = [agents.PlainInput("Work")]
    payload = {
        "umo": UMO("test", MessageType.PRIVATE, "alice"),
        "input_message": content,
        "send_to_user": False,
    }
    with event_context(sdk.event):
        first = await bridge.handle(
            "run_turn_from_event", {**payload, "source_event_id": "active"}
        )
        follow = await bridge.handle(
            "follow_up", {"run_id": first, "input_message": content}
        )
        background = await bridge.handle("run_turn", payload)
        for run_id in (first, follow, background):
            await bridge.handle("result", {"run_id": run_id})
        direct = await sdk.context.agent.run_turn(
            umo=sdk.event.unified_msg_origin,
            source_event=sdk.event,
            input_message=[PlainInput(text="Direct")],
            send_to_user=False,
        )
        await direct.result()
    assert observed[:3] == [AgentPermissions(principal=plugin)] * 3
    assert observed[3].is_admin
    assert observed[3].principal == Principal(PrincipalType.USER, "alice")


@pytest.mark.asyncio
async def test_source_permissions_and_shutdown_cancellation(sdk, monkeypatch):
    """Inherit trusted caller identity and stop active SDK work on shutdown."""
    entered = asyncio.Event()

    observed = []

    from astrbot.core.astr_agent_runtime import hooks
    from astrbot.core.provider.sources.chat_request import current_chat_origin

    async def observe(event, kind, *args, **kwargs):
        if kind == EventType.OnAgentBeginEvent:
            assert args[0].context.event is event
            observed.append(current_message_event.get())
        return False

    monkeypatch.setattr(hooks, "call_event_hook", observe)

    async def respond(**kwargs):
        assert current_message_event.get() is None
        assert current_chat_origin.get().umo == sdk.scope.umo
        assert current_chat_origin.get().conversation_id == sdk.conversation.cid
        entered.set()
        await asyncio.Event().wait()

    sdk.provider.text_chat.side_effect = respond
    sdk.event.role = "admin"
    sdk.event.set_extra("_api_key_allow_admin_role", False)
    with event_context(sdk.event):
        run = await sdk.context.agent.run_turn(
            umo=sdk.event.unified_msg_origin,
            input_message=[PlainInput(text="Work")],
            send_to_user=False,
        )
        await asyncio.wait_for(entered.wait(), 3)
        assert observed[0].get_sender_id() == "alice"
        assert observed[0].role == "member"
        await asyncio.wait_for(sdk.context.agent.close(), 3)
    assert (await run.result()).status == TurnStatus.CANCELLED
    assert sdk.conversation.history == "[]"


@pytest.mark.asyncio
async def test_stop_targets_registered_turns_across_runtimes(sdk):
    """Stop native and external work by UMO even after the profile changes."""
    from astrbot.builtin_stars.builtin_commands.commands.conversation import (
        ConversationCommands,
    )
    from astrbot.core.pipeline.context import PipelineContext
    from astrbot.core.pipeline.process_stage.method.agent_request import (
        AgentRequestSubStage,
    )
    from astrbot.core.platform.astr_message_event import AstrMessageEvent

    entered = asyncio.Event()

    async def respond(**kwargs):
        entered.set()
        await asyncio.Event().wait()

    sdk.provider.text_chat.side_effect = respond
    native = await sdk.context.agent.run_turn(
        umo=sdk.event.unified_msg_origin,
        input_message=[PlainInput(text="Native input")],
        send_to_user=False,
    )
    await asyncio.wait_for(entered.wait(), 3)
    queued = await native.follow_up(input_message=[PlainInput(text="Queued input")])

    sdk.config["agent"] = {"runtime": "memory", "config": {}}
    sdk.config["provider_settings"]["wake_prefix"] = "ask "
    sdk.memory.release = asyncio.Event()
    event = AstrMessageEvent(
        "ask External input",
        sdk.event.message_obj,
        sdk.event.platform_meta,
        sdk.event.session_id,
    )
    stage = AgentRequestSubStage()
    await stage.initialize(
        PipelineContext(
            sdk.config,
            sdk.context._star_manager,
            "profile",
            agent_runtimes=sdk.runtimes,
        )
    )
    platform_turn = asyncio.create_task(anext(stage.process(event)))
    session_id, _ = await asyncio.wait_for(sdk.memory.started.get(), 3)
    external = sdk.memory.handles[session_id]
    external.request_stop_turn = AsyncMock(return_value=False)
    external.cancel_turn = AsyncMock()

    sdk.config["agent"]["runtime"] = "dify"
    commands = ConversationCommands(sdk.context)
    await commands.stop(sdk.event)
    await commands.stop(sdk.event)

    first, second, _ = await asyncio.wait_for(
        asyncio.gather(
            native.result(), queued.result(), platform_turn, return_exceptions=True
        ),
        3,
    )
    assert first.status == second.status == TurnStatus.CANCELLED
    assert platform_turn.cancelled()
    external.request_stop_turn.assert_awaited_once()
    external.cancel_turn.assert_awaited_once()
    assert "Output stopped." in sdk.conversation.history
    assert "Queued input" not in sdk.conversation.history
    sdk.provider.text_chat.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("compression_fails", [False, True])
async def test_steering_reuses_native_safe_boundary(sdk, compression_fails):
    """Submit SDK text to the actual runner and settle its persistence receipt."""
    from astrbot.core.conversation_mgr import ConversationManager
    from astrbot.core.provider.entities import TokenUsage

    if compression_fails:
        conversation = await sdk.db.create_conversation(sdk.scope.umo, "test")
        manager = sdk.context.conversation_manager = ConversationManager(sdk.db)
        manager.session_conversations[sdk.scope.umo] = conversation.conversation_id
        sdk.provider.provider_config["max_context_tokens"] = 10_000
    entered, release = asyncio.Event(), asyncio.Event()

    class WaitTool(FunctionTool):
        async def call(self, context):
            entered.set()
            await release.wait()
            return "Tool completed"

    sdk.manager.func_list.append(
        WaitTool(name="wait_for_result", description="Wait for a result", parameters={})
    )
    sdk.provider.text_chat.side_effect = [
        LLMResponse(
            role="assistant",
            tools_call_name=["wait_for_result"],
            tools_call_ids=["call-1"],
            tools_call_args=[{}],
            usage=TokenUsage(input_other=8_200),
        ),
        RuntimeError("summary failed")
        if compression_fails
        else LLMResponse(role="assistant", completion_text="Done"),
    ]
    run = await sdk.context.agent.run_turn(
        umo=sdk.event.unified_msg_origin,
        input_message=[PlainInput(text="Analyze")],
        send_to_user=False,
    )
    await asyncio.wait_for(entered.wait(), 3)
    receipt = await run.steer(input_message=[PlainInput(text="Focus on safety")])
    assert receipt is not None
    release.set()
    result = await asyncio.wait_for(run.result(), 3)
    if compression_fails:
        assert "Context compression failed" in result.error.message
        saved = await sdk.db.get_conversation_by_id(conversation.conversation_id)
        assert str(saved.content).count("Focus on safety") == 1
    else:
        assert "Focus on safety" in sdk.conversation.history
    assert await receipt
    assert await run.steer(input_message=[PlainInput(text="Too late")]) is None


@pytest.mark.asyncio
async def test_portable_media_uses_the_normal_input_preprocessor(sdk, tmp_path):
    """Keep image and file input on the same preparation path as normal messages."""
    from PIL import Image as PILImage

    image = tmp_path / "frame.png"
    document = tmp_path / "notes.txt"
    PILImage.new("RGB", (4, 4), "blue").save(image)
    document.write_text("Safety notes", encoding="utf-8")
    run = await sdk.context.agent.run_turn(
        umo=sdk.event.unified_msg_origin,
        input_message=[
            PlainInput(text="Analyze these attachments"),
            ImageInput(path=str(image)),
            FileInput(path=str(document), text="notes.txt"),
        ],
        send_to_user=False,
    )
    assert (await asyncio.wait_for(run.result(), 3)).status == TurnStatus.COMPLETED
    model_input = json.dumps(sdk.provider.text_chat.await_args.kwargs["contexts"])
    assert "image_url" in model_input
    assert "notes.txt" in model_input
    assert document.exists() and image.exists()


@pytest.mark.asyncio
@pytest.mark.parametrize("delegated", [False, True])
async def test_native_sessions_persist_at_supported_execution_boundaries(
    sdk, delegated
):
    """Event-backed main sessions commit messages before the next model request."""
    from astrbot.core.agent.runtime import AgentInput
    from astrbot.core.agent.tool import FunctionTool, ToolSet
    from astrbot.core.conversation_mgr import ConversationManager

    seen = []

    class EchoTool(FunctionTool):
        async def call(self, context):
            seen.append((current_message_event.get(), context.context.event))
            return "tool output"

    tool = EchoTool(name="echo", description="Echo", parameters={})
    sdk.manager.func_list.append(tool)
    sdk.root.delegable_tools = ToolSet([tool])
    sdk.config["agent"]["config"]["subagents"]["enabled"] = True
    entered, release = asyncio.Event(), asyncio.Event()
    calls = 0

    async def respond(**kwargs):
        nonlocal calls
        assert current_message_event.get() is None
        calls += 1
        if calls == 1:
            return LLMResponse(
                role="assistant",
                tools_call_name=["echo"],
                tools_call_ids=["echo-call"],
                tools_call_args=[{}],
            )
        entered.set()
        await release.wait()
        return LLMResponse(role="assistant", completion_text="Done")

    sdk.provider.text_chat.side_effect = respond
    if delegated:
        agent = await sdk.service.spawn_configured(
            sdk.root, [{"type": "plain", "text": "Initial"}]
        )
        session = await sdk.native.open_session(
            session_id=agent["conversation_id"],
            options={"profile": "subagent"},
        )
        turn = None
    else:
        conversation = await sdk.db.create_conversation(sdk.scope.umo, "test")
        await sdk.db.update_conversation(conversation.conversation_id, token_usage=123)
        sdk.context.conversation_manager = ConversationManager(sdk.db)
        session = await sdk.context.agent.open_chat_session(
            sdk.scope.umo, "astrbot", session_id=conversation.conversation_id
        )
        sdk.event.set_extra("turn_id", "webchat-turn")
        turn = await sdk.context.agent.start_chat_turn(
            session,
            AgentInput(
                permissions=sdk.root.permissions,
                content=[PlainInput(text="Initial")],
            ),
            sdk.event,
            admit=AsyncMock(return_value=True),
        )
    try:
        await asyncio.wait_for(entered.wait(), 3)
        assert len(seen) == 1
        bound, source = seen[0]
        assert bound is source and source.unified_msg_origin == sdk.scope.umo
        history_before_reply = await session.history()
        if delegated:
            assert history_before_reply == []
        else:
            assert [message["role"] for message in history_before_reply] == [
                "user",
                "assistant",
                "tool",
            ]
        release.set()
        if turn is not None:
            assert (await turn.result()).text == "Done"
            assert (await sdk.db.get_conversation_by_id(session.id)).token_usage == 0
            events = await sdk.db.conversation_store.events(session.id)
            assert [
                event.type
                for event in events
                if event.type not in {"message.appended", "context.rebased"}
            ] == [
                "conversation.created",
                "conversation.updated",
                "turn.started",
                "system_prompt.snapshot",
                "conversation.updated",
                "turn.finished",
            ]
            assert (
                next(event for event in events if event.type == "turn.started").event_id
                == "webchat-turn"
            )
            assert events[-1].payload == {
                "turn_id": "webchat-turn",
                "status": "completed",
            }
        else:
            result = await sdk.service.wait(sdk.root, [agent["agent_id"]], 2000, "all")
            assert result["agents"][0]["result"] == "Done"
        history = await session.history()
        assert "Initial" in str(history)
        assert "tool output" in str(history)
        assert any(message.get("tool_call_id") == "echo-call" for message in history)
        assert history[-1]["role"] == "assistant"
    finally:
        release.set()


@pytest.mark.asyncio
async def test_history_save_failure_is_not_reported_as_success(sdk):
    """Execution completion waits for history, with a stable persistence failure."""
    sdk.context.conversation_manager.update_conversation.side_effect = RuntimeError(
        "storage unavailable"
    )
    run = await sdk.context.agent.run_turn(
        umo=sdk.event.unified_msg_origin,
        input_message=[PlainInput(text="Persist this turn")],
        send_to_user=False,
    )
    result = await run.result()
    assert result.status == TurnStatus.FAILED
    assert result.error.code == "history_save_failed"
    events = [event async for event in run.events()]
    terminal = [event for event in events if event.type == "turn.finished"]
    assert len(terminal) == 1
    assert terminal[0].payload.result == result


@pytest.mark.asyncio
async def test_usage_events_are_snapshots_of_the_reported_requests(sdk):
    """Final usage and event snapshots must not multiply request charges."""
    from astrbot.core.provider.entities import TokenUsage

    sdk.provider.text_chat.side_effect = [
        LLMResponse(
            role="assistant",
            completion_text="Done",
            usage=TokenUsage(input_other=10, input_cached=2, output=3),
        )
    ]
    run = await sdk.context.agent.run_turn(
        umo=sdk.event.unified_msg_origin,
        input_message=[PlainInput(text="Usage")],
        send_to_user=False,
    )
    result = await run.result()
    events = [event async for event in run.events()]
    requests = [event.payload for event in events if event.type == "request.finished"]
    assert len(requests) == 1
    assert result.usage.tokens.input_tokens == 12
    assert result.usage.tokens.cached_input_tokens == 2
    assert result.usage.tokens.total_tokens == 15
    assert result.usage.source == "requests"
    assert result.usage.complete
    snapshots = [
        event.payload.usage for event in events if event.type == "usage.updated"
    ]
    assert snapshots[-1] == result.usage
    assert all(snapshot.tokens.total_tokens == 15 for snapshot in snapshots)


@pytest.mark.asyncio
@pytest.mark.parametrize("send_to_user", [False, True])
async def test_registered_runtime_runs_without_native_request_construction(
    sdk, monkeypatch, send_to_user
):
    """The SDK admits public input and presents a foreign runtime's final output."""
    from astrbot.core.agent.runtime import AgentInput
    from astrbot.core.astr_agent_runtime.main_agent import builder

    sdk.config["agent"] = {"runtime": "memory", "config": {"model": "external"}}
    monkeypatch.setattr(
        builder,
        "build_main_agent",
        AsyncMock(side_effect=AssertionError("Native builder must not run")),
    )
    sdk.memory.open_session = AsyncMock(wraps=sdk.memory.open_session)
    run = await sdk.context.agent.run_turn(
        umo=sdk.event.unified_msg_origin,
        input_message=[PlainInput(text="External reply")],
        send_to_user=send_to_user,
    )
    result = await run.result()
    assert result.text == "External reply"
    assert type(sdk.memory.inputs[0]) is AgentInput
    assert sdk.memory.inputs[0].tools is not None
    assert sdk.memory.open_session.call_args.kwargs["options"] == {
        "config": {"model": "external"}
    }
    events = [event async for event in run.events()]
    assert all(event.session.runtime == "memory" for event in events)
    assert sdk.platform_send.await_count == int(send_to_user)
    if send_to_user:
        assert sdk.platform_send.await_args.args[1].get_plain_text() == "External reply"
    sdk.config["agent"]["runtime"] = "astrbot"
    follow_up = await run.follow_up(
        input_message=[PlainInput(text="Continue")], send_to_user=False
    )
    assert (await follow_up.get_session()).ref == (await run.get_session()).ref
    assert (await follow_up.result()).text == "Continue"
    sdk.provider.text_chat.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("targeted_wakeup", [False, True])
async def test_message_pipeline_accepts_a_core_only_runtime(
    sdk, monkeypatch, targeted_wakeup
):
    """A runtime implementation needs only Core input, session and output contracts."""
    from astrbot.core.agent.runtime import AgentSessionRef
    from astrbot.core.astr_agent_runtime.main_agent import builder
    from astrbot.core.pipeline.context import PipelineContext
    from astrbot.core.pipeline.process_stage.method.agent_request import (
        AgentRequestSubStage,
    )
    from astrbot.core.platform.agent_wakeup_event import AgentWakeupEvent
    from astrbot.core.platform.astr_message_event import AstrMessageEvent

    sdk.memory.open_session = AsyncMock(wraps=sdk.memory.open_session)
    sdk.config["agent"] = {"runtime": "memory", "config": {"model": "remote"}}
    sdk.config["provider_settings"]["wake_prefix"] = "ask "
    monkeypatch.setattr(
        builder,
        "build_main_agent",
        AsyncMock(side_effect=AssertionError("Native builder must not run")),
    )
    if targeted_wakeup:
        # An existing runtime session survives switching the profile to a legacy path.
        session = await sdk.context.agent.open_chat_session(
            sdk.event.unified_msg_origin, "memory"
        )
        sdk.config["agent"] = {"runtime": "dify", "config": {}}
        event = AgentWakeupEvent(
            context=sdk.context,
            session=sdk.event.session,
            platform_meta=sdk.event.platform_meta,
            prompt="External platform input",
            source="plugin",
            agent_session=AgentSessionRef("memory", session.id),
        )
    else:
        event = AstrMessageEvent(
            "ask   External platform input  \n",
            sdk.event.message_obj,
            sdk.event.platform_meta,
            sdk.event.session_id,
        )
    event.send_typing = AsyncMock()
    event.stop_typing = AsyncMock()
    event.send = AsyncMock()
    stage = AgentRequestSubStage()
    await stage.initialize(
        PipelineContext(
            sdk.config,
            sdk.context._star_manager,
            "profile",
            agent_runtimes=sdk.runtimes,
        )
    )
    outputs = []
    async for _ in stage.process(event):
        if event.get_result():
            outputs.append(event.get_result().get_plain_text())
    assert outputs == [
        "External platform input"
        if targeted_wakeup
        else "  External platform input  \n"
    ]
    assert sdk.memory.open_session.call_args.kwargs["options"] == (
        None if targeted_wakeup else {"config": {"model": "remote"}}
    )
    if not targeted_wakeup:
        assert event.message_str == "ask   External platform input  \n"
    sdk.provider.text_chat.assert_not_awaited()


@pytest.mark.asyncio
async def test_queued_foreign_input_refreshes_plugin_tools_and_skills(sdk, monkeypatch):
    """Revoking a profile plugin affects the next admitted turn's contributions."""
    from astrbot.core.skills.skill_manager import SkillInfo, SkillManager
    from astrbot.core.star import agent_capabilities

    sdk.config["agent"] = {"runtime": "memory", "config": {}}
    sdk.config["plugin_set"] = ["Allowed"]
    plugin = StarMetadata(
        name="Allowed", root_dir_name="allowed", activated=True, reserved=False
    )
    monkeypatch.setattr(agent_capabilities, "star_registry", [plugin])
    monkeypatch.setitem(agent_capabilities.star_map, "plugin.scope", plugin)
    tool = FunctionTool(
        name="scoped_tool",
        description="Scoped",
        parameters={"type": "object", "properties": {}},
        handler_module_path="plugin.scope",
    )
    sdk.context.get_llm_tool_manager().func_list.append(tool)
    skill = SkillInfo(
        name="scoped_skill",
        description="Scoped",
        path="SKILL.md",
        active=True,
        source_type="plugin",
        plugin_name="allowed",
        plugin_id=plugin.plugin_id,
    )
    monkeypatch.setattr(SkillManager, "list_skills", lambda *args, **kwargs: [skill])
    sdk.memory.release = asyncio.Event()
    first = await sdk.context.agent.run_turn(
        umo=sdk.event.unified_msg_origin,
        input_message=[PlainInput(text="First")],
        send_to_user=False,
    )
    await asyncio.wait_for(sdk.memory.started.get(), 2)
    assert sdk.memory.inputs[0].tools.get_tool("scoped_tool") is not None
    assert (
        sdk.memory.inputs[0].tools.get_tool("scoped_tool").resource_ref.source_id
        == plugin.plugin_id
    )
    assert [entry.name for entry in sdk.memory.inputs[0].skills] == ["scoped_skill"]
    queued = await first.follow_up(input_message=[PlainInput(text="Second")])
    sdk.config["plugin_set"] = []
    sdk.memory.release.set()
    await first.result()
    assert (await queued.result()).status == TurnStatus.COMPLETED
    assert sdk.memory.inputs[1].tools.get_tool("scoped_tool") is None
    assert sdk.memory.inputs[1].skills == []


@pytest.mark.asyncio
async def test_in_memory_native_session_isolates_tools_and_history(sdk):
    """Explicitly empty tools and private history survive a follow-up.

    Args:
        sdk: Host with a registered native runtime and an offline model.
    """
    from astrbot.core.agent.runtime import AgentInput, AgentPermissions
    from astrbot.core.agent.tool import ToolSet

    async def respond(**kwargs):
        assert current_message_event.get() is None
        return LLMResponse(role="assistant", completion_text="Done")

    sdk.provider.text_chat.side_effect = respond
    ambient = FunctionTool(name="ambient", description="Host tool", parameters={})
    sdk.manager.func_list.append(ambient)
    tools = ToolSet()
    session = await sdk.context.agent.open_session(
        runtime="astrbot",
        options={
            "provider_id": "model",
            "system_prompt": "Private instructions",
            "tools": tools,
            "persistent": False,
        },
    )
    tools.add_tool(ambient)
    sdk.event.role = "admin"
    with event_context(sdk.event):
        first = await session.run_turn(
            AgentInput(
                permissions=AgentPermissions(), content=[PlainInput(text="First")]
            )
        )
    assert (await first.result()).text == "Done"
    history = await session.history()
    assert [item["role"] for item in history] == ["user", "assistant"]
    history[0]["content"] = "Mutated"
    second = await first.follow_up(
        AgentInput(permissions=AgentPermissions(), content=[PlainInput(text="Second")])
    )
    assert (await second.result()).status == TurnStatus.COMPLETED
    for call in sdk.provider.text_chat.await_args_list:
        assert call.kwargs["func_tool"] is None
    messages = sdk.provider.text_chat.await_args.kwargs["contexts"]
    assert messages[0] == {"role": "system", "content": "Private instructions"}
    assert messages[1:] == (await session.history())[:-1]
    assert "First" in json.dumps(messages)
    assert "Mutated" not in json.dumps(messages)
    sdk.platform_send.assert_not_awaited()
    sdk.context.conversation_manager.update_conversation.assert_not_awaited()
    await session.close()
    assert await session.history() == []
    with pytest.raises(ValueError, match="persistent"):
        await sdk.context.agent.open_session(
            runtime="astrbot", options={"persistent": True}
        )


@pytest.mark.asyncio
async def test_in_memory_turn_can_only_narrow_session_tools(sdk):
    """A model asking for a denied tool must never reach its handler.

    Args:
        sdk: Host with a native runtime and an offline model.
    """
    from astrbot.core.agent.runtime import AgentInput, AgentPermissions
    from astrbot.core.agent.tool import ToolSet

    write = AsyncMock(return_value="ok")
    reader = FunctionTool(name="read", description="Read", parameters={})
    writer = FunctionTool(
        name="write", description="Write", parameters={}, handler=write
    )
    other = FunctionTool(name="other", description="Other", parameters={})
    session = await sdk.context.agent.open_session(
        runtime="astrbot", options={"tools": [reader, writer]}
    )
    for allowed, expected in (
        (ToolSet(), []),
        (ToolSet([reader, copy.copy(writer), other]), ["read"]),
        (None, ["read", "write"]),
    ):
        write.reset_mock()
        sdk.provider.text_chat.side_effect = [
            LLMResponse(
                role="assistant",
                tools_call_name=["write"],
                tools_call_ids=[f"write-{len(expected)}"],
                tools_call_args=[{}],
            ),
            LLMResponse(role="assistant", completion_text="Done"),
        ]
        turn = await session.run_turn(
            AgentInput(
                permissions=AgentPermissions(),
                content=[PlainInput(text="Try writing")],
                tools=allowed,
            )
        )
        assert (await turn.result()).text == "Done"
        offered = sdk.provider.text_chat.await_args_list[-2].kwargs["func_tool"]
        assert (offered.names() if offered else []) == expected
        assert write.await_count == int("write" in expected)


@pytest.mark.asyncio
async def test_host_serializes_first_chat_and_rejects_unowned_targets(sdk):
    """Create once and never fall back when opening a pinned session.

    Args:
        sdk: Host with native and external runtimes.
    """
    agent = sdk.context.agent
    manager = sdk.context.conversation_manager
    manager.get_curr_conversation_id.return_value = None
    umo = sdk.event.unified_msg_origin

    async def create(*args, **kwargs):
        await asyncio.sleep(0)
        manager.get_curr_conversation_id.return_value = sdk.conversation.cid
        return sdk.conversation.cid

    manager.new_conversation = AsyncMock(side_effect=create)
    for name in ("astrbot", "memory"):
        sessions = await asyncio.gather(
            *(agent.open_chat_session(umo, name) for _ in range(4))
        )
        assert all(session is sessions[0] for session in sessions)
        with pytest.raises(ValueError, match="another UMO"):
            await agent.open_chat_session("other", name, session_id=sessions[0].id)
        with pytest.raises(ValueError, match="missing"):
            await agent.open_chat_session(umo, name, session_id="missing")
    manager.new_conversation.assert_awaited_once()


@pytest.mark.asyncio
async def test_session_runtime_is_selected_per_call_and_chat_ownership_is_preserved(
    sdk,
):
    """Creating sessions on the same host must not make them chat targets.

    Args:
        sdk: Host with two runtimes and a pre-existing chat.
    """
    service = sdk.context.agent
    umo = sdk.event.unified_msg_origin
    with event_context(sdk.event):
        native = await service.open_session(runtime="astrbot")
        remote = await service.open_session(runtime="memory")
    chat = await service.open_chat_session(umo, "memory")
    assert native.runtime_name == "astrbot"
    assert remote.runtime_name == "memory"
    with pytest.raises(ValueError, match="another UMO"):
        await service.open_chat_session(umo, "memory", session_id=remote.id)
    assert await service.open_chat_session(umo, "memory") is chat
    await service.close()
    assert native.closed and remote.closed and chat.closed


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["completed", "stopped", "error", "cancelled"])
async def test_custom_runtime_chat_hooks(sdk, monkeypatch, outcome):
    """Exercise plugin dispatch from a foreign runtime without passing it an event.

    Args:
        sdk: Core with a registered foreign runtime.
        monkeypatch: Fixture for installing plugin handlers and a custom loop.
        outcome: Path through the loop, including stops and failures.
    """
    from mcp.types import CallToolResult

    from astrbot.api.agents import AgentInput, PlainOutput, TurnResult
    from astrbot.core.config.runtime import MessageConfig, current_message_config
    from astrbot.core.pipeline import context_utils
    from astrbot.core.provider.entities import ProviderRequest
    from astrbot.core.star.star_handler import StarHandlerMetadata

    agent = sdk.context.agent
    session = await agent.open_chat_session(sdk.scope.umo, "memory")
    scope = MessageConfig(sdk.scope.umo, sdk.config, sdk.context, frozenset())
    entered = asyncio.Event()
    seen = []
    request = ProviderRequest(prompt="initial")
    response = LLMResponse(role="assistant", completion_text="answer")
    tool = FunctionTool(name="lookup", description="Lookup", parameters={})
    output = CallToolResult(content=[])

    def handlers(kind, **kwargs):
        async def plugin(event, *args):
            assert current_message_config.get() is scope
            seen.append((kind, event, current_message_event.get(), args))
            if kind == EventType.OnLLMRequestEvent:
                args[0].prompt = "edited"
                if outcome == "stopped":
                    event.stop_event()
            if kind == EventType.OnLLMResponseEvent:
                args[0].completion_text = "final"

        return [
            StarHandlerMetadata(kind, "test.plugin", "plugin", __name__, plugin, [])
        ]

    async def execute(turn):
        assert current_message_event.get() is None
        if await turn.hooks.on_llm_request(request):
            return TurnResult(reason="skipped")
        assert current_message_event.get() is None
        assert current_message_config.get() is None
        assert request.prompt == "edited"
        entered.set()
        if outcome == "error":
            raise ValueError("runtime failed")
        if outcome == "cancelled":
            await asyncio.Future()
        await turn.hooks.on_tool_start(tool, {})
        await turn.hooks.on_tool_end(tool, {}, output)
        await turn.hooks.on_llm_response(response)
        assert current_message_event.get() is None
        return TurnResult(content=(PlainOutput(text=response.completion_text),))

    monkeypatch.setattr(
        context_utils.star_handlers_registry, "get_handlers_by_event_type", handlers
    )
    monkeypatch.setattr(session, "execute_turn", execute)
    token = current_message_config.set(scope)
    try:
        turn = await agent.start_chat_turn(
            session,
            AgentInput(permissions=sdk.root.permissions),
            sdk.event,
            admit=AsyncMock(return_value=True),
        )
    finally:
        current_message_config.reset(token)
    if outcome == "cancelled":
        await asyncio.wait_for(entered.wait(), 2)
        await turn.cancel()
    result = await asyncio.wait_for(turn.result(), 2)
    expected = [EventType.OnAgentBeginEvent, EventType.OnLLMRequestEvent]
    if outcome == "completed":
        expected.extend(
            [
                EventType.OnUsingLLMToolEvent,
                EventType.OnLLMToolRespondEvent,
                EventType.OnLLMResponseEvent,
            ]
        )
        assert result.text == "final"
        assert seen[2][3] == (tool, {})
        assert seen[3][3] == (tool, {}, output)
    elif outcome == "stopped":
        assert result.reason == "skipped"
    elif outcome == "error":
        assert result.status == TurnStatus.FAILED
    else:
        assert result.status == TurnStatus.CANCELLED
    assert await turn.hooks.on_llm_request(request) is False
    assert [entry[0] for entry in seen] == [*expected, EventType.OnAgentDoneEvent]
    assert all(event is bound is sdk.event for _, event, bound, _ in seen)
    wrapper, last = seen[-1][3]
    assert wrapper is seen[0][3][0]
    assert wrapper.run_end_reason == ("completed" if outcome == "stopped" else outcome)
    assert wrapper.run_error == ("runtime failed" if outcome == "error" else None)
    assert last is (response if outcome == "completed" else None)


@pytest.mark.asyncio
async def test_select_agent_runtime_routes_single_event_without_mutating_profile(
    sdk, monkeypatch
):
    """Plugin handlers can route one event to a registered runtime without profile mutation."""
    from astrbot.core.pipeline.context import PipelineContext
    from astrbot.core.pipeline.process_stage.stage import ProcessStage
    from astrbot.core.pipeline.respond.stage import RespondStage
    from astrbot.core.pipeline.scheduler import PipelineScheduler
    from astrbot.core.platform.astr_message_event import AstrMessageEvent
    from astrbot.core.star.star import star_map
    from astrbot.core.star.star_handler import StarHandlerMetadata

    sdk.memory.open_session = AsyncMock(wraps=sdk.memory.open_session)
    caller_cfg = {"model": "ephemeral", "misc": {"follow_up_mode": "queue"}}

    async def route_to_memory(event: AstrMessageEvent):
        event.select_agent_runtime("memory", config=caller_cfg)
        caller_cfg["model"] = "mutated-after-select"

    monkeypatch.setitem(star_map, __name__, StarMetadata(name="router"))
    ctx = PipelineContext(
        sdk.config, sdk.context._star_manager, "test", agent_runtimes=sdk.runtimes
    )
    scheduler = PipelineScheduler(ctx)
    scheduler.stages = [ProcessStage(), RespondStage()]
    for stage in scheduler.stages:
        await stage.initialize(ctx)

    # Even with no chat provider available, the custom runtime handles the selected event.
    sdk.context.get_using_provider_async = AsyncMock(return_value=None)
    routed = AstrMessageEvent(
        "Routed turn",
        sdk.event.message_obj,
        sdk.event.platform_meta,
        sdk.event.session_id,
    )
    routed.is_at_or_wake_command = True
    routed.send_typing = AsyncMock()
    routed.stop_typing = AsyncMock()
    routed.send = AsyncMock()
    routed.set_extra(
        "activated_handlers",
        [StarHandlerMetadata.create(EventType.AdapterMessageEvent, route_to_memory)],
    )
    await scheduler.execute(routed)

    assert routed.send.await_count == 1
    assert routed.send.await_args.args[0].get_plain_text() == "Routed turn"
    assert sdk.memory.open_session.call_args.kwargs["options"] == {
        "config": {"model": "ephemeral", "misc": {"follow_up_mode": "queue"}}
    }
    sdk.provider.text_chat.assert_not_awaited()
    assert sdk.config["agent"]["runtime"] == "astrbot"

    # A different per-event config on the same UMO opens a separate session rather
    # than silently reusing the earlier session's options, while repeating the first
    # config resumes the first session.
    def make_msg(text: str) -> AstrMessageEvent:
        msg = AstrMessageEvent(
            text,
            sdk.event.message_obj,
            sdk.event.platform_meta,
            sdk.event.session_id,
        )
        msg.is_at_or_wake_command = True
        msg.send_typing = AsyncMock()
        msg.stop_typing = AsyncMock()
        msg.send = AsyncMock()
        return msg

    second = make_msg("Alternate config turn")
    second.select_agent_runtime("memory", config={"model": "alternate"})
    await scheduler.execute(second)
    assert sdk.memory.open_session.call_args.kwargs["options"] == {
        "config": {"model": "alternate"}
    }
    assert len(sdk.memory.sessions) == 2

    resumed = make_msg("Resume first config")
    resumed.select_agent_runtime(
        "memory", config={"model": "ephemeral", "misc": {"follow_up_mode": "queue"}}
    )
    await scheduler.execute(resumed)
    assert len(sdk.memory.sessions) == 2
    first_sid = next(iter(sdk.memory.sessions))
    assert len(sdk.memory.sessions[first_sid]) == 2

    # Subsequent unselected events on the same UMO continue using the profile runtime.
    sdk.context.get_using_provider_async = AsyncMock(return_value=sdk.provider)
    normal = make_msg("Default turn")
    await scheduler.execute(normal)

    assert sdk.provider.text_chat.await_count == 1
    assert normal.send.await_args.args[0].get_plain_text() == "Done"


@pytest.mark.asyncio
async def test_select_agent_runtime_skips_unavailable_runtime_without_default_fallback(
    sdk, monkeypatch
):
    """Explicit selection of a missing runtime or invalid config fails closed once."""
    from unittest.mock import MagicMock

    from astrbot.core.pipeline.context import PipelineContext
    from astrbot.core.pipeline.process_stage.stage import ProcessStage
    from astrbot.core.pipeline.respond.stage import RespondStage
    from astrbot.core.pipeline.scheduler import PipelineScheduler
    from astrbot.core.platform.astr_message_event import AstrMessageEvent
    from astrbot.core.star.star import star_map
    from astrbot.core.star.star_handler import StarHandlerMetadata

    monkeypatch.setitem(star_map, __name__, StarMetadata(name="router"))
    ctx = PipelineContext(
        sdk.config, sdk.context._star_manager, "test", agent_runtimes=sdk.runtimes
    )
    scheduler = PipelineScheduler(ctx)
    scheduler.stages = [ProcessStage(), RespondStage()]
    for stage in scheduler.stages:
        await stage.initialize(ctx)

    event = AstrMessageEvent(
        "Hello",
        sdk.event.message_obj,
        sdk.event.platform_meta,
        sdk.event.session_id,
    )
    event.is_at_or_wake_command = True
    event.send_typing = AsyncMock()
    event.stop_typing = AsyncMock()
    event.send = AsyncMock()
    event.trace.record = MagicMock(wraps=event.trace.record)

    with pytest.raises(ValueError, match="Invalid"):
        event.select_agent_runtime("")
    with pytest.raises(ValueError, match="Invalid"):
        event.select_agent_runtime(" memory ")
    with pytest.raises(TypeError, match="dict"):
        event.select_agent_runtime("memory", config=["invalid"])  # type: ignore[arg-type]

    async def route_missing_with_request(ev: AstrMessageEvent):
        ev.select_agent_runtime("missing_runtime")
        yield ev.request_llm(prompt="Hello")

    event.set_extra(
        "activated_handlers",
        [
            StarHandlerMetadata.create(
                EventType.AdapterMessageEvent, route_missing_with_request
            )
        ],
    )
    await scheduler.execute(event)
    agent_starts = [
        call
        for call in event.trace.record.call_args_list
        if call.args and call.args[0] == "agent_start"
    ]
    assert len(agent_starts) == 1
    assert event.send.await_count == 0
    sdk.provider.text_chat.assert_not_awaited()

    bad_cfg_event = AstrMessageEvent(
        "Bad config",
        sdk.event.message_obj,
        sdk.event.platform_meta,
        sdk.event.session_id,
    )
    bad_cfg_event.is_at_or_wake_command = True
    bad_cfg_event.send = AsyncMock()
    bad_cfg_event.select_agent_runtime(
        "astrbot", config={"subagents": {"max_concurrent_agents": 0}}
    )
    await scheduler.execute(bad_cfg_event)
    assert bad_cfg_event.send.await_count == 0

    # Non-ValueError normalizer rejections also fail closed without aborting pipeline.
    monkeypatch.setattr(
        sdk.memory, "normalize_config", MagicMock(side_effect=TypeError("bad schema"))
    )
    type_err_event = AstrMessageEvent(
        "Bad custom config",
        sdk.event.message_obj,
        sdk.event.platform_meta,
        sdk.event.session_id,
    )
    type_err_event.is_at_or_wake_command = True
    type_err_event.send = AsyncMock()
    type_err_event.select_agent_runtime("memory", config={"broken": 1})
    await scheduler.execute(type_err_event)
    assert type_err_event.send.await_count == 0
    sdk.provider.text_chat.assert_not_awaited()


@pytest.mark.asyncio
async def test_select_agent_runtime_preserves_targeted_wakeup_and_supports_third_party(
    sdk, monkeypatch
):
    """Pinned wakeup sessions keep affinity, while ordinary events can select third-party runners."""
    from unittest.mock import MagicMock

    from astrbot.core.agent.runtime import AgentSessionRef
    from astrbot.core.pipeline.context import PipelineContext
    from astrbot.core.pipeline.process_stage.method.agent_request import (
        AgentRequestSubStage,
    )
    from astrbot.core.pipeline.process_stage.method.agent_sub_stages import third_party
    from astrbot.core.platform.agent_wakeup_event import AgentWakeupEvent
    from astrbot.core.platform.astr_message_event import AstrMessageEvent

    stage = AgentRequestSubStage()
    await stage.initialize(
        PipelineContext(
            sdk.config,
            sdk.context._star_manager,
            "profile",
            agent_runtimes=sdk.runtimes,
        )
    )

    session = await sdk.context.agent.open_chat_session(
        sdk.event.unified_msg_origin, "memory"
    )
    wakeup = AgentWakeupEvent(
        context=sdk.context,
        session=sdk.event.session,
        platform_meta=sdk.event.platform_meta,
        prompt="Pinned wakeup",
        source="plugin",
        agent_session=AgentSessionRef("memory", session.id),
    )
    wakeup.select_agent_runtime("astrbot")
    wakeup_outputs = [
        wakeup.get_result().get_plain_text()
        async for _ in stage.process(wakeup)
        if wakeup.get_result()
    ]
    assert wakeup_outputs == ["Pinned wakeup"]
    sdk.provider.text_chat.assert_not_awaited()

    runner = MagicMock()
    runner.reset = AsyncMock()
    runner.get_final_llm_resp.return_value = LLMResponse(
        role="assistant",
        result_chain=MessageChain().message("Dify reply"),
    )
    runner.close = AsyncMock()

    async def step_until_done(max_step: int = 30):
        _ = max_step
        if False:
            yield None

    runner.step_until_done = step_until_done

    factory = MagicMock()
    factory.__getitem__.return_value = MagicMock(return_value=runner)
    monkeypatch.setattr(third_party, "DifyAgentRunner", factory)
    monkeypatch.setattr(third_party, "call_event_hook", AsyncMock(return_value=False))
    monkeypatch.setattr(third_party.Metric, "upload", AsyncMock(return_value=None))

    dify_event = AstrMessageEvent(
        "Ask dify",
        sdk.event.message_obj,
        sdk.event.platform_meta,
        sdk.event.session_id,
    )
    dify_event.select_agent_runtime("dify", config={"dify_api_key": "per-event-secret"})
    async for _ in stage.process(dify_event):
        pass
    assert dify_event.get_result() is not None
    assert dify_event.get_result().get_plain_text() == "Dify reply"
    assert (
        runner.reset.await_args.kwargs["provider_config"]["dify_api_key"]
        == "per-event-secret"
    )
    assert sdk.config["agent"]["runtime"] == "astrbot"
