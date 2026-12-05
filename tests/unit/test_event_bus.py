"""Tests for EventBus."""

import asyncio
from contextlib import suppress
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from astrbot.core.event_bus import EventBus
from astrbot.core.event_queue import EventQueue, EventQueueUnavailable
from astrbot.core.message.components import Plain
from astrbot.core.pipeline.scheduler import PipelineScheduler
from astrbot.core.pipeline.waking_check.stage import WakingCheckStage
from astrbot.core.platform.astr_message_event import AstrMessageEvent
from astrbot.core.platform.astrbot_message import AstrBotMessage, MessageMember
from astrbot.core.platform.message_type import MessageType
from astrbot.core.platform.platform import Platform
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
        owned.discard_before_pipeline.assert_called_once_with(
            "platform_stopped", status="cancelled"
        )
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
        mock_event.trace.record.assert_any_call(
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
                astrbot_config_mgr=SimpleNamespace(
                    _create_message_config=lambda _: (config, frozenset())
                ),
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
    async def test_subscriber_exception_handling(
        self, event_queue, mock_config_manager
    ):
        """Test that exceptions in subscriber execution don't crash the event bus."""
        exception_raised = asyncio.Event()
        second_event_processed = asyncio.Event()
        mock_config_manager.get_conf_info.return_value = {
            "id": "conf-id-1",
            "name": "Test Config",
        }

        scheduler1 = MagicMock()
        scheduler1.execute = AsyncMock()

        async def execute_with_exception(event):  # noqa: ARG001
            exception_raised.set()
            raise RuntimeError("Subscriber error")

        scheduler1.execute.side_effect = execute_with_exception

        scheduler2 = MagicMock()
        scheduler2.execute = AsyncMock()

        async def execute_normal(event):  # noqa: ARG001
            second_event_processed.set()

        scheduler2.execute.side_effect = execute_normal

        pipeline_mapping = {
            "conf-id-1": scheduler1,
            "conf-id-2": scheduler2,
        }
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
        mock_event1.get_sender_name.return_value = "User"
        mock_event1.get_sender_id.return_value = "user1"
        mock_event1.get_message_outline.return_value = "Test"

        await event_queue.put(mock_event1)

        task = asyncio.create_task(event_bus.dispatch())
        try:
            await asyncio.wait_for(exception_raised.wait(), timeout=1.0)
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task

        # Verify the scheduler was called (exception occurred but didn't crash)
        scheduler1.execute.assert_called_once()


class TestEventFiltering:
    """Tests for event filtering functionality."""

    @pytest.mark.asyncio
    async def test_filter_by_event_origin(self):
        """Test filtering events by their unified_msg_origin."""
        scheduler1 = MagicMock()
        scheduler1.execute = AsyncMock()
        scheduler2 = MagicMock()
        scheduler2.execute = AsyncMock()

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
        event_queue = AsyncMock(spec=asyncio.Queue)
        event_bus = EventBus(
            event_queue=event_queue,
            pipeline_scheduler_mapping=pipeline_mapping,
            astrbot_config_mgr=config_mgr,
        )

        # Create Telegram event
        mock_event = MagicMock()
        mock_event.unified_msg_origin = "telegram:private:123"
        mock_event.get_platform_id.return_value = "telegram"
        mock_event.get_platform_name.return_value = "Telegram"
        mock_event.get_sender_name.return_value = "TGUser"
        mock_event.get_sender_id.return_value = "tg123"
        mock_event.get_message_outline.return_value = "TG Message"

        event_queue.get.side_effect = [mock_event, asyncio.CancelledError]
        with pytest.raises(asyncio.CancelledError):
            await event_bus.dispatch()
        await asyncio.gather(*event_bus._pending_tasks)

        scheduler1.execute.assert_awaited_once_with(mock_event)
        scheduler2.execute.assert_not_called()

    @pytest.mark.asyncio
    async def test_filter_by_message_content_type(
        self, event_queue, mock_config_manager
    ):
        """Test filtering based on message content (e.g., group vs private)."""
        processed = asyncio.Event()
        scheduler = MagicMock()
        scheduler.execute = AsyncMock()

        async def execute_and_signal(event):  # noqa: ARG001
            processed.set()

        scheduler.execute.side_effect = execute_and_signal

        pipeline_mapping = {"test-conf-id": scheduler}
        event_bus = EventBus(
            event_queue=event_queue,
            pipeline_scheduler_mapping=pipeline_mapping,
            astrbot_config_mgr=mock_config_manager,
        )

        # Create event with group message origin
        mock_event = MagicMock()
        mock_event.unified_msg_origin = "platform:group:456"
        mock_event.get_platform_id.return_value = "platform"
        mock_event.get_platform_name.return_value = "Platform"
        mock_event.get_sender_name.return_value = "GroupUser"
        mock_event.get_sender_id.return_value = "user456"
        mock_event.get_message_outline.return_value = "Group message"

        await event_queue.put(mock_event)

        task = asyncio.create_task(event_bus.dispatch())
        try:
            await asyncio.wait_for(processed.wait(), timeout=1.0)
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task

        # Verify config was queried with correct origin
        mock_config_manager.get_conf_info.assert_called_once_with("platform:group:456")
        scheduler.execute.assert_called_once()

    @pytest.mark.asyncio
    async def test_combined_filter_conditions(self, event_queue):
        """Test filtering with combined conditions (platform + message type)."""
        scheduler_telegram_group = MagicMock()
        scheduler_telegram_group.execute = AsyncMock()
        scheduler_telegram_private = MagicMock()
        scheduler_telegram_private.execute = AsyncMock()
        scheduler_discord = MagicMock()
        scheduler_discord.execute = AsyncMock()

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
        event_bus = EventBus(
            event_queue=event_queue,
            pipeline_scheduler_mapping=pipeline_mapping,
            astrbot_config_mgr=config_mgr,
        )

        processed = asyncio.Event()
        scheduler_telegram_group.execute.side_effect = lambda e: processed.set()  # noqa: ARG001

        # Create Telegram group event
        mock_event = MagicMock()
        mock_event.unified_msg_origin = "telegram:group:789"
        mock_event.get_platform_id.return_value = "telegram"
        mock_event.get_platform_name.return_value = "Telegram"
        mock_event.get_sender_name.return_value = "GroupUser"
        mock_event.get_sender_id.return_value = "user789"
        mock_event.get_message_outline.return_value = "Group msg"

        await event_queue.put(mock_event)

        task = asyncio.create_task(event_bus.dispatch())
        try:
            await asyncio.wait_for(processed.wait(), timeout=1.0)
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task

        # Only telegram group scheduler should be called
        scheduler_telegram_group.execute.assert_called_once()
        scheduler_telegram_private.execute.assert_not_called()
        scheduler_discord.execute.assert_not_called()

    @pytest.mark.asyncio
    async def test_no_matching_filter_ignores_event(self, event_queue):
        """Test that events with no matching filter are ignored."""
        error_logged = asyncio.Event()

        scheduler = MagicMock()
        scheduler.execute = AsyncMock()

        config_mgr = MagicMock()
        # Return a config ID that doesn't exist in pipeline_mapping
        config_mgr.get_conf_info.return_value = {
            "id": "nonexistent-conf",
            "name": "Nonexistent",
        }

        pipeline_mapping = {"existing-conf": scheduler}
        event_bus = EventBus(
            event_queue=event_queue,
            pipeline_scheduler_mapping=pipeline_mapping,
            astrbot_config_mgr=config_mgr,
        )

        mock_event = MagicMock()
        mock_event.unified_msg_origin = "unknown:platform:123"
        mock_event.get_platform_id.return_value = "unknown"
        mock_event.get_platform_name.return_value = "Unknown"
        mock_event.get_sender_name.return_value = "User"
        mock_event.get_sender_id.return_value = "user123"
        mock_event.get_message_outline.return_value = "Test"

        await event_queue.put(mock_event)

        with patch("astrbot.core.event_bus.logger") as mock_logger:
            mock_logger.error.side_effect = lambda *args, **kwargs: error_logged.set()  # noqa: ARG001
            task = asyncio.create_task(event_bus.dispatch())
            try:
                await asyncio.wait_for(error_logged.wait(), timeout=1.0)
            finally:
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task

            # Verify error was logged
            mock_logger.error.assert_called_once()
            assert "nonexistent-conf" in mock_logger.error.call_args[0][0]

        # Scheduler should not have been called
        scheduler.execute.assert_not_called()

    @pytest.mark.asyncio
    async def test_empty_pipeline_mapping_filters_all(self, event_queue):
        """Test that empty pipeline mapping filters out all events."""
        error_logged = asyncio.Event()

        config_mgr = MagicMock()
        config_mgr.get_conf_info.return_value = {
            "id": "some-conf",
            "name": "Some Config",
        }

        pipeline_mapping = {}  # Empty mapping
        event_bus = EventBus(
            event_queue=event_queue,
            pipeline_scheduler_mapping=pipeline_mapping,
            astrbot_config_mgr=config_mgr,
        )

        mock_event = MagicMock()
        mock_event.unified_msg_origin = "platform:group:123"
        mock_event.get_platform_id.return_value = "platform"
        mock_event.get_platform_name.return_value = "Platform"
        mock_event.get_sender_name.return_value = "User"
        mock_event.get_sender_id.return_value = "user123"
        mock_event.get_message_outline.return_value = "Test"

        await event_queue.put(mock_event)

        with patch("astrbot.core.event_bus.logger") as mock_logger:
            mock_logger.error.side_effect = lambda *args, **kwargs: error_logged.set()  # noqa: ARG001
            task = asyncio.create_task(event_bus.dispatch())
            try:
                await asyncio.wait_for(error_logged.wait(), timeout=1.0)
            finally:
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task

            # Verify error was logged for missing scheduler
            mock_logger.error.assert_called_once()


def _message_event(session_id, *, platform_id="bot", kind="message"):
    message = AstrBotMessage()
    message.type = MessageType.FRIEND_MESSAGE
    message.sender = MessageMember("sender", "Sender")
    message.message = [Plain(session_id)]
    event = AstrMessageEvent(
        session_id,
        message,
        PlatformMetadata(name="test", description="", id=platform_id),
        session_id,
    )
    event.event_kind = kind
    return event


class _TestPlatform(Platform):
    async def run(self):
        pass

    def meta(self):
        return PlatformMetadata("bot", "test", "")


@pytest.mark.asyncio
async def test_pipeline_capacity_leaves_backlog_bounded_and_cancel_releases_slot(
    mock_pipeline_scheduler, mock_config_manager, tmp_path, caplog
):
    queue = EventQueue(1)
    platform = _TestPlatform({}, queue)
    bus = EventBus(
        queue,
        {"test-conf-id": mock_pipeline_scheduler},
        mock_config_manager,
        max_in_flight=1,
    )
    started = asyncio.Queue()

    async def execute(event):
        started.put_nowait(event)
        await asyncio.Event().wait()

    mock_pipeline_scheduler.execute.side_effect = execute
    first, queued, dropped = (
        _message_event(name) for name in ("first", "queued", "dropped")
    )
    temporary_file = tmp_path / "dropped.txt"
    temporary_file.touch()
    dropped.track_temporary_local_file(str(temporary_file))
    platform.commit_event(first)
    dispatcher = asyncio.create_task(bus.dispatch())
    try:
        assert await asyncio.wait_for(started.get(), 1) is first
        platform.commit_event(queued)
        with patch.object(dropped.trace, "record", wraps=dropped.trace.record) as trace:
            platform.commit_event(dropped)
            trace.assert_called_once_with(
                "pipeline_end", status="discarded", reason="queue_full", error=None
            )
        assert not temporary_file.exists()
        assert "queue_full" in caplog.text
        assert queue.full()
        assert mock_pipeline_scheduler.execute.await_count == 1
        next(iter(bus._pending_tasks)).cancel()
        assert await asyncio.wait_for(started.get(), 1) is queued
    finally:
        await asyncio.wait_for(bus.close(), 1)
        await dispatcher


@pytest.mark.asyncio
async def test_expiration_preserves_control_events_and_does_not_consume_capacity(
    mock_pipeline_scheduler, mock_config_manager, monkeypatch, tmp_path
):
    queue = EventQueue(3)
    bus = EventBus(
        queue,
        {"test-conf-id": mock_pipeline_scheduler},
        mock_config_manager,
        max_in_flight=1,
        queue_ttl=5,
    )
    stale = _message_event("stale")
    control = _message_event("control", kind="agent_wakeup")
    fresh = _message_event("fresh")
    temp_file = tmp_path / "stale.txt"
    temp_file.touch()
    stale.track_temporary_local_file(str(temp_file))
    when = 10
    monkeypatch.setattr("astrbot.core.event_queue.monotonic", lambda: when)
    monkeypatch.setattr("astrbot.core.event_bus.monotonic", lambda: when)
    queue.put_nowait(stale)
    queue.put_nowait(control)
    when += 5
    queue.put_nowait(fresh)
    processed = asyncio.Queue()
    mock_pipeline_scheduler.execute.side_effect = processed.put_nowait
    with patch.object(stale.trace, "record", wraps=stale.trace.record) as trace:
        dispatcher = asyncio.create_task(bus.dispatch())
        try:
            assert await asyncio.wait_for(processed.get(), 1) is control
            assert await asyncio.wait_for(processed.get(), 1) is fresh
            assert not temp_file.exists()
            trace.assert_called_once_with(
                "pipeline_end", status="discarded", reason="queue_expired", error=None
            )
        finally:
            await bus.close()
            await dispatcher


@pytest.mark.asyncio
async def test_close_releases_saturated_dispatcher_and_waiting_ingress(
    mock_pipeline_scheduler, mock_config_manager, tmp_path
):
    queue = EventQueue(1)
    bus = EventBus(
        queue,
        {"test-conf-id": mock_pipeline_scheduler},
        mock_config_manager,
        max_in_flight=1,
    )
    started = asyncio.Event()
    cleaned = asyncio.Event()

    async def execute(event):
        try:
            started.set()
            await asyncio.Event().wait()
        finally:
            cleaned.set()

    mock_pipeline_scheduler.execute.side_effect = execute
    queue.put_nowait(_message_event("running"))
    dispatcher = asyncio.create_task(bus.dispatch())
    await asyncio.wait_for(started.wait(), 1)
    queued, waiting = (
        _message_event(name, kind="agent_wakeup") for name in ("queued", "waiting")
    )
    paths = [tmp_path / event.session_id for event in (queued, waiting)]
    for event, path in zip((queued, waiting), paths, strict=True):
        path.touch()
        event.track_temporary_local_file(str(path))
    queue.put_nowait(queued)
    attempting = asyncio.Event()

    async def put():
        attempting.set()
        await queue.put(waiting)

    producer = asyncio.create_task(put())
    await asyncio.wait_for(attempting.wait(), 1)
    try:
        with pytest.raises(EventQueueUnavailable, match="queue_waiter_limit"):
            await queue.put(_message_event("excess", kind="agent_wakeup"))
        assert not producer.done()
    finally:
        await asyncio.wait_for(bus.close(), 1)
        await dispatcher
        with pytest.raises(EventQueueUnavailable, match="bus_closed"):
            await asyncio.wait_for(producer, 1)
    assert cleaned.is_set()
    assert not any(path.exists() for path in paths)
    await asyncio.wait_for(queue.join(), 1)
    assert mock_pipeline_scheduler.execute.await_count == 1


@pytest.mark.asyncio
async def test_cancelled_control_submission_releases_admission_waiter(tmp_path):
    queue = EventQueue(1)
    platform = _TestPlatform({}, queue)
    first = _message_event("first")
    abandoned = _message_event("abandoned", kind="agent_wakeup")
    temp_file = tmp_path / "abandoned"
    temp_file.touch()
    abandoned.track_temporary_local_file(str(temp_file))
    replacement = _message_event("replacement", kind="agent_wakeup")
    platform.commit_event(first)

    async def submit(event, attempting):
        attempting.set()
        await platform.submit_event(event)

    attempting = asyncio.Event()
    producer = asyncio.create_task(submit(abandoned, attempting))
    await asyncio.wait_for(attempting.wait(), 1)
    producer.cancel()
    with pytest.raises(asyncio.CancelledError):
        await producer
    assert not temp_file.exists()
    attempting.clear()
    producer = asyncio.create_task(submit(replacement, attempting))
    await asyncio.wait_for(attempting.wait(), 1)
    assert queue.get_nowait() is first
    await asyncio.wait_for(producer, 1)
    assert queue.get_nowait() is replacement


@pytest.mark.asyncio
async def test_async_get_wakes_blocked_control_producer():
    queue = EventQueue(1)
    existing = _message_event("existing")
    control = _message_event("control", kind="agent_wakeup")
    queue.put_nowait(existing)

    submitting = asyncio.Event()

    async def submit_control():
        submitting.set()
        await queue.put(control)

    producer = asyncio.create_task(submit_control())
    await asyncio.wait_for(submitting.wait(), 1)
    assert queue._waiting_producers == 1
    assert not producer.done()

    assert await asyncio.wait_for(queue.get(), 1) is existing
    await asyncio.wait_for(producer, 1)
    assert queue.get_nowait() is control

    queue.task_done()
    queue.task_done()
    await asyncio.wait_for(queue.join(), 1)


@pytest.mark.asyncio
async def test_stop_platform_preserves_other_events_enqueue_time(
    mock_config_manager, monkeypatch
):
    queue = EventQueue(2)
    bus = EventBus(queue, {}, mock_config_manager)
    retained = _message_event("retained", platform_id="other")
    stopped = _message_event("stopped")
    when = 10
    monkeypatch.setattr("astrbot.core.event_queue.monotonic", lambda: when)
    queue.put_nowait(retained)
    queue.put_nowait(stopped)
    when += 30
    await bus.stop_platform("bot")

    assert queue.get_nowait() is retained
    assert retained.queued_at == 10
    queue.task_done()
    await asyncio.wait_for(queue.join(), 1)
    with pytest.raises(EventQueueUnavailable, match="platform_stopped"):
        await queue.put(_message_event("late", kind="agent_wakeup"))


@pytest.mark.asyncio
async def test_stopping_blocked_producer_preserves_other_platforms_backlog(
    mock_config_manager,
):
    queue = EventQueue(1)
    bus = EventBus(queue, {}, mock_config_manager)
    retained = _message_event("retained", platform_id="other")
    queue.put_nowait(retained)
    joining = asyncio.create_task(queue.join())
    producer = asyncio.create_task(queue.put(_message_event("waiting")))
    await asyncio.sleep(0)
    assert not producer.done()
    await bus.stop_platform("bot")
    with pytest.raises(EventQueueUnavailable, match="platform_stopped"):
        await asyncio.wait_for(producer, 1)
    assert not joining.done()
    assert queue.get_nowait() is retained
    queue.task_done()
    await asyncio.wait_for(joining, 1)


@pytest.mark.asyncio
async def test_platform_capacity_is_fair_and_traces_queue_pressure(
    mock_pipeline_scheduler, mock_config_manager
):
    queue = EventQueue(4)
    bus = EventBus(
        queue,
        {"test-conf-id": mock_pipeline_scheduler},
        mock_config_manager,
        max_in_flight=2,
        max_in_flight_per_platform=1,
    )
    first_a, second_a, first_b = (
        _message_event(name, platform_id=platform_id)
        for name, platform_id in (("a1", "a"), ("a2", "a"), ("b1", "b"))
    )
    for event in (first_a, second_a):
        queue.put_nowait(event)
    started = asyncio.Queue()
    gates = {name: asyncio.Event() for name in ("a1", "a2", "b1")}
    completed = asyncio.Event()
    completed_count = 0
    recorded = {}

    async def execute(event):
        nonlocal completed_count
        started.put_nowait(event)
        try:
            await gates[event.session_id].wait()
        finally:
            completed_count += 1
            if completed_count == 3:
                completed.set()

    mock_pipeline_scheduler.execute.side_effect = execute
    for event in (first_a, second_a, first_b):
        original_record = event.trace.record

        def record(action, *, _event=event, _record=original_record, **fields):
            recorded.setdefault(_event.session_id, []).append((action, fields))
            _record(action, **fields)

        event.trace.record = record
    dispatcher = asyncio.create_task(bus.dispatch())
    try:
        initial = await asyncio.wait_for(started.get(), 1)
        assert initial.session_id == "a1"
        queue.put_nowait(first_b)
        assert (await asyncio.wait_for(started.get(), 1)).session_id == "b1"
        assert bus._active_by_platform == {"a": 1, "b": 1}
        assert len(bus._pending_tasks) == 2
        await asyncio.sleep(0)
        assert started.empty()

        first_a_trace = dict(recorded["a1"])["pipeline_start"]
        first_b_trace = dict(recorded["b1"])["pipeline_start"]
        assert first_a_trace["platform_id"] == "a"
        assert first_a_trace["queue_depth"] == 1
        assert first_a_trace["active_global"] == 1
        assert first_a_trace["active_platform"] == 1
        assert first_b_trace["platform_id"] == "b"
        assert first_b_trace["queue_depth"] == 1
        assert first_b_trace["active_global"] == 2
        assert first_b_trace["queue_wait_ms"] >= 0

        gates["a1"].set()
        assert (await asyncio.wait_for(started.get(), 1)).session_id == "a2"
        gates["b1"].set()
        gates["a2"].set()
        await asyncio.wait_for(completed.wait(), 1)
    finally:
        await asyncio.wait_for(bus.close(), 1)
        await asyncio.wait_for(dispatcher, 1)
    await asyncio.wait_for(queue.join(), 1)
    assert bus._active_by_platform == {}
    assert queue._waiting_producers == 0


@pytest.mark.asyncio
async def test_close_cancels_platform_capacity_waiters(
    mock_pipeline_scheduler, mock_config_manager
):
    queue = EventQueue(2)
    bus = EventBus(
        queue,
        {"test-conf-id": mock_pipeline_scheduler},
        mock_config_manager,
        max_in_flight=2,
        max_in_flight_per_platform=1,
    )
    first, queued = _message_event("first"), _message_event("queued")
    queue.put_nowait(first)
    queue.put_nowait(queued)
    started = asyncio.Event()

    async def execute(event):
        started.set()
        await asyncio.Event().wait()

    mock_pipeline_scheduler.execute.side_effect = execute
    dispatcher = asyncio.create_task(bus.dispatch())
    await asyncio.wait_for(started.wait(), 1)
    await asyncio.sleep(0)

    with patch.object(queued.trace, "record", wraps=queued.trace.record) as record:
        await asyncio.wait_for(bus.close(), 1)
        record.assert_called_once_with(
            "pipeline_end", status="cancelled", reason="bus_closed", error=None
        )
    await asyncio.wait_for(dispatcher, 1)
    await asyncio.wait_for(queue.join(), 1)
    assert bus._active_by_platform == {}
