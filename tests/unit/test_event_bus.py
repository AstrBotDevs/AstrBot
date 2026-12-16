"""Tests for EventBus."""

import asyncio
from contextlib import suppress
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock, patch

import pytest

from astrbot.core.event_bus import EventBus, EventQueue, EventQueuePutClosed
from astrbot.core.message.components import Plain
from astrbot.core.platform import platform as platform_module
from astrbot.core.platform.platform import Platform
from astrbot.core.pipeline.scheduler import PipelineScheduler
from astrbot.core.pipeline.waking_check.stage import WakingCheckStage
from astrbot.core.platform.astr_message_event import AstrMessageEvent
from astrbot.core.platform.astrbot_message import AstrBotMessage, MessageMember
from astrbot.core.platform.message_type import MessageType
from astrbot.core.platform.platform_metadata import PlatformMetadata
from astrbot.core.utils.active_event_registry import ActiveEventRegistry
from astrbot.core.utils.session_waiter import DefaultSessionFilter, SessionWaiter


@pytest.fixture
def event_queue():
    """Create an event queue."""
    return asyncio.Queue()


@pytest.fixture
def mock_pipeline_scheduler():
    """Create a mock pipeline scheduler."""
    scheduler = MagicMock()
    scheduler.execute = AsyncMock()
    scheduler.ctx.astrbot_config = {"platform_settings": {}}
    return scheduler


@pytest.fixture
def mock_config_manager():
    """Create a mock config manager."""
    config_mgr = MagicMock()
    config_mgr.get_conf_info = MagicMock(
        return_value={"id": "test-conf-id", "name": "Test Config"}
    )
    return config_mgr


@pytest.fixture
def event_bus(event_queue, mock_pipeline_scheduler, mock_config_manager):
    """Create an EventBus instance."""
    return EventBus(
        event_queue=event_queue,
        pipeline_scheduler_mapping={"test-conf-id": mock_pipeline_scheduler},
        astrbot_config_mgr=mock_config_manager,
    )


def _finite_event_queue(*events: object) -> AsyncMock:
    """Return a queue mock that yields events and stops dispatch()."""
    queue = AsyncMock(spec=asyncio.Queue)
    queue.get.side_effect = [*events, asyncio.CancelledError]
    return queue


async def _run_dispatch(event_bus: EventBus) -> None:
    """Run EventBus.dispatch() until queue exhaustion and await spawned tasks."""
    with pytest.raises(asyncio.CancelledError):
        await event_bus.dispatch()
    await asyncio.gather(*list(event_bus._pending_tasks))


class TestEventBusInit:
    """Tests for EventBus initialization."""

    def test_init(self, event_queue, mock_pipeline_scheduler, mock_config_manager):
        """Test EventBus initialization."""
        bus = EventBus(
            event_queue=event_queue,
            pipeline_scheduler_mapping={"test": mock_pipeline_scheduler},
            astrbot_config_mgr=mock_config_manager,
        )

        assert bus.event_queue == event_queue
        assert bus.pipeline_scheduler_mapping == {"test": mock_pipeline_scheduler}
        assert bus.astrbot_config_mgr == mock_config_manager


def _queue_event(platform_id: str = "test-platform", *, control: bool = False):
    event = MagicMock()
    extras = {}
    event.event_kind = "agent_wakeup" if control else "message"
    event.get_extra.side_effect = lambda key, default=None: extras.get(key, default)
    event.set_extra.side_effect = lambda key, value: extras.__setitem__(key, value)
    event.get_platform_id.return_value = platform_id
    event.unified_msg_origin = f"{platform_id}:friend:user"
    return event


def test_event_queue_bounds_normal_events_and_prioritizes_control():
    queue = EventQueue(maxsize=8)
    ordinary_events = [_queue_event() for _ in range(7)]
    for event in ordinary_events:
        queue.put_nowait(event)

    assert not queue.full()
    assert queue.ordinary_full()
    with pytest.raises(asyncio.QueueFull):
        queue.put_nowait(_queue_event())
    assert queue.rejected_count == 1

    control_event = _queue_event(control=True)
    queue.put_nowait(control_event)
    assert queue.qsize() == queue.maxsize
    assert queue.full()
    assert queue.enqueued_count == 8
    assert queue.get_nowait() is control_event
    assert [queue.get_nowait() for _ in ordinary_events] == ordinary_events


@pytest.mark.asyncio
async def test_session_waiter_input_uses_reserved_control_capacity():
    waiter = SessionWaiter(
        DefaultSessionFilter(), "test-platform:friend:user", record_history_chains=False
    )
    waiter.start_wait(lambda *_: asyncio.sleep(0))
    queue = EventQueue(maxsize=8)
    try:
        for index in range(7):
            ordinary = _queue_event()
            ordinary.unified_msg_origin = f"test-platform:friend:ordinary-{index}"
            queue.put_nowait(ordinary)
        matching_event = _queue_event()
        matching_event.unified_msg_origin = waiter.session_id

        queue.put_nowait(matching_event)

        assert queue.qsize() == 8
        assert queue.get_nowait() is matching_event
        assert matching_event.get_extra("_event_bus_control") is True
    finally:
        waiter.close()


@pytest.mark.asyncio
async def test_event_queue_async_producer_waits_while_control_uses_reserved_slot():
    queue = EventQueue(maxsize=8)
    for _ in range(7):
        queue.put_nowait(_queue_event())

    waiting_event = _queue_event()
    producer = asyncio.create_task(queue.put(waiting_event))
    await asyncio.sleep(0)
    assert not producer.done()

    control_event = _queue_event(control=True)
    await queue.put(control_event)
    assert queue.get_nowait() is control_event
    queue.get_nowait()  # free one ordinary slot
    await asyncio.wait_for(producer, timeout=1)
    assert queue.enqueued_count == 9
    assert waiting_event in [queue.get_nowait() for _ in range(queue.qsize())]


@pytest.mark.asyncio
async def test_event_bus_close_wakes_dispatch_and_blocked_putters(mock_config_manager):
    empty_bus = EventBus(EventQueue(maxsize=8), {}, mock_config_manager)
    dispatcher = asyncio.create_task(empty_bus.dispatch())
    await asyncio.sleep(0)
    await empty_bus.close()
    await asyncio.wait_for(dispatcher, timeout=1)
    assert not dispatcher.cancelled()

    queue = EventQueue(maxsize=8)
    queued_events = [_queue_event() for _ in range(7)]
    for event in queued_events:
        queue.put_nowait(event)
    producer = asyncio.create_task(queue.put(_queue_event()))
    await asyncio.sleep(0)
    assert not producer.done()

    bus = EventBus(queue, {}, mock_config_manager)
    await bus.close()
    result = await asyncio.gather(producer, return_exceptions=True)
    assert isinstance(result[0], EventQueuePutClosed)
    assert queue.empty()
    queued_events[0].trace.record.assert_called_once_with(
        "pipeline_end", status="cancelled"
    )


@pytest.mark.asyncio
async def test_control_pipeline_runs_while_ordinary_pipeline_is_busy(
    mock_config_manager,
):
    queue = EventQueue(maxsize=8)
    ordinary = _queue_event()
    queue.put_nowait(ordinary)
    scheduler = MagicMock()
    scheduler.ctx.astrbot_config = {"platform_settings": {}}
    ordinary_started = asyncio.Event()
    control_started = asyncio.Event()
    release = asyncio.Event()
    active = 0
    max_active = 0

    async def execute(event):
        nonlocal active, max_active
        active += 1
        max_active = max(max_active, active)
        try:
            if event.event_kind == "agent_wakeup":
                control_started.set()
            else:
                ordinary_started.set()
            await release.wait()
        finally:
            active -= 1

    scheduler.execute = AsyncMock(side_effect=execute)
    bus = EventBus(queue, {"test-conf-id": scheduler}, mock_config_manager, 2)
    dispatcher = asyncio.create_task(bus.dispatch())
    try:
        await asyncio.wait_for(ordinary_started.wait(), timeout=1)
        queue.put_nowait(_queue_event(control=True))
        await asyncio.wait_for(control_started.wait(), timeout=1)
        assert len(bus._pending_tasks) == 2
        assert max_active == 2
    finally:
        release.set()
        await bus.close()
        await asyncio.gather(dispatcher, return_exceptions=True)


def test_platform_commit_event_reports_queue_overload(monkeypatch):
    monkeypatch.setattr(platform_module, "logger", Mock())
    queue = EventQueue(maxsize=8)
    for _ in range(7):
        queue.put_nowait(_queue_event())
    rejected = _queue_event()

    accepted = Platform.commit_event(SimpleNamespace(_event_queue=queue), rejected)

    assert accepted is False
    rejected.trace.record.assert_called_once()
    assert rejected.trace.record.call_args.kwargs["status"] == "overloaded"
    platform_module.logger.warning.assert_called_once_with(
        "Rejected event from platform test-platform "
        "(test-platform:friend:user): AstrBot is busy; the event queue is full. "
        "Please try again."
    )
    assert queue.rejected_count == 1



@pytest.mark.asyncio
async def test_stop_platform_drains_only_owned_messages(event_bus, monkeypatch):
    """Drop queued messages and finish cancellation before database cleanup."""
    registry = ActiveEventRegistry()
    monkeypatch.setattr("astrbot.core.event_bus.active_event_registry", registry)
    owned, other = MagicMock(), MagicMock()
    owned.get_platform_id.return_value = "bot"
    owned.unified_msg_origin = "bot:GroupMessage:1"
    owned.get_extra.return_value = None
    other.get_platform_id.return_value = "bot-other"
    cleaned = asyncio.Event()
    started = asyncio.Event()

    async def run():
        try:
            started.set()
            await asyncio.Event().wait()
        finally:
            await asyncio.sleep(0)
            cleaned.set()

    foreground = asyncio.create_task(run())
    background = asyncio.create_task(asyncio.Event().wait())
    unrelated = asyncio.create_task(asyncio.Event().wait())
    registry.register_background_task(owned, background)
    event_bus._pending_tasks = {foreground: owned, unrelated: other}
    event_bus.event_queue.put_nowait(owned)
    event_bus.event_queue.put_nowait(other)
    try:
        await started.wait()
        await asyncio.wait_for(event_bus.stop_platform("bot"), timeout=5)
        assert foreground.cancelled() and background.cancelled()
        assert cleaned.is_set()
        assert not unrelated.done()
        assert event_bus.event_queue.get_nowait() is other
        assert event_bus.event_queue.empty()
        owned.trace.record.assert_called_once_with("pipeline_end", status="cancelled")
        assert event_bus.stopped_platforms == {"bot"}
    finally:
        for task in (foreground, background, unrelated):
            task.cancel()
        await asyncio.gather(foreground, background, unrelated, return_exceptions=True)


class TestEventBusDispatch:
    """Tests for EventBus dispatch method."""

    @pytest.mark.asyncio
    async def test_dispatch_processes_event(
        self, event_bus, mock_pipeline_scheduler, mock_config_manager
    ):
        """Test that dispatch processes an event from the queue."""
        # Create a mock event
        mock_event = MagicMock()
        mock_event.unified_msg_origin = "test-platform:group:123"
        mock_event.get_platform_id.return_value = "test-platform"
        mock_event.get_platform_name.return_value = "Test Platform"
        mock_event.get_sender_name.return_value = "TestUser"
        mock_event.get_sender_id.return_value = "user123"
        mock_event.get_message_outline.return_value = "Hello"

        event_bus.event_queue = _finite_event_queue(mock_event)
        await _run_dispatch(event_bus)

        # Verify scheduler was called
        mock_pipeline_scheduler.execute.assert_awaited_once_with(mock_event)
        mock_config_manager.get_conf_info.assert_called_once_with(
            "test-platform:group:123"
        )
        assert not event_bus._pending_tasks

    @pytest.mark.asyncio
    async def test_dispatch_caps_active_pipeline_tasks(self, mock_config_manager):
        scheduler = MagicMock()
        scheduler.ctx.astrbot_config = {"platform_settings": {}}
        active = 0
        max_active = 0
        started = 0
        two_started = asyncio.Event()
        release = asyncio.Event()

        async def execute(_event):
            nonlocal active, max_active, started
            active += 1
            max_active = max(max_active, active)
            started += 1
            if started == 2:
                two_started.set()
            try:
                await release.wait()
            finally:
                active -= 1

        scheduler.execute = AsyncMock(side_effect=execute)
        events = [_queue_event() for _ in range(3)]
        for index, event in enumerate(events):
            event.unified_msg_origin = f"test-platform:friend:{index}"
        queue = _finite_event_queue(*events)
        bus = EventBus(queue, {"test-conf-id": scheduler}, mock_config_manager, 2)
        dispatch_task = asyncio.create_task(bus.dispatch())
        try:
            await asyncio.wait_for(two_started.wait(), timeout=1)
            assert len(bus._pending_tasks) == 2
            assert queue.get.await_count == 2
            release.set()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(dispatch_task, timeout=1)
            await asyncio.gather(*list(bus._pending_tasks), return_exceptions=True)
            assert scheduler.execute.await_count == 3
            assert max_active == 2
        finally:
            release.set()
            if not dispatch_task.done():
                dispatch_task.cancel()
            await asyncio.gather(
                dispatch_task, *list(bus._pending_tasks), return_exceptions=True
            )


    @pytest.mark.asyncio
    async def test_dispatch_handles_missing_scheduler(
        self,
        event_bus,
        mock_config_manager,
        mock_pipeline_scheduler,
    ):
        """Test that dispatch handles missing scheduler gracefully."""
        # Configure to return a config ID that has no scheduler
        mock_config_manager.get_conf_info.return_value = {
            "id": "missing-scheduler",
            "name": "Missing Config",
        }

        mock_event = MagicMock()
        mock_event.unified_msg_origin = "test-platform:group:123"
        mock_event.get_platform_id.return_value = "test-platform"
        mock_event.get_platform_name.return_value = "Test Platform"
        mock_event.get_sender_name.return_value = None
        mock_event.get_sender_id.return_value = "user123"
        mock_event.get_message_outline.return_value = "Hello"

        event_bus.event_queue = _finite_event_queue(mock_event)

        with patch("astrbot.core.event_bus.logger") as mock_logger:
            await _run_dispatch(event_bus)

            mock_logger.error.assert_called_once()
            assert "missing-scheduler" in mock_logger.error.call_args[0][0]

        mock_pipeline_scheduler.execute.assert_not_called()
        assert not event_bus._pending_tasks

    @pytest.mark.asyncio
    async def test_dispatch_multiple_events(
        self, event_bus, mock_pipeline_scheduler, mock_config_manager
    ):
        """Test that dispatch processes multiple events."""
        events = []
        for i in range(3):
            mock_event = MagicMock()
            mock_event.unified_msg_origin = f"test-platform:group:{i}"
            mock_event.get_platform_id.return_value = "test-platform"
            mock_event.get_platform_name.return_value = "Test Platform"
            mock_event.get_sender_name.return_value = f"User{i}"
            mock_event.get_sender_id.return_value = f"user{i}"
            mock_event.get_message_outline.return_value = f"Message {i}"
            events.append(mock_event)

        event_bus.event_queue = _finite_event_queue(*events)
        await _run_dispatch(event_bus)

        assert mock_pipeline_scheduler.execute.await_count == 3
        assert [
            call.args[0] for call in mock_pipeline_scheduler.execute.await_args_list
        ] == events
        assert not event_bus._pending_tasks

    @pytest.mark.asyncio
    async def test_dispatch_falls_back_to_conf_id_when_name_missing(
        self,
        event_bus,
        mock_config_manager,
        mock_pipeline_scheduler,
    ):
        """Test that missing conf name does not block dispatch."""
        mock_config_manager.get_conf_info.return_value = {
            "id": "test-conf-id",
        }

        mock_event = MagicMock()
        mock_event.unified_msg_origin = "test-platform:group:123"
        mock_event.get_platform_id.return_value = "test-platform"
        mock_event.get_platform_name.return_value = "Test Platform"
        mock_event.get_sender_name.return_value = "TestUser"
        mock_event.get_sender_id.return_value = "user123"
        mock_event.get_message_outline.return_value = "Hello"

        event_bus.event_queue = _finite_event_queue(mock_event)

        with patch.object(event_bus, "_print_event") as mock_print_event:
            await _run_dispatch(event_bus)

        mock_print_event.assert_called_once_with(mock_event, "test-conf-id")
        mock_event.trace.record.assert_called_once_with(
            "config_routed", config_name="test-conf-id"
        )
        mock_pipeline_scheduler.execute.assert_awaited_once_with(mock_event)
        assert not event_bus._pending_tasks


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("platform", "message_type", "enabled", "group_id", "expected_sid"),
    [
        ("aiocqhttp", MessageType.GROUP_MESSAGE, True, "group", "alice_group"),
        ("slack", MessageType.GROUP_MESSAGE, True, "group", "alice_group"),
        ("dingtalk", MessageType.GROUP_MESSAGE, True, "group", "alice"),
        ("qq_official", MessageType.GROUP_MESSAGE, True, "group", "alice_group"),
        (
            "qq_official_webhook",
            MessageType.GROUP_MESSAGE,
            True,
            "group",
            "alice_group",
        ),
        ("lark", MessageType.GROUP_MESSAGE, True, "group", "alice%group"),
        ("misskey", MessageType.GROUP_MESSAGE, True, "group", "group_alice"),
        ("matrix", MessageType.GROUP_MESSAGE, True, "group", "alice_group"),
        ("matrix", MessageType.GROUP_MESSAGE, True, "", "alice_group"),
        ("telegram", MessageType.GROUP_MESSAGE, True, "group", "group"),
        ("aiocqhttp", MessageType.FRIEND_MESSAGE, True, "", "group"),
        ("aiocqhttp", MessageType.GROUP_MESSAGE, False, "group", "group"),
        ("aiocqhttp", MessageType.GROUP_MESSAGE, None, "group", "group"),
    ],
)
@pytest.mark.parametrize("completion", ["success", "error", "cancel"])
async def test_session_isolation_precedes_registration(
    mock_config_manager,
    monkeypatch,
    platform,
    message_type,
    enabled,
    group_id,
    expected_sid,
    completion,
):
    """Use one final UMO for waking, active stop lookup, and pipeline cleanup.

    Args:
        mock_config_manager: Configuration router for the original UMO.
        monkeypatch: Fixture used to isolate registries and plugin handlers.
        platform: Platform type whose existing session format must be preserved.
        message_type: Group or private message type.
        enabled: Selected profile's isolation setting, or None when absent.
        group_id: Group ID, including the Matrix fallback case.
        expected_sid: Session ID expected before pipeline registration.
        completion: Whether the pipeline completes, raises, or is cancelled.
    """
    config = {
        "platform_settings": {} if enabled is None else {"unique_session": enabled},
        "admins_id": [],
        "wake_prefix": ["/"],
        "plugin_set": ["*"],
    }
    ctx = SimpleNamespace(
        astrbot_config=config,
        astrbot_config_id="test-conf-id",
        plugin_manager=SimpleNamespace(
            context=SimpleNamespace(
                get_config=lambda **_: config,
                astrbot_config_mgr=SimpleNamespace(_create_message_config=lambda _: (config, frozenset())),
            )
        ),
        db_helper=None,
    )
    scheduler = PipelineScheduler(ctx)
    waking = WakingCheckStage()
    await waking.initialize(ctx)
    waking._umo_auto_name_recorder = MagicMock()
    monkeypatch.setattr(
        "astrbot.core.pipeline.waking_check.stage.star_handlers_registry.get_handlers_by_event_type",
        lambda *_args, **_kwargs: [],
    )
    registry = ActiveEventRegistry()
    monkeypatch.setattr(
        "astrbot.core.platform.astr_message_event.active_event_registry", registry
    )
    started = asyncio.Event()
    release = asyncio.Event()

    async def hold_event(event):
        """Keep the real pipeline active while testing stop lookup.

        Args:
            event: Event that has passed the real waking stage.
        """
        started.set()
        await release.wait()
        if completion == "error":
            raise RuntimeError("pipeline failure")

    scheduler.stages = [waking, SimpleNamespace(process=hold_event)]
    message = AstrBotMessage()
    message.type = message_type
    message.group_id = group_id
    message.self_id = "bot"
    message.sender = MessageMember(user_id="alice")
    message.message = [Plain("/hello")]
    message.raw_message = SimpleNamespace(message_type="text")
    event = AstrMessageEvent(
        "/hello", message, PlatformMetadata(platform, "test", "platform"), "group"
    )
    event.set_extra("_session_isolated", True)
    original_umo = event.unified_msg_origin

    def select_config(umo):
        """Route using the original session before it can be isolated.

        Args:
            umo: Origin presented to the configuration router.

        Returns:
            The selected configuration profile metadata.
        """
        assert umo == event.unified_msg_origin
        return {"id": "test-conf-id"}

    mock_config_manager.get_conf_info.side_effect = select_config
    bus = EventBus(
        _finite_event_queue(event), {"test-conf-id": scheduler}, mock_config_manager
    )
    with pytest.raises(asyncio.CancelledError):
        await bus.dispatch()
    started_waiter = None
    try:
        assert len(bus._pending_tasks) == 1
        pipeline_task = next(iter(bus._pending_tasks))
        started_waiter = asyncio.create_task(started.wait())
        await asyncio.wait(
            {pipeline_task, started_waiter},
            return_when=asyncio.FIRST_COMPLETED,
        )
        if not started.is_set():
            if pipeline_task.done() and not pipeline_task.cancelled():
                exc = pipeline_task.exception()
                if exc is not None:
                    raise exc
            pytest.fail("pipeline exited before reaching hold_event")
        assert event.session_id == expected_sid
        assert event.get_extra("_session_isolated") is (expected_sid != "group")
        assert registry.request_agent_stop_all(event.unified_msg_origin) == 1
        assert event.get_extra("agent_stop_requested") is True
        if expected_sid != "group":
            assert registry.request_agent_stop_all(original_umo) == 0
        if completion == "cancel":
            pipeline_task.cancel()
        release.set()
        result = await asyncio.gather(pipeline_task, return_exceptions=True)
        if completion == "error":
            assert isinstance(result[0], RuntimeError)
        elif completion == "cancel":
            assert isinstance(result[0], asyncio.CancelledError)
        else:
            assert result == [None]
        assert registry._events == {}
        assert bus._pending_tasks == {}
    finally:
        if started_waiter is not None:
            started_waiter.cancel()
            with suppress(asyncio.CancelledError):
                await started_waiter
        release.set()
        await asyncio.gather(*list(bus._pending_tasks), return_exceptions=True)


class TestPrintEvent:
    """Tests for _print_event method."""

    def test_print_event_with_sender_name(self, event_bus):
        """Test printing event with sender name."""
        mock_event = MagicMock()
        mock_event.get_platform_id.return_value = "test-platform"
        mock_event.get_platform_name.return_value = "Test Platform"
        mock_event.get_sender_name.return_value = "TestUser"
        mock_event.get_sender_id.return_value = "user123"
        mock_event.get_message_outline.return_value = "Hello"

        with patch("astrbot.core.event_bus.logger") as mock_logger:
            event_bus._print_event(mock_event, "TestConfig")

        mock_logger.info.assert_called_once()
        call_args = mock_logger.info.call_args[0][0]
        assert "TestConfig" in call_args
        assert "TestUser" in call_args
        assert "user123" in call_args
        assert "Hello" in call_args

    def test_print_event_without_sender_name(self, event_bus):
        """Test printing event without sender name."""
        mock_event = MagicMock()
        mock_event.get_platform_id.return_value = "test-platform"
        mock_event.get_platform_name.return_value = "Test Platform"
        mock_event.get_sender_name.return_value = None
        mock_event.get_sender_id.return_value = "user123"
        mock_event.get_message_outline.return_value = "Hello"

        with patch("astrbot.core.event_bus.logger") as mock_logger:
            event_bus._print_event(mock_event, "TestConfig")

        mock_logger.info.assert_called_once()
        call_args = mock_logger.info.call_args[0][0]
        assert "TestConfig" in call_args
        assert "user123" in call_args
        assert "Hello" in call_args
        # Should not have sender name separator
        assert "/" not in call_args


class TestEventSubscription:
    """Tests for event subscription functionality."""

    @pytest.mark.asyncio
    async def test_subscriber_registration(self, event_queue, mock_config_manager):
        """Test registering a subscriber (scheduler) to the event bus."""
        # Create multiple schedulers as subscribers
        scheduler1 = MagicMock()
        scheduler1.execute = AsyncMock()
        scheduler2 = MagicMock()
        scheduler2.execute = AsyncMock()

        # Create EventBus with multiple subscribers
        pipeline_mapping = {
            "conf-id-1": scheduler1,
            "conf-id-2": scheduler2,
        }
        event_bus = EventBus(
            event_queue=event_queue,
            pipeline_scheduler_mapping=pipeline_mapping,
            astrbot_config_mgr=mock_config_manager,
        )

        # Verify both subscribers are registered
        assert "conf-id-1" in event_bus.pipeline_scheduler_mapping
        assert "conf-id-2" in event_bus.pipeline_scheduler_mapping
        assert event_bus.pipeline_scheduler_mapping["conf-id-1"] == scheduler1
        assert event_bus.pipeline_scheduler_mapping["conf-id-2"] == scheduler2

    @pytest.mark.asyncio
    async def test_multiple_subscribers_receive_events(self, mock_config_manager):
        """Test that events are dispatched to the correct subscriber based on config."""
        mock_config_manager.get_conf_info.return_value = {
            "id": "conf-id-1",
            "name": "Test Config",
        }

        scheduler1 = MagicMock()
        scheduler1.execute = AsyncMock()
        scheduler1.ctx.astrbot_config = {"platform_settings": {}}

        scheduler2 = MagicMock()
        scheduler2.execute = AsyncMock()
        scheduler2.ctx.astrbot_config = {"platform_settings": {}}

        pipeline_mapping = {
            "conf-id-1": scheduler1,
            "conf-id-2": scheduler2,
        }

        mock_event = MagicMock()
        mock_event.unified_msg_origin = "platform:group:123"
        mock_event.get_platform_id.return_value = "platform"
        mock_event.get_platform_name.return_value = "Platform"
        mock_event.get_sender_name.return_value = "User"
        mock_event.get_sender_id.return_value = "user1"
        mock_event.get_message_outline.return_value = "Test"

        event_bus = EventBus(
            event_queue=_finite_event_queue(mock_event),
            pipeline_scheduler_mapping=pipeline_mapping,
            astrbot_config_mgr=mock_config_manager,
        )
        await _run_dispatch(event_bus)

        # Only scheduler1 should have been called (based on mock_config_manager default)
        scheduler1.execute.assert_awaited_once_with(mock_event)
        scheduler2.execute.assert_not_called()
        assert not event_bus._pending_tasks

    @pytest.mark.asyncio
    async def test_unsubscribe_by_removing_scheduler(
        self, event_queue, mock_config_manager
    ):
        """Test that removing a scheduler effectively unsubscribes it."""
        scheduler = MagicMock()
        scheduler.execute = AsyncMock()

        pipeline_mapping = {"conf-id": scheduler}
        event_bus = EventBus(
            event_queue=event_queue,
            pipeline_scheduler_mapping=pipeline_mapping,
            astrbot_config_mgr=mock_config_manager,
        )

        # Verify scheduler is registered
        assert "conf-id" in event_bus.pipeline_scheduler_mapping

        # Remove the scheduler (unsubscribe)
        del event_bus.pipeline_scheduler_mapping["conf-id"]

        # Verify scheduler is no longer registered
        assert "conf-id" not in event_bus.pipeline_scheduler_mapping

    @pytest.mark.asyncio
    async def test_subscriber_exception_handling(self, mock_config_manager):
        """Test that exceptions in subscriber execution don't crash the event bus."""
        routes = {
            "platform:group:1": {"id": "conf-id-1", "name": "Test Config 1"},
            "platform:group:2": {"id": "conf-id-2", "name": "Test Config 2"},
        }
        mock_config_manager.get_conf_info.side_effect = routes.__getitem__

        error = RuntimeError("Subscriber error")
        scheduler1 = MagicMock()
        scheduler1.execute = AsyncMock(side_effect=error)
        scheduler1.ctx.astrbot_config = {"platform_settings": {}}

        scheduler2 = MagicMock()
        scheduler2.execute = AsyncMock()
        scheduler2.ctx.astrbot_config = {"platform_settings": {}}

        pipeline_mapping = {
            "conf-id-1": scheduler1,
            "conf-id-2": scheduler2,
        }
        event_queue = AsyncMock(spec=asyncio.Queue)
        event_bus = EventBus(
            event_queue=event_queue,
            pipeline_scheduler_mapping=pipeline_mapping,
            astrbot_config_mgr=mock_config_manager,
        )

        # First event will cause exception
        mock_event1 = MagicMock()
        mock_event1.unified_msg_origin = "platform:group:1"
        mock_event1.get_platform_id.return_value = "platform"
        mock_event1.get_platform_name.return_value = "Platform"
        mock_event1.get_sender_name.return_value = "User1"
        mock_event1.get_sender_id.return_value = "user1"
        mock_event1.get_message_outline.return_value = "Test 1"

        # Second event verifies dispatch keeps serving subsequent events
        mock_event2 = MagicMock()
        mock_event2.unified_msg_origin = "platform:group:2"
        mock_event2.get_platform_id.return_value = "platform"
        mock_event2.get_platform_name.return_value = "Platform"
        mock_event2.get_sender_name.return_value = "User2"
        mock_event2.get_sender_id.return_value = "user2"
        mock_event2.get_message_outline.return_value = "Test 2"

        step = 0

        async def next_event():
            nonlocal step
            step += 1
            if step == 1:
                return mock_event1
            if step == 2:
                # Let the failing subscriber finish and trigger _on_task_done
                # before feeding the next event.
                results = await asyncio.gather(
                    *list(event_bus._pending_tasks), return_exceptions=True
                )
                assert results == [error]
                return mock_event2
            raise asyncio.CancelledError

        event_queue.get.side_effect = next_event

        with patch("astrbot.core.event_bus.logger") as mock_logger:
            await _run_dispatch(event_bus)

            mock_logger.error.assert_called_once_with(
                "Pipeline task failed.", exc_info=error
            )

        # Both events were dispatched and pending tasks were cleaned up
        scheduler1.execute.assert_awaited_once_with(mock_event1)
        scheduler2.execute.assert_awaited_once_with(mock_event2)
        assert not event_bus._pending_tasks


class TestEventFiltering:
    """Tests for event filtering functionality."""

    @pytest.mark.asyncio
    async def test_filter_by_event_origin(self):
        """Test filtering events by their unified_msg_origin."""
        scheduler1 = MagicMock()
        scheduler1.execute = AsyncMock()
        scheduler1.ctx.astrbot_config = {"platform_settings": {}}
        scheduler2 = MagicMock()
        scheduler2.execute = AsyncMock()
        scheduler2.ctx.astrbot_config = {"platform_settings": {}}

        config_mgr = MagicMock()

        # Route different origins to different schedulers
        def get_conf_info(origin):
            if origin.startswith("telegram"):
                return {"id": "telegram-conf", "name": "Telegram Config"}
            elif origin.startswith("discord"):
                return {"id": "discord-conf", "name": "Discord Config"}
            return {"id": "default-conf", "name": "Default Config"}

        config_mgr.get_conf_info = MagicMock(side_effect=get_conf_info)

        pipeline_mapping = {
            "telegram-conf": scheduler1,
            "discord-conf": scheduler2,
        }

        # Create Telegram event
        mock_event = MagicMock()
        mock_event.unified_msg_origin = "telegram:private:123"
        mock_event.get_platform_id.return_value = "telegram"
        mock_event.get_platform_name.return_value = "Telegram"
        mock_event.get_sender_name.return_value = "TGUser"
        mock_event.get_sender_id.return_value = "tg123"
        mock_event.get_message_outline.return_value = "TG Message"

        event_bus = EventBus(
            event_queue=_finite_event_queue(mock_event),
            pipeline_scheduler_mapping=pipeline_mapping,
            astrbot_config_mgr=config_mgr,
        )
        await _run_dispatch(event_bus)

        scheduler1.execute.assert_awaited_once_with(mock_event)
        scheduler2.execute.assert_not_called()
        assert not event_bus._pending_tasks

    @pytest.mark.asyncio
    async def test_filter_by_message_content_type(self, mock_config_manager):
        """Test filtering based on message content (e.g., group vs private)."""
        scheduler = MagicMock()
        scheduler.execute = AsyncMock()
        scheduler.ctx.astrbot_config = {"platform_settings": {}}

        pipeline_mapping = {"test-conf-id": scheduler}

        # Create event with group message origin
        mock_event = MagicMock()
        mock_event.unified_msg_origin = "platform:group:456"
        mock_event.get_platform_id.return_value = "platform"
        mock_event.get_platform_name.return_value = "Platform"
        mock_event.get_sender_name.return_value = "GroupUser"
        mock_event.get_sender_id.return_value = "user456"
        mock_event.get_message_outline.return_value = "Group message"

        event_bus = EventBus(
            event_queue=_finite_event_queue(mock_event),
            pipeline_scheduler_mapping=pipeline_mapping,
            astrbot_config_mgr=mock_config_manager,
        )
        await _run_dispatch(event_bus)

        # Verify config was queried with correct origin
        mock_config_manager.get_conf_info.assert_called_once_with("platform:group:456")
        scheduler.execute.assert_awaited_once_with(mock_event)
        assert not event_bus._pending_tasks

    @pytest.mark.asyncio
    async def test_combined_filter_conditions(self):
        """Test filtering with combined conditions (platform + message type)."""
        scheduler_telegram_group = MagicMock()
        scheduler_telegram_group.execute = AsyncMock()
        scheduler_telegram_group.ctx.astrbot_config = {"platform_settings": {}}
        scheduler_telegram_private = MagicMock()
        scheduler_telegram_private.execute = AsyncMock()
        scheduler_telegram_private.ctx.astrbot_config = {"platform_settings": {}}
        scheduler_discord = MagicMock()
        scheduler_discord.execute = AsyncMock()
        scheduler_discord.ctx.astrbot_config = {"platform_settings": {}}

        config_mgr = MagicMock()

        def get_conf_info(origin):
            # Combined filtering based on platform and message type
            if origin.startswith("telegram:group"):
                return {"id": "tg-group-conf", "name": "Telegram Group"}
            elif origin.startswith("telegram:private"):
                return {"id": "tg-private-conf", "name": "Telegram Private"}
            elif origin.startswith("discord"):
                return {"id": "discord-conf", "name": "Discord"}
            return {"id": "unknown", "name": "Unknown"}

        config_mgr.get_conf_info = MagicMock(side_effect=get_conf_info)

        pipeline_mapping = {
            "tg-group-conf": scheduler_telegram_group,
            "tg-private-conf": scheduler_telegram_private,
            "discord-conf": scheduler_discord,
        }

        # Create Telegram group event
        mock_event = MagicMock()
        mock_event.unified_msg_origin = "telegram:group:789"
        mock_event.get_platform_id.return_value = "telegram"
        mock_event.get_platform_name.return_value = "Telegram"
        mock_event.get_sender_name.return_value = "GroupUser"
        mock_event.get_sender_id.return_value = "user789"
        mock_event.get_message_outline.return_value = "Group msg"

        event_bus = EventBus(
            event_queue=_finite_event_queue(mock_event),
            pipeline_scheduler_mapping=pipeline_mapping,
            astrbot_config_mgr=config_mgr,
        )
        await _run_dispatch(event_bus)

        # Only telegram group scheduler should be called
        scheduler_telegram_group.execute.assert_awaited_once_with(mock_event)
        scheduler_telegram_private.execute.assert_not_called()
        scheduler_discord.execute.assert_not_called()
        assert not event_bus._pending_tasks

    @pytest.mark.asyncio
    async def test_no_matching_filter_ignores_event(self):
        """Test that events with no matching filter are ignored."""
        scheduler = MagicMock()
        scheduler.execute = AsyncMock()

        config_mgr = MagicMock()
        # Return a config ID that doesn't exist in pipeline_mapping
        config_mgr.get_conf_info.return_value = {
            "id": "nonexistent-conf",
            "name": "Nonexistent",
        }

        pipeline_mapping = {"existing-conf": scheduler}

        mock_event = MagicMock()
        mock_event.unified_msg_origin = "unknown:platform:123"
        mock_event.get_platform_id.return_value = "unknown"
        mock_event.get_platform_name.return_value = "Unknown"
        mock_event.get_sender_name.return_value = "User"
        mock_event.get_sender_id.return_value = "user123"
        mock_event.get_message_outline.return_value = "Test"

        event_bus = EventBus(
            event_queue=_finite_event_queue(mock_event),
            pipeline_scheduler_mapping=pipeline_mapping,
            astrbot_config_mgr=config_mgr,
        )

        with patch("astrbot.core.event_bus.logger") as mock_logger:
            await _run_dispatch(event_bus)

            # Verify error was logged
            mock_logger.error.assert_called_once()
            assert "nonexistent-conf" in mock_logger.error.call_args[0][0]

        # Scheduler should not have been called
        scheduler.execute.assert_not_called()
        assert not event_bus._pending_tasks

    @pytest.mark.asyncio
    async def test_empty_pipeline_mapping_filters_all(self):
        """Test that empty pipeline mapping filters out all events."""
        config_mgr = MagicMock()
        config_mgr.get_conf_info.return_value = {
            "id": "some-conf",
            "name": "Some Config",
        }

        pipeline_mapping = {}  # Empty mapping

        mock_event = MagicMock()
        mock_event.unified_msg_origin = "platform:group:123"
        mock_event.get_platform_id.return_value = "platform"
        mock_event.get_platform_name.return_value = "Platform"
        mock_event.get_sender_name.return_value = "User"
        mock_event.get_sender_id.return_value = "user123"
        mock_event.get_message_outline.return_value = "Test"

        event_bus = EventBus(
            event_queue=_finite_event_queue(mock_event),
            pipeline_scheduler_mapping=pipeline_mapping,
            astrbot_config_mgr=config_mgr,
        )

        with patch("astrbot.core.event_bus.logger") as mock_logger:
            await _run_dispatch(event_bus)

            # Verify error was logged for missing scheduler
            mock_logger.error.assert_called_once()
            assert "some-conf" in mock_logger.error.call_args[0][0]

        assert not event_bus._pending_tasks
