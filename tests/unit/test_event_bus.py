"""Tests for EventBus."""

import asyncio
from contextlib import suppress
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from astrbot.core.event_bus import EventBus
from astrbot.core.message.components import Plain
from astrbot.core.pipeline.scheduler import PipelineScheduler
from astrbot.core.pipeline.waking_check.stage import WakingCheckStage
from astrbot.core.platform.astr_message_event import AstrMessageEvent
from astrbot.core.platform.astrbot_message import AstrBotMessage, MessageMember
from astrbot.core.platform.message_type import MessageType
from astrbot.core.platform.platform_metadata import PlatformMetadata
from astrbot.core.utils.active_event_registry import ActiveEventRegistry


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
    await asyncio.wait_for(started.wait(), 1)
    try:
        await asyncio.wait_for(event_bus.stop_platform("bot"), 1)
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
        self, event_bus, event_queue, mock_pipeline_scheduler, mock_config_manager
    ):
        """Test that dispatch processes an event from the queue."""
        processed = asyncio.Event()

        async def execute_and_signal(event):  # noqa: ARG001
            processed.set()

        mock_pipeline_scheduler.execute.side_effect = execute_and_signal

        # Create a mock event
        mock_event = MagicMock()
        mock_event.unified_msg_origin = "test-platform:group:123"
        mock_event.get_platform_id.return_value = "test-platform"
        mock_event.get_platform_name.return_value = "Test Platform"
        mock_event.get_sender_name.return_value = "TestUser"
        mock_event.get_sender_id.return_value = "user123"
        mock_event.get_message_outline.return_value = "Hello"

        # Put event in queue
        await event_queue.put(mock_event)

        # Start dispatch in background and cancel after processing
        task = asyncio.create_task(event_bus.dispatch())
        try:
            await asyncio.wait_for(processed.wait(), timeout=1.0)
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task

        # Verify scheduler was called
        mock_pipeline_scheduler.execute.assert_called_once_with(mock_event)
        mock_config_manager.get_conf_info.assert_called_once_with(
            "test-platform:group:123"
        )

    @pytest.mark.asyncio
    async def test_dispatch_handles_missing_scheduler(
        self,
        event_bus,
        event_queue,
        mock_config_manager,
        mock_pipeline_scheduler,
    ):
        """Test that dispatch handles missing scheduler gracefully."""
        logged = asyncio.Event()

        def error_and_signal(*args, **kwargs):  # noqa: ARG001
            logged.set()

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

        await event_queue.put(mock_event)

        with patch("astrbot.core.event_bus.logger") as mock_logger:
            mock_logger.error.side_effect = error_and_signal
            task = asyncio.create_task(event_bus.dispatch())
            try:
                await asyncio.wait_for(logged.wait(), timeout=1.0)
            finally:
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task

            mock_logger.error.assert_called_once()
            assert "missing-scheduler" in mock_logger.error.call_args[0][0]

        mock_pipeline_scheduler.execute.assert_not_called()

    @pytest.mark.asyncio
    async def test_dispatch_multiple_events(
        self, event_bus, event_queue, mock_pipeline_scheduler, mock_config_manager
    ):
        """Test that dispatch processes multiple events."""
        processed_all = asyncio.Event()
        processed_count = 0

        async def execute_and_count(event):  # noqa: ARG001
            nonlocal processed_count
            processed_count += 1
            if processed_count == 3:
                processed_all.set()

        mock_pipeline_scheduler.execute.side_effect = execute_and_count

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
            await event_queue.put(mock_event)

        task = asyncio.create_task(event_bus.dispatch())
        try:
            await asyncio.wait_for(processed_all.wait(), timeout=1.0)
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task

        assert mock_pipeline_scheduler.execute.call_count == 3

    @pytest.mark.asyncio
    async def test_dispatch_falls_back_to_conf_id_when_name_missing(
        self,
        event_bus,
        event_queue,
        mock_config_manager,
        mock_pipeline_scheduler,
    ):
        """Test that missing conf name does not block dispatch."""
        processed = asyncio.Event()
        mock_config_manager.get_conf_info.return_value = {
            "id": "test-conf-id",
        }

        async def execute_and_signal(event):  # noqa: ARG001
            processed.set()

        mock_pipeline_scheduler.execute.side_effect = execute_and_signal

        mock_event = MagicMock()
        mock_event.unified_msg_origin = "test-platform:group:123"
        mock_event.get_platform_id.return_value = "test-platform"
        mock_event.get_platform_name.return_value = "Test Platform"
        mock_event.get_sender_name.return_value = "TestUser"
        mock_event.get_sender_id.return_value = "user123"
        mock_event.get_message_outline.return_value = "Hello"

        await event_queue.put(mock_event)

        with patch.object(event_bus, "_print_event") as mock_print_event:
            task = asyncio.create_task(event_bus.dispatch())
            try:
                await asyncio.wait_for(processed.wait(), timeout=1.0)
            finally:
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task

        mock_print_event.assert_called_once_with(mock_event, "test-conf-id")
        mock_event.trace.record.assert_called_once_with(
            "config_routed", config_name="test-conf-id"
        )
        mock_pipeline_scheduler.execute.assert_called_once_with(mock_event)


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
    event_queue,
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
        event_queue: Queue used to deliver the event through the real event bus.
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
    bus = EventBus(event_queue, {"test-conf-id": scheduler}, mock_config_manager)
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
    await event_queue.put(event)
    dispatch = asyncio.create_task(bus.dispatch())
    try:
        await asyncio.wait_for(started.wait(), timeout=2)
        pipeline_task = next(iter(bus._pending_tasks))
        assert event.session_id == expected_sid
        assert event.get_extra("_session_isolated") is (expected_sid != "group")
        assert registry.request_agent_stop_all(event.unified_msg_origin) == 1
        assert event.get_extra("agent_stop_requested") is True
        if expected_sid != "group":
            assert registry.request_agent_stop_all(original_umo) == 0
        if completion == "cancel":
            pipeline_task.cancel()
        release.set()
        result = await asyncio.wait_for(
            asyncio.gather(pipeline_task, return_exceptions=True), timeout=2
        )
        if completion == "error":
            assert isinstance(result[0], RuntimeError)
        elif completion == "cancel":
            assert isinstance(result[0], asyncio.CancelledError)
        else:
            assert result == [None]
        assert registry._events == {}
    finally:
        release.set()
        dispatch.cancel()
        with suppress(asyncio.CancelledError):
            await dispatch
        await asyncio.gather(*bus._pending_tasks, return_exceptions=True)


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
    async def test_multiple_subscribers_receive_events(
        self, event_queue, mock_config_manager
    ):
        """Test that events are dispatched to the correct subscriber based on config."""
        processed = asyncio.Event()
        call_tracker = {"scheduler1": False, "scheduler2": False}
        mock_config_manager.get_conf_info.return_value = {
            "id": "conf-id-1",
            "name": "Test Config",
        }

        scheduler1 = MagicMock()
        scheduler1.execute = AsyncMock()

        async def execute_scheduler1(event):  # noqa: ARG001
            call_tracker["scheduler1"] = True
            processed.set()

        scheduler1.execute.side_effect = execute_scheduler1

        scheduler2 = MagicMock()
        scheduler2.execute = AsyncMock()

        async def execute_scheduler2(event):  # noqa: ARG001
            call_tracker["scheduler2"] = True

        scheduler2.execute.side_effect = execute_scheduler2

        pipeline_mapping = {
            "conf-id-1": scheduler1,
            "conf-id-2": scheduler2,
        }
        event_bus = EventBus(
            event_queue=event_queue,
            pipeline_scheduler_mapping=pipeline_mapping,
            astrbot_config_mgr=mock_config_manager,
        )

        mock_event = MagicMock()
        mock_event.unified_msg_origin = "platform:group:123"
        mock_event.get_platform_id.return_value = "platform"
        mock_event.get_platform_name.return_value = "Platform"
        mock_event.get_sender_name.return_value = "User"
        mock_event.get_sender_id.return_value = "user1"
        mock_event.get_message_outline.return_value = "Test"

        await event_queue.put(mock_event)

        task = asyncio.create_task(event_bus.dispatch())
        try:
            await asyncio.wait_for(processed.wait(), timeout=1.0)
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task

        # Only scheduler1 should have been called (based on mock_config_manager default)
        assert call_tracker["scheduler1"] is True
        assert call_tracker["scheduler2"] is False
