"""Shared event lifecycle regression coverage for messages and Cron jobs."""

import asyncio
import json
from unittest.mock import AsyncMock, MagicMock

import pytest
from opentelemetry.trace import format_trace_id, get_current_span

from astrbot.core.log import _log_context, log_context
from astrbot.core.pipeline import scheduler as scheduler_module
from astrbot.core.platform.astr_message_event import AstrMessageEvent, event_context
from astrbot.core.platform.astrbot_message import AstrBotMessage, MessageMember
from astrbot.core.platform.message_type import MessageType
from astrbot.core.platform.platform_metadata import PlatformMetadata
from astrbot.core.utils import trace as trace_module
from astrbot.core.utils.active_event_registry import active_event_registry
from astrbot.core.utils.trace import trace_execution
from astrbot.core.utils.trace_store import TraceStore


@pytest.fixture
def frames(monkeypatch):
    """Capture trace updates without opening the production database.

    Args:
        monkeypatch: Pytest patch manager.

    Returns:
        Immutable persistence snapshots from the tested execution.
    """
    captured = []
    store = MagicMock()
    store.append.side_effect = lambda packet, **kwargs: (
        captured.append(json.loads(json.dumps(packet))) or True
    )
    monkeypatch.setitem(trace_module.astrbot_config, "trace_enable", True)
    monkeypatch.setattr(trace_module, "get_trace_store", lambda *_: store)
    monkeypatch.setattr(trace_module, "_get_log_broker", lambda: None)
    return captured


@pytest.fixture
def event(frames):
    """Create an event after test-only trace persistence is installed.

    Args:
        frames: Captured trace snapshots.

    Returns:
        Message event with a real trace model.
    """
    message = AstrBotMessage()
    message.type = MessageType.FRIEND_MESSAGE
    message.sender = MessageMember(user_id="test-user", nickname="Test User")
    message.message = []
    return AstrMessageEvent(
        "Test event",
        message,
        PlatformMetadata(id="test", name="test-platform", description="Test"),
        "execution-test",
    )


@pytest.mark.parametrize(
    "failure", [None, RuntimeError("failed"), asyncio.CancelledError()]
)
def test_event_scope_finishes_and_restores_context(event, frames, tmp_path, failure):
    """Finish success, failure, and cancellation without swallowing exceptions.

    Args:
        event: Message event to execute.
        frames: Captured trace snapshots.
        tmp_path: Temporary attachment directory.
        failure: Optional failure raised by event processing.
    """
    attachment = tmp_path / "attachment.txt"
    attachment.write_text("temporary", encoding="utf-8")
    event.track_temporary_local_file(str(attachment))
    try:
        with (
            log_context(event.get_platform_id(), event.get_platform_name()),
            event_context(event),
            trace_execution(event.trace),
        ):
            root_context = get_current_span()
            platform_context = _log_context.get()
            assert (
                format_trace_id(root_context.get_span_context().trace_id)
                == event.trace.trace_id
            )
            assert platform_context.platform_id == "test"
            assert event in active_event_registry._events[event.unified_msg_origin]
            event.trace.record("agent_start", kind="agent")
            if failure:
                raise failure
            event.trace.record("agent_end", status="success")
            assert frames[-1]["trace"]["state"] == "running"
    except BaseException as exc:
        assert failure is exc
    else:
        assert failure is None
    root = frames[-1]["span"]
    assert frames[-1]["trace"]["state"] == "completed"
    assert frames[0]["trace"]["name"] == "AstrMessageEvent"
    assert frames[0]["trace"]["attributes"]["astrbot.kind"] == "message"
    assert root["span_id"] == event.trace.span_id
    assert root["status"]["code"] == (2 if failure else 1)
    if failure:
        assert root["status"]["message"] == (str(failure) or type(failure).__name__)
    assert not event.trace._pending
    assert not get_current_span().get_span_context().is_valid
    assert _log_context.get() is None
    assert not root_context.is_recording() and not platform_context.active
    assert event.unified_msg_origin not in active_event_registry._events
    assert not attachment.exists()


def test_nested_event_scopes_do_not_finish_early(event, frames):
    """Allow nested entry points without finishing or rebinding the event.

    Args:
        event: Message event to execute.
        frames: Captured trace snapshots.
    """
    assert not hasattr(event, "execution")
    with trace_execution(event.trace):
        with event_context(event):
            event.trace.record("agent_start")
            context = get_current_span()
            with event_context(event), trace_execution(event.trace):
                assert get_current_span() is context
            assert event in active_event_registry._events[event.unified_msg_origin]
            event.trace.record("agent_end", status="success")
        assert event.trace._summary["state"] == "running"
        assert event.unified_msg_origin not in active_event_registry._events
    final_count = len(frames)
    event.trace.record("pipeline_end", status="success")
    assert len(frames) == final_count
    assert (
        sum(
            packet.get("span", {}).get("span_id") == event.trace.span_id
            and bool(packet.get("span", {}).get("end_time_unix_nano"))
            for packet in frames
        )
        == 1
    )


def test_event_completion_reaches_sqlite(event, frames, tmp_path, monkeypatch):
    """Persist completion only after the event scope, not after its response.

    Args:
        event: Message event to execute.
        frames: Initial captured trace snapshots.
        tmp_path: Temporary database directory.
        monkeypatch: Pytest patch manager.
    """
    store = TraceStore(tmp_path / "traces.db", {})
    monkeypatch.setattr(trace_module, "get_trace_store", lambda *_: store)
    try:
        for frame in frames:
            assert store.append(frame)
        with event_context(event), trace_execution(event.trace):
            event.trace.record(
                "response_sent", kind="response", source="core", message="Done"
            )
            assert store.flush()
            assert store.get_trace(event.trace.trace_id)["trace"]["state"] == "running"
        assert store.flush()
        detail = store.get_trace(event.trace.trace_id)
        assert detail["trace"]["state"] == "completed"
        root = next(span for span in detail["spans"] if not span["parent_span_id"])
        assert root["end_time_unix_nano"]
        assert root["status"]["code"] == 1
    finally:
        store.close()


@pytest.mark.asyncio
async def test_task_cancellation_finishes_event(event, frames):
    """Close the root when an awaited event task is actually cancelled.

    Args:
        event: Message event to execute.
        frames: Captured trace snapshots.
    """
    started = asyncio.Event()

    async def execute():
        with event_context(event), trace_execution(event.trace):
            started.set()
            await asyncio.Event().wait()

    task = asyncio.create_task(execute())
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert frames[-1]["trace"]["state"] == "completed"
    assert frames[-1]["span"]["status"] == {"code": 2, "message": "CancelledError"}
    assert event.unified_msg_origin not in active_event_registry._events
    assert not get_current_span().get_span_context().is_valid


@pytest.mark.asyncio
@pytest.mark.parametrize("failure_at", [None, "stages", "delivery"])
async def test_scheduler_uses_event_scope(event, frames, monkeypatch, failure_at):
    """Finish ordinary messages only after stages and closing delivery.

    Args:
        event: Message event to execute.
        frames: Captured trace snapshots.
        monkeypatch: Pytest patch manager.
        failure_at: Optional processing step that fails.
    """
    scheduler = object.__new__(scheduler_module.PipelineScheduler)
    scheduler.ctx = MagicMock()
    scheduler.ctx.plugin_manager.context.astrbot_config_mgr._create_message_config.return_value = (
        {},
        frozenset(),
    )

    async def process(current):
        assert current is event
        assert frames[-1]["trace"]["state"] == "running"
        if failure_at == "stages":
            raise RuntimeError("stage failed")

    async def deliver(message):
        assert message is None
        assert frames[-1]["trace"]["state"] == "running"
        if failure_at == "delivery":
            raise RuntimeError("delivery failed")

    scheduler._process_stages = AsyncMock(side_effect=process)
    event.send = AsyncMock(side_effect=deliver)
    monkeypatch.setattr(scheduler_module, "WebChatMessageEvent", AstrMessageEvent)
    if failure_at:
        with pytest.raises(RuntimeError):
            await scheduler.execute(event)
    else:
        await scheduler.execute(event)
    assert event.send.await_count == int(failure_at != "stages")
    assert frames[-1]["trace"]["state"] == "completed"
    assert frames[-1]["span"]["status"]["code"] == (2 if failure_at else 1)


@pytest.mark.asyncio
async def test_respond_stage_closes_async_stream_on_send_streaming_failure(event):
    """Close both traced_stream and result.async_stream when streaming delivery aborts."""
    from astrbot.core.message.message_event_result import (
        MessageChain,
        MessageEventResult,
        ResultContentType,
    )
    from astrbot.core.pipeline.respond.stage import RespondStage

    stream_closed = False

    async def failing_stream():
        nonlocal stream_closed
        try:
            yield MessageChain().message("chunk-1")
            yield MessageChain().message("chunk-2")
        finally:
            stream_closed = True

    stage = RespondStage()
    stage.config = {}
    event.set_result(
        MessageEventResult()
        .set_result_content_type(ResultContentType.STREAMING_RESULT)
        .set_async_stream(failing_stream())
    )

    async def abort_mid_stream(generator, _realtime_segmenting):
        async for _ in generator:
            raise RuntimeError("ws disconnected mid-stream")

    event.send_streaming = AsyncMock(side_effect=abort_mid_stream)

    with pytest.raises(RuntimeError, match="ws disconnected mid-stream"):
        await stage.process(event)

    assert stream_closed is True


@pytest.mark.asyncio
async def test_pipeline_closes_suspended_plugin_handler_on_downstream_failure(
    event, monkeypatch
):
    """Unwind ProcessStage -> StarRequestSubStage -> call_handler on downstream error."""
    from types import SimpleNamespace

    from astrbot.core.message.message_event_result import MessageEventResult
    from astrbot.core.pipeline.process_stage.method import star_request
    from astrbot.core.pipeline.process_stage.stage import ProcessStage
    from astrbot.core.star.star_handler import EventType, StarHandlerMetadata

    handler_closed = False

    async def plugin_handler(_event):
        nonlocal handler_closed
        try:
            yield MessageEventResult().message("partial")
            yield MessageEventResult().message("never-reached")
        finally:
            handler_closed = True

    md = SimpleNamespace(
        name="demo_plugin", display_name="Demo Plugin", plugin_id="demo_plugin"
    )
    monkeypatch.setitem(star_request.star_map, "demo.module", md)

    meta = StarHandlerMetadata(
        event_type=EventType.AdapterMessageEvent,
        handler_full_name="demo.module:plugin_handler",
        handler_name="plugin_handler",
        handler_module_path="demo.module",
        handler=plugin_handler,
        event_filters=[],
        extras_configs={},
    )
    event.set_extra("activated_handlers", [meta])

    process_stage = ProcessStage()
    process_stage.ctx = SimpleNamespace(
        astrbot_config={"provider_settings": {"enable": False}}
    )
    process_stage.star_request_sub_stage = star_request.StarRequestSubStage()
    process_stage.star_request_sub_stage.ctx = process_stage.ctx

    async def failing_respond(_event):
        raise RuntimeError("downstream delivery failed")

    scheduler = object.__new__(scheduler_module.PipelineScheduler)
    scheduler.stages = [process_stage, SimpleNamespace(process=failing_respond)]

    with pytest.raises(RuntimeError, match="downstream delivery failed"):
        await scheduler._process_stages(event)

    assert handler_closed is True


@pytest.mark.asyncio
@pytest.mark.parametrize("failure_mode", ["pre_respond", "respond_mid_stream"])
async def test_internal_agent_sub_stage_cancels_turn_and_closes_stream_on_downstream_failure(
    event, monkeypatch, failure_mode
):
    """Cancel active runtime turn and close chains when downstream aborts streaming."""
    import inspect
    from types import SimpleNamespace

    from astrbot.core.message.message_event_result import MessageChain
    from astrbot.core.pipeline.process_stage.method.agent_sub_stages import (
        internal as internal_module,
    )
    from astrbot.core.pipeline.respond.stage import RespondStage

    stream_closed = False
    cancel_calls = 0

    class _FakeTurn:
        def __init__(self) -> None:
            self.done = False

        def request_stop(self) -> None:
            return None

        async def cancel(self) -> None:
            nonlocal cancel_calls
            cancel_calls += 1
            self.done = True

        async def result(self):
            raise AssertionError("turn.result() should not be awaited after abort")

    turn = _FakeTurn()
    created_streams = []

    async def fake_present_turn(*_args, **_kwargs):
        nonlocal stream_closed
        try:
            yield MessageChain().message("chunk-1")
            yield MessageChain().message("chunk-2")
        finally:
            stream_closed = True

    def present_turn_wrapper(*args, **kwargs):
        gen = fake_present_turn(*args, **kwargs)
        created_streams.append(gen)
        return gen

    session = SimpleNamespace(
        runtime_name="astrbot",
        run_turn=AsyncMock(return_value=turn),
    )
    runtime = SimpleNamespace(
        active_turn=lambda _umo: None,
        open_session=AsyncMock(return_value=session),
    )

    stage = internal_module.InternalAgentSubStage()
    stage.ctx = SimpleNamespace(
        astrbot_config={
            "agent": {"runtime": "astrbot", "config": {}},
            "provider_settings": {
                "streaming_response": True,
                "unsupported_streaming_strategy": "turn_off",
            },
        },
        agent_runtimes={"astrbot": runtime},
        plugin_manager=SimpleNamespace(context=MagicMock()),
    )
    stage.streaming_response = True
    stage.unsupported_streaming_strategy = "turn_off"
    stage.show_tool_use = False
    stage.show_tool_call_result = False
    stage.buffer_intermediate_messages = False
    stage.show_reasoning = False

    monkeypatch.setattr(
        internal_module,
        "prepare_agent_input",
        AsyncMock(return_value=SimpleNamespace(streaming=True)),
    )
    monkeypatch.setattr(internal_module, "present_turn", present_turn_wrapper)

    event.platform_meta.support_streaming_message = True

    class _InternalStageAdapter:
        async def process(self, ev):
            async with internal_module.aclosing(stage.process(ev, "")) as gen:
                async for _ in gen:
                    yield

    if failure_mode == "pre_respond":

        async def failing_pre_respond(_ev):
            raise RuntimeError("pre-respond stage failed")

        downstream = SimpleNamespace(process=failing_pre_respond)
        expected_error = "pre-respond stage failed"
    else:
        respond_stage = RespondStage()
        respond_stage.config = {}

        async def abort_mid_stream(generator, _realtime_segmenting):
            async for _ in generator:
                raise RuntimeError("stream delivery aborted")

        event.send_streaming = AsyncMock(side_effect=abort_mid_stream)
        downstream = respond_stage
        expected_error = "stream delivery aborted"

    scheduler = object.__new__(scheduler_module.PipelineScheduler)
    scheduler.stages = [_InternalStageAdapter(), downstream]

    with pytest.raises(RuntimeError, match=expected_error):
        await scheduler._process_stages(event)

    assert cancel_calls == 1
    assert turn.done is True
    assert len(created_streams) == 1
    assert inspect.getasyncgenstate(created_streams[0]) == inspect.AGEN_CLOSED
    if failure_mode == "respond_mid_stream":
        assert stream_closed is True
