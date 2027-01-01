"""Tests for AstrBotCoreLifecycle."""

import asyncio
import logging
import os
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import pytest_asyncio

from astrbot.core.core_lifecycle import AstrBotCoreLifecycle
from astrbot.core.log import LogBroker
from astrbot.core.platform.manager import PlatformManager
from astrbot.core.platform.platform import PlatformStatus
from astrbot.core.platform.register import platform_cls_map


@pytest.fixture
def mock_log_broker():
    """Create a mock log broker."""
    log_broker = MagicMock(spec=LogBroker)
    return log_broker


@pytest.fixture
def mock_db():
    """Create a mock database."""
    db = MagicMock()
    db.initialize = AsyncMock()
    db.chat_usage_writer.close = AsyncMock()
    return db


@pytest.fixture
def mock_astrbot_config():
    """Create a mock AstrBot config."""
    config = MagicMock()
    config.get = MagicMock(return_value="")
    config.__getitem__ = MagicMock(return_value={})
    config.copy = MagicMock(return_value={})
    return config


@pytest.fixture
def lifecycle(mock_log_broker, mock_db, mock_astrbot_config):
    """Build a lifecycle with an isolated configuration."""
    return AstrBotCoreLifecycle(mock_log_broker, mock_db, mock_astrbot_config)


class TestAstrBotCoreLifecycleInit:
    """Tests for AstrBotCoreLifecycle initialization."""

    def test_init(self, mock_log_broker, mock_db, mock_astrbot_config):
        """Test AstrBotCoreLifecycle initialization."""
        lifecycle = AstrBotCoreLifecycle(mock_log_broker, mock_db, mock_astrbot_config)

        assert lifecycle.log_broker == mock_log_broker
        assert lifecycle.db == mock_db
        assert lifecycle.astrbot_config is mock_astrbot_config
        assert lifecycle.subagents is None
        assert lifecycle.cron_manager is None
        assert lifecycle.temp_dir_cleaner is None

    def test_init_with_proxy(
        self,
        mock_log_broker,
        mock_db,
        mock_astrbot_config,
        monkeypatch: pytest.MonkeyPatch,
    ):
        """Test initialization with proxy settings."""
        mock_astrbot_config.get = MagicMock(
            side_effect=lambda key, default="": {
                "http_proxy": "http://proxy.example.com:8080",
                "no_proxy": ["localhost", "127.0.0.1"],
            }.get(key, default)
        )
        monkeypatch.delenv("http_proxy", raising=False)
        monkeypatch.delenv("https_proxy", raising=False)
        monkeypatch.delenv("no_proxy", raising=False)

        lifecycle = AstrBotCoreLifecycle(mock_log_broker, mock_db, mock_astrbot_config)

        assert lifecycle.log_broker == mock_log_broker
        assert lifecycle.db == mock_db
        # Verify proxy environment variables are set
        assert os.environ.get("http_proxy") == "http://proxy.example.com:8080"
        assert os.environ.get("https_proxy") == "http://proxy.example.com:8080"
        assert "localhost" in os.environ.get("no_proxy", "")
        assert "127.0.0.1" in os.environ.get("no_proxy", "")

    def test_init_clears_proxy(
        self,
        mock_log_broker,
        mock_db,
        mock_astrbot_config,
        monkeypatch: pytest.MonkeyPatch,
    ):
        """Test initialization clears proxy settings when configured."""
        mock_astrbot_config.get = MagicMock(return_value="")
        # Set proxy in environment to test clearing
        monkeypatch.setenv("http_proxy", "http://old-proxy:8080")
        monkeypatch.setenv("https_proxy", "http://old-proxy:8080")

        lifecycle = AstrBotCoreLifecycle(mock_log_broker, mock_db, mock_astrbot_config)

        assert lifecycle.log_broker == mock_log_broker
        # Verify proxy environment variables are cleared
        assert "http_proxy" not in os.environ
        assert "https_proxy" not in os.environ
        # Verify local APIs always bypass proxies after clearing the environment.
        assert os.environ.get("no_proxy") == "localhost,127.0.0.1,::1"


class TestAstrBotCoreLifecycleStop:
    """Tests for AstrBotCoreLifecycle.stop method."""

    @pytest.mark.asyncio
    async def test_stop_without_initialize(self, lifecycle, mock_db):
        """Test stop without initialize should not raise errors."""

        # Set up minimal state to avoid None attribute errors
        lifecycle.temp_dir_cleaner = None
        lifecycle.cron_manager = None
        lifecycle.provider_manager = MagicMock()
        lifecycle.provider_manager.terminate = AsyncMock()
        lifecycle.platform_manager = MagicMock()
        lifecycle.platform_manager.terminate = AsyncMock()
        lifecycle.kb_manager = MagicMock()
        lifecycle.kb_manager.terminate = AsyncMock()
        lifecycle.plugin_manager = MagicMock()
        lifecycle.plugin_manager.cancel_pending_starts = AsyncMock()
        lifecycle.plugin_manager.context = MagicMock()
        lifecycle.plugin_manager.context.get_all_stars = MagicMock(return_value=[])
        lifecycle.curr_tasks = []
        lifecycle.dashboard_shutdown_event = asyncio.Event()

        # Should not raise
        await lifecycle.stop()
        mock_db.chat_usage_writer.close.assert_awaited_once()


class TestAstrBotCoreLifecycleTaskWrapper:
    """Tests for AstrBotCoreLifecycle._task_wrapper method."""

    @pytest.mark.asyncio
    async def test_task_wrapper_with_exception(self, lifecycle):
        """Test task wrapper with exception."""

        async def failing_task():
            raise ValueError("Test error")

        task = asyncio.create_task(failing_task(), name="test_task")

        with patch("astrbot.core.core_lifecycle.logger") as mock_logger:
            await lifecycle._task_wrapper(task)

            # Verify error was logged
            mock_logger.error.assert_called()

    @pytest.mark.asyncio
    async def test_task_wrapper_with_cancelled_error(self, lifecycle):
        """Test task wrapper with CancelledError."""

        async def cancelled_task():
            raise asyncio.CancelledError()

        task = asyncio.create_task(cancelled_task(), name="test_task")

        # Should not raise and should not log
        with patch("astrbot.core.core_lifecycle.logger") as mock_logger:
            await lifecycle._task_wrapper(task)

            # CancelledError should be handled silently
            assert not any(
                "error" in str(call).lower()
                for call in mock_logger.error.call_args_list
            )


class TestAstrBotCoreLifecycleLoadPlatform:
    """Tests for AstrBotCoreLifecycle.load_platform method."""

    @pytest.mark.asyncio
    async def test_load_platform(self, lifecycle):
        """Test load_platform method."""

        # Set up mock platform manager
        mock_platform_manager = MagicMock()

        mock_inst1 = MagicMock()
        mock_inst1.meta = MagicMock()
        mock_inst1.meta.return_value.id = "inst1"
        mock_inst1.meta.return_value.name = "Instance1"
        mock_inst1.run = AsyncMock()

        mock_inst2 = MagicMock()
        mock_inst2.meta = MagicMock()
        mock_inst2.meta.return_value.id = "inst2"
        mock_inst2.meta.return_value.name = "Instance2"
        mock_inst2.run = AsyncMock()

        mock_platform_manager.get_insts = MagicMock(
            return_value=[mock_inst1, mock_inst2]
        )
        lifecycle.platform_manager = mock_platform_manager

        # Call load_platform
        tasks = lifecycle.load_platform()

        # Verify tasks were created
        assert len(tasks) == 2

        # Verify task names
        assert any("inst1" in task.get_name() for task in tasks)
        assert any("inst2" in task.get_name() for task in tasks)


class TestAstrBotCoreLifecycleDefaultChatProviderWarning:
    """Tests for startup warning when default chat provider is unset."""

    @staticmethod
    def _make_provider(provider_id: str):
        provider = MagicMock()
        provider.provider_config = {"id": provider_id}
        return provider

    @pytest.mark.parametrize(
        ("use_curr_provider", "expected_provider"),
        [
            (True, "openai_source/model-b"),
            (False, "openai_source/model-a"),
        ],
        ids=["curr-provider-set", "fallback-to-first-provider"],
    )
    def test_warns_for_multiple_enabled_chat_providers_without_default(
        self, lifecycle, use_curr_provider, expected_provider
    ):
        provider_a = self._make_provider("openai_source/model-a")
        provider_b = self._make_provider("openai_source/model-b")
        lifecycle.provider_manager = MagicMock(
            default_chat_provider_id="",
            provider_insts=[provider_a, provider_b],
            curr_provider_inst=provider_b if use_curr_provider else None,
        )

        with patch("astrbot.core.core_lifecycle.logger") as mock_logger:
            lifecycle._warn_about_unset_default_chat_provider()

        mock_logger.warning.assert_called_once()
        assert mock_logger.warning.call_args[0][1] == 2
        assert mock_logger.warning.call_args[0][2] == expected_provider

    def test_warns_only_once_per_lifecycle(self, lifecycle):
        lifecycle.provider_manager = MagicMock(
            default_chat_provider_id="",
            provider_insts=[
                self._make_provider("openai_source/model-a"),
                self._make_provider("openai_source/model-b"),
            ],
            curr_provider_inst=self._make_provider("openai_source/model-a"),
        )

        with patch("astrbot.core.core_lifecycle.logger") as mock_logger:
            lifecycle._warn_about_unset_default_chat_provider()
            lifecycle._warn_about_unset_default_chat_provider()

        mock_logger.warning.assert_called_once()

    def test_does_not_warn_with_single_enabled_chat_provider_without_default(
        self, lifecycle
    ):
        lifecycle.provider_manager = MagicMock(
            default_chat_provider_id="",
            provider_insts=[self._make_provider("openai_source/model-a")],
            curr_provider_inst=self._make_provider("openai_source/model-a"),
        )

        with patch("astrbot.core.core_lifecycle.logger") as mock_logger:
            lifecycle._warn_about_unset_default_chat_provider()

        mock_logger.warning.assert_not_called()

    def test_does_not_warn_when_default_chat_provider_is_set(self, lifecycle):
        lifecycle.provider_manager = MagicMock(
            default_chat_provider_id="openai_source/model-a",
            provider_insts=[
                self._make_provider("openai_source/model-a"),
                self._make_provider("openai_source/model-b"),
            ],
            curr_provider_inst=self._make_provider("openai_source/model-a"),
        )

        with patch("astrbot.core.core_lifecycle.logger") as mock_logger:
            lifecycle._warn_about_unset_default_chat_provider()

        mock_logger.warning.assert_not_called()

    def test_warns_when_default_provider_id_does_not_match_any_enabled_provider(
        self, lifecycle
    ):
        lifecycle.provider_manager = MagicMock(
            default_chat_provider_id="non-existent-id",
            provider_insts=[
                self._make_provider("openai_source/model-a"),
                self._make_provider("openai_source/model-b"),
            ],
            curr_provider_inst=self._make_provider("openai_source/model-b"),
        )

        with patch("astrbot.core.core_lifecycle.logger") as mock_logger:
            lifecycle._warn_about_unset_default_chat_provider()

        mock_logger.warning.assert_called_once()
        assert mock_logger.warning.call_args[0][1] == "non-existent-id"
        assert mock_logger.warning.call_args[0][2] == "openai_source/model-b"


class TestAstrBotCoreLifecycleInitialize:
    """Tests for AstrBotCoreLifecycle.initialize method."""

    @pytest.mark.asyncio
    async def test_initialize_sets_up_all_components(self, lifecycle, mock_db):
        """Test that initialize sets up all required components in correct order."""

        # Mock all the dependencies
        mock_db.initialize = AsyncMock()
        mock_db.get_preferences = AsyncMock(return_value=[])
        mock_html_renderer = MagicMock()
        mock_html_renderer.initialize = AsyncMock()

        mock_umop_config_router = MagicMock()
        mock_umop_config_router.initialize = AsyncMock()

        mock_astrbot_config_mgr = MagicMock()
        mock_astrbot_config_mgr.initialize = AsyncMock()
        mock_astrbot_config_mgr.default_conf = {}
        mock_astrbot_config_mgr.confs = {}

        mock_persona_mgr = MagicMock()
        mock_persona_mgr.initialize = AsyncMock()

        mock_provider_manager = MagicMock()
        mock_provider_manager.initialize = AsyncMock()

        mock_platform_manager = MagicMock()
        mock_platform_manager.initialize = AsyncMock()

        mock_conversation_manager = MagicMock()

        mock_platform_message_history_manager = MagicMock()

        mock_kb_manager = MagicMock()
        mock_kb_manager.initialize = AsyncMock()

        mock_cron_manager = MagicMock()

        mock_star_context = MagicMock()
        mock_star_context._register_tasks = []

        mock_plugin_manager = MagicMock()
        mock_plugin_manager.reload = AsyncMock()

        mock_pipeline_scheduler = MagicMock()
        mock_pipeline_scheduler.initialize = AsyncMock()

        mock_astrbot_updater = MagicMock()

        mock_event_bus = MagicMock()

        with (
            patch(
                "astrbot.core.core_lifecycle.HtmlRenderer",
                return_value=mock_html_renderer,
            ),
            patch(
                "astrbot.core.core_lifecycle.UmopConfigRouter",
                return_value=mock_umop_config_router,
            ),
            patch(
                "astrbot.core.core_lifecycle.AstrBotConfigManager",
                return_value=mock_astrbot_config_mgr,
            ),
            patch(
                "astrbot.core.core_lifecycle.PersonaManager",
                return_value=mock_persona_mgr,
            ),
            patch(
                "astrbot.core.core_lifecycle.ProviderManager",
                return_value=mock_provider_manager,
            ),
            patch(
                "astrbot.core.core_lifecycle.PlatformManager",
                return_value=mock_platform_manager,
            ),
            patch(
                "astrbot.core.core_lifecycle.ConversationManager",
                return_value=mock_conversation_manager,
            ),
            patch(
                "astrbot.core.core_lifecycle.PlatformMessageHistoryManager",
                return_value=mock_platform_message_history_manager,
            ),
            patch(
                "astrbot.core.core_lifecycle.KnowledgeBaseManager",
                return_value=mock_kb_manager,
            ),
            patch(
                "astrbot.core.core_lifecycle.CronJobManager",
                return_value=mock_cron_manager,
            ),
            patch(
                "astrbot.core.core_lifecycle.Context", return_value=mock_star_context
            ),
            patch(
                "astrbot.core.core_lifecycle.PluginManager",
                return_value=mock_plugin_manager,
            ),
            patch(
                "astrbot.core.core_lifecycle.PipelineScheduler",
                return_value=mock_pipeline_scheduler,
            ),
            patch(
                "astrbot.core.core_lifecycle.AstrBotUpdater",
                return_value=mock_astrbot_updater,
            ),
            patch("astrbot.core.core_lifecycle.EventBus", return_value=mock_event_bus),
            patch("astrbot.core.core_lifecycle.migra", new_callable=AsyncMock),
            patch(
                "astrbot.core.core_lifecycle.update_llm_metadata",
                new_callable=AsyncMock,
            ),
        ):
            await lifecycle.initialize()

        # Verify database initialized
        mock_db.initialize.assert_awaited_once()

        # Verify html renderer initialized
        mock_html_renderer.initialize.assert_awaited_once()
        assert lifecycle.star_context.html_renderer is mock_html_renderer

        # Verify UMOP config router initialized
        mock_umop_config_router.initialize.assert_awaited_once()

        # Verify config manager initialized
        mock_astrbot_config_mgr.initialize.assert_awaited_once()

        # Verify persona manager initialized
        mock_persona_mgr.initialize.assert_awaited_once()

        # Verify provider manager initialized
        mock_provider_manager.initialize.assert_awaited_once()

        # Verify platform manager initialized
        mock_platform_manager.initialize.assert_awaited_once()

        # Verify plugin manager reloaded
        mock_plugin_manager.reload.assert_awaited_once_with(background=True)

        # Verify knowledge base manager initialized
        mock_kb_manager.initialize.assert_awaited_once()

        # Verify pipeline scheduler loaded
        assert lifecycle.pipeline_scheduler_mapping is not None

    @pytest.mark.asyncio
    async def test_initialize_handles_migration_failure(self, lifecycle, mock_db):
        """Test that initialize handles migration failures gracefully."""

        mock_db.initialize = AsyncMock()
        mock_db.get_preferences = AsyncMock(return_value=[])

        mock_html_renderer = MagicMock()
        mock_html_renderer.initialize = AsyncMock()

        mock_umop_config_router = MagicMock()
        mock_umop_config_router.initialize = AsyncMock()

        mock_astrbot_config_mgr = MagicMock()
        mock_astrbot_config_mgr.initialize = AsyncMock()
        mock_astrbot_config_mgr.default_conf = {}
        mock_astrbot_config_mgr.confs = {}

        # Mock components that need to be created for initialize to continue
        with (
            patch(
                "astrbot.core.core_lifecycle.HtmlRenderer",
                return_value=mock_html_renderer,
            ),
            patch(
                "astrbot.core.core_lifecycle.UmopConfigRouter",
                return_value=mock_umop_config_router,
            ),
            patch(
                "astrbot.core.core_lifecycle.AstrBotConfigManager",
                return_value=mock_astrbot_config_mgr,
            ),
            patch(
                "astrbot.core.core_lifecycle.PersonaManager",
                return_value=MagicMock(initialize=AsyncMock()),
            ),
            patch(
                "astrbot.core.core_lifecycle.ProviderManager",
                return_value=MagicMock(initialize=AsyncMock()),
            ),
            patch(
                "astrbot.core.core_lifecycle.PlatformManager",
                return_value=MagicMock(initialize=AsyncMock()),
            ),
            patch(
                "astrbot.core.core_lifecycle.ConversationManager",
                return_value=MagicMock(),
            ),
            patch(
                "astrbot.core.core_lifecycle.PlatformMessageHistoryManager",
                return_value=MagicMock(),
            ),
            patch(
                "astrbot.core.core_lifecycle.KnowledgeBaseManager",
                return_value=MagicMock(initialize=AsyncMock()),
            ),
            patch(
                "astrbot.core.core_lifecycle.CronJobManager",
                return_value=MagicMock(),
            ),
            patch(
                "astrbot.core.core_lifecycle.Context",
                return_value=MagicMock(_register_tasks=[]),
            ),
            patch(
                "astrbot.core.core_lifecycle.PluginManager",
                return_value=MagicMock(reload=AsyncMock()),
            ),
            patch(
                "astrbot.core.core_lifecycle.PipelineScheduler",
                return_value=MagicMock(initialize=AsyncMock()),
            ),
            patch(
                "astrbot.core.core_lifecycle.AstrBotUpdater",
                return_value=MagicMock(),
            ),
            patch(
                "astrbot.core.core_lifecycle.EventBus",
                return_value=MagicMock(),
            ),
            patch(
                "astrbot.core.core_lifecycle.migra",
                AsyncMock(side_effect=Exception("Migration failed")),
            ),
            patch("astrbot.core.core_lifecycle.logger") as mock_logger,
            patch(
                "astrbot.core.core_lifecycle.update_llm_metadata",
                new_callable=AsyncMock,
            ),
        ):
            mock_logger.level = logging.INFO
            # Should not raise, just log the error
            await lifecycle.initialize()

            # Verify migration error was logged
            mock_logger.error.assert_called()


class TestAstrBotCoreLifecycleStart:
    """Tests for AstrBotCoreLifecycle.start method."""

    @pytest.mark.asyncio
    async def test_start_loads_event_bus_and_runs(self, lifecycle):
        """Test that start loads event bus and runs tasks."""

        # Set up minimal state
        lifecycle.event_bus = MagicMock()
        lifecycle.event_bus.dispatch = AsyncMock()

        lifecycle.cron_manager = None

        lifecycle.temp_dir_cleaner = None

        lifecycle.star_context = MagicMock()
        lifecycle.star_context._register_tasks = []

        lifecycle.plugin_manager = MagicMock()
        lifecycle.plugin_manager.context = MagicMock()
        lifecycle.plugin_manager.context.get_all_stars = MagicMock(return_value=[])

        lifecycle.provider_manager = MagicMock()
        lifecycle.provider_manager.terminate = AsyncMock()

        lifecycle.platform_manager = MagicMock()
        lifecycle.platform_manager.terminate = AsyncMock()

        lifecycle.kb_manager = MagicMock()
        lifecycle.kb_manager.terminate = AsyncMock()

        lifecycle.dashboard_shutdown_event = asyncio.Event()

        lifecycle.curr_tasks = []

        with (
            patch(
                "astrbot.core.core_lifecycle.star_handlers_registry"
            ) as mock_registry,
            patch(
                "astrbot.core.core_lifecycle.create_event_loop_diagnostic_tasks",
                return_value=[],
            ),
            patch("astrbot.core.core_lifecycle.logger"),
        ):
            mock_registry.get_handlers_by_event_type = MagicMock(return_value=[])

            await lifecycle.start()

        lifecycle.event_bus.dispatch.assert_awaited_once()
        assert len(lifecycle.curr_tasks) == 1

    @pytest.mark.asyncio
    async def test_start_calls_on_astrbot_loaded_hook(self, lifecycle):
        """Test that start calls the OnAstrBotLoadedEvent handlers."""

        # Set up minimal state
        lifecycle.event_bus = MagicMock()
        lifecycle.event_bus.dispatch = AsyncMock()

        lifecycle.cron_manager = None
        lifecycle.temp_dir_cleaner = None

        lifecycle.star_context = MagicMock()
        lifecycle.star_context._register_tasks = []

        lifecycle.plugin_manager = MagicMock()
        lifecycle.plugin_manager.context = MagicMock()
        lifecycle.plugin_manager.context.get_all_stars = MagicMock(return_value=[])

        lifecycle.provider_manager = MagicMock()
        lifecycle.provider_manager.terminate = AsyncMock()

        lifecycle.platform_manager = MagicMock()
        lifecycle.platform_manager.terminate = AsyncMock()

        lifecycle.kb_manager = MagicMock()
        lifecycle.kb_manager.terminate = AsyncMock()

        lifecycle.dashboard_shutdown_event = asyncio.Event()

        lifecycle.curr_tasks = []

        # Create a mock handler
        mock_handler = MagicMock()
        mock_handler.handler = AsyncMock()
        mock_handler.handler_module_path = "test_module"
        mock_handler.handler_name = "test_handler"

        with (
            patch(
                "astrbot.core.core_lifecycle.star_handlers_registry"
            ) as mock_registry,
            patch(
                "astrbot.core.core_lifecycle.create_event_loop_diagnostic_tasks",
                return_value=[],
            ),
            patch(
                "astrbot.core.core_lifecycle.star_map",
                {"test_module": MagicMock(name="Test Handler")},
            ),
            patch("astrbot.core.core_lifecycle.logger"),
        ):
            mock_registry.get_handlers_by_event_type = MagicMock(
                return_value=[mock_handler]
            )

            await lifecycle.start()

            # Verify handler and event bus dispatch were awaited deterministically
            mock_handler.handler.assert_awaited_once()
            lifecycle.event_bus.dispatch.assert_awaited_once()


class TestAstrBotCoreLifecycleStopAdditional:
    """Additional tests for AstrBotCoreLifecycle.stop method."""

    @pytest.mark.asyncio
    async def test_stop_cancels_all_tasks(self, lifecycle):
        """Test that stop cancels all current tasks."""

        lifecycle.temp_dir_cleaner = None
        lifecycle.cron_manager = None

        lifecycle.plugin_manager = MagicMock()
        lifecycle.plugin_manager.cancel_pending_starts = AsyncMock()
        lifecycle.plugin_manager.context = MagicMock()
        lifecycle.plugin_manager.context.get_all_stars = MagicMock(return_value=[])

        lifecycle.provider_manager = MagicMock()
        lifecycle.provider_manager.terminate = AsyncMock()

        lifecycle.platform_manager = MagicMock()
        lifecycle.platform_manager.terminate = AsyncMock()

        lifecycle.kb_manager = MagicMock()
        lifecycle.kb_manager.terminate = AsyncMock()

        lifecycle.dashboard_shutdown_event = asyncio.Event()

        # Create mock tasks
        mock_task1 = MagicMock(spec=asyncio.Task)
        mock_task1.cancel = MagicMock()
        mock_task1.get_name = MagicMock(return_value="task1")

        mock_task2 = MagicMock(spec=asyncio.Task)
        mock_task2.cancel = MagicMock()
        mock_task2.get_name = MagicMock(return_value="task2")

        lifecycle.curr_tasks = [mock_task1, mock_task2]

        await lifecycle.stop()

        # Verify tasks were cancelled
        mock_task1.cancel.assert_called_once()
        mock_task2.cancel.assert_called_once()

    @pytest.mark.asyncio
    async def test_stop_terminates_all_managers(self, lifecycle):
        """Test that stop terminates all managers in correct order."""
        renderer = AsyncMock()
        lifecycle.html_renderer = renderer

        lifecycle.temp_dir_cleaner = None
        lifecycle.cron_manager = None

        lifecycle.plugin_manager = MagicMock()
        lifecycle.plugin_manager.cancel_pending_starts = AsyncMock()
        lifecycle.plugin_manager.context = MagicMock()
        lifecycle.plugin_manager.context.get_all_stars = MagicMock(return_value=[])

        lifecycle.provider_manager = MagicMock()
        lifecycle.provider_manager.terminate = AsyncMock()

        lifecycle.platform_manager = MagicMock()
        lifecycle.platform_manager.terminate = AsyncMock()

        lifecycle.kb_manager = MagicMock()
        lifecycle.kb_manager.terminate = AsyncMock()

        lifecycle.dashboard_shutdown_event = asyncio.Event()

        lifecycle.curr_tasks = []

        await lifecycle.stop()

        # Verify all managers were terminated
        lifecycle.plugin_manager.cancel_pending_starts.assert_awaited_once()
        renderer.close.assert_awaited_once()
        lifecycle.provider_manager.terminate.assert_awaited_once()
        lifecycle.platform_manager.terminate.assert_awaited_once()
        lifecycle.kb_manager.terminate.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_stop_handles_plugin_termination_error(self, lifecycle):
        """Test that stop handles plugin termination errors gracefully."""

        lifecycle.temp_dir_cleaner = None
        lifecycle.cron_manager = None

        # Create a mock plugin that raises exception on termination
        mock_plugin = MagicMock()
        mock_plugin.name = "test_plugin"

        lifecycle.plugin_manager = MagicMock()
        lifecycle.plugin_manager.cancel_pending_starts = AsyncMock()
        lifecycle.plugin_manager.context = MagicMock()
        lifecycle.plugin_manager.context.get_all_stars = MagicMock(
            return_value=[mock_plugin]
        )
        lifecycle.plugin_manager._terminate_plugin = AsyncMock(
            side_effect=Exception("Plugin termination failed")
        )

        lifecycle.provider_manager = MagicMock()
        lifecycle.provider_manager.terminate = AsyncMock()

        lifecycle.platform_manager = MagicMock()
        lifecycle.platform_manager.terminate = AsyncMock()

        lifecycle.kb_manager = MagicMock()
        lifecycle.kb_manager.terminate = AsyncMock()

        lifecycle.dashboard_shutdown_event = asyncio.Event()

        lifecycle.curr_tasks = []

        with patch("astrbot.core.core_lifecycle.logger") as mock_logger:
            # Should not raise
            await lifecycle.stop()

            # Verify warning was logged about plugin termination failure
            mock_logger.warning.assert_called()


class TestAstrBotCoreLifecycleRestart:
    """Tests for AstrBotCoreLifecycle.restart method."""

    @pytest_asyncio.fixture
    async def platforms(self, monkeypatch):
        config = {"id": "bot", "type": "test", "enable": True}
        settings = {"platform": [config], "platform_settings": {}}
        manager = PlatformManager(settings, asyncio.Queue())

        def adapter(config, *_):
            return SimpleNamespace(
                config=config,
                client_self_id=config["id"],
                meta=lambda: SimpleNamespace(id=config["id"], name="test"),
                run=asyncio.Event().wait,
                terminate=AsyncMock(),
            )

        monkeypatch.setitem(platform_cls_map, "test", adapter)
        await manager.load_platform(config)
        return manager

    @pytest.mark.asyncio
    async def test_shutdown_waits_for_reload(self, platforms):
        bot = platforms.get_insts()[0]
        closing, release = asyncio.Event(), asyncio.Event()

        async def terminate():
            closing.set()
            await release.wait()

        bot.terminate.side_effect = terminate
        reload = asyncio.create_task(platforms.reload(platforms.platforms_config[0]))
        async with asyncio.timeout(2):
            await closing.wait()
            asyncio.get_running_loop().call_soon(release.set)
            await platforms.terminate(concurrent=True)
            assert bot.status is PlatformStatus.STOPPED
            await reload
            assert not platforms.get_insts()

    @pytest.mark.asyncio
    async def test_overlapping_reloads_keep_one_adapter(self, platforms):
        bot = platforms.get_insts()[0]

        async def slow_terminate():
            await asyncio.sleep(0.05)

        bot.terminate.side_effect = slow_terminate
        config = platforms.platforms_config[0]
        await asyncio.gather(
            platforms.reload({**config, "label": "first"}),
            platforms.reload({**config, "label": "second"}),
        )
        insts = platforms.get_insts()
        assert len(insts) == 1
        assert insts[0] is platforms._inst_map["bot"]
        assert insts[0].config["label"] == "second"
        bot.terminate.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_reload_of_other_bot_not_blocked(self, platforms):
        other_config = {**platforms.platforms_config[0], "id": "other"}
        platforms.platforms_config.append(other_config)
        await platforms.load_platform(other_config)
        bot = platforms._inst_map["bot"]
        closing, release = asyncio.Event(), asyncio.Event()

        async def slow_terminate():
            closing.set()
            await release.wait()

        bot.terminate.side_effect = slow_terminate
        other = platforms._inst_map["other"]
        reload_bot = asyncio.create_task(
            platforms.reload(platforms.platforms_config[0])
        )
        try:
            async with asyncio.timeout(2):
                await closing.wait()
                # A different bot's reload must not wait for bot's lock.
                await platforms.reload({**other_config, "label": "reloaded"})
        finally:
            release.set()
            await reload_bot
        assert {inst.client_self_id for inst in platforms.get_insts()} == {
            "bot",
            "other",
        }
        assert len(platforms.get_insts()) == 2
        # The other bot really was reloaded: old adapter terminated and a
        # replacement with the new config installed.
        other.terminate.assert_awaited_once()
        assert platforms._inst_map["other"] is not other
        assert platforms._inst_map["other"].config["label"] == "reloaded"

    @pytest.mark.asyncio
    async def test_terminate_platform_during_reload(self, platforms):
        bot = platforms.get_insts()[0]
        closing, release = asyncio.Event(), asyncio.Event()

        async def slow_terminate():
            closing.set()
            await release.wait()

        bot.terminate.side_effect = slow_terminate
        reload_bot = asyncio.create_task(
            platforms.reload(platforms.platforms_config[0])
        )
        async with asyncio.timeout(2):
            await closing.wait()
            terminate = asyncio.create_task(platforms.terminate_platform("bot"))
            release.set()
            await reload_bot
            await terminate
        assert not platforms.get_insts()
        assert "bot" not in platforms._inst_map

    @pytest.mark.asyncio
    async def test_delete_lock_blocks_concurrent_reload(self, platforms):
        """A reload racing a delete must not leave a deleted bot running."""
        config = platforms.platforms_config[0]

        async def delete():
            # Mirror BotConfigService.delete_bot: hold the lifecycle lock
            # across termination and config removal.
            async with platforms.platform_lifecycle("bot"):
                await platforms.terminate_platform("bot")
                await asyncio.sleep(0.05)
                platforms.platforms_config.remove(config)

        await asyncio.gather(delete(), platforms.reload(config))
        assert not platforms.get_insts()
        assert "bot" not in platforms._inst_map

    @pytest.mark.asyncio
    async def test_loaded_handlers_run_outside_bot_lock(self, platforms, monkeypatch):
        """OnPlatformLoaded handlers may call lifecycle ops for the same bot."""

        async def handler():
            await platforms.terminate_platform("bot")

        monkeypatch.setattr(platforms, "_dispatch_platform_loaded_handlers", handler)
        async with asyncio.timeout(2):
            await platforms.reload(platforms.platforms_config[0])
        assert not platforms.get_insts()

    @pytest.mark.asyncio
    async def test_stale_cleanup_waits_for_stale_bot_lock(self, platforms):
        other_config = {**platforms.platforms_config[0], "id": "other"}
        platforms.platforms_config.append(other_config)
        await platforms.load_platform(other_config)
        other = platforms._inst_map["other"]
        platforms.platforms_config.remove(other_config)

        async with platforms.platform_lifecycle("other"):
            cleanup = asyncio.create_task(
                platforms.reload(platforms.platforms_config[0])
            )
            await asyncio.sleep(0.05)
            # Cleanup must wait for other's lock instead of terminating
            # the adapter while its lifecycle operation is in flight.
            assert not cleanup.done()
            other.terminate.assert_not_awaited()
        async with asyncio.timeout(2):
            await cleanup
        other.terminate.assert_awaited_once()
        assert "other" not in platforms._inst_map

    @pytest.mark.asyncio
    async def test_idle_bot_lock_entry_is_removed(self, platforms):
        await platforms.terminate_platform("bot")
        assert "bot" not in platforms._bot_locks
        assert "bot" not in platforms._bot_lock_owners

    @pytest.mark.asyncio
    @pytest.mark.parametrize("stall", [False, True], ids=["normal", "stalled"])
    async def test_platform_restart(self, lifecycle, platforms, monkeypatch, stall):
        core = lifecycle
        core.provider_manager = AsyncMock()
        core.kb_manager = AsyncMock()
        core.dashboard_shutdown_event = asyncio.Event()
        core.platform_manager = platforms
        await platforms.load_platform({**platforms.platforms_config[0], "id": "other"})
        webchat = SimpleNamespace(client_self_id="webchat", terminate=AsyncMock())
        platforms.platform_insts.append(webchat)
        adapters = platforms.get_insts().copy()
        release, events = asyncio.Event(), []

        async def terminate():
            try:
                await release.wait()
            except asyncio.CancelledError:
                events.append("cancelled")
                await release.wait()

        if stall:
            adapters[0].terminate.side_effect = terminate
            grace = 0.05
            monkeypatch.setattr(
                "astrbot.core.core_lifecycle.PLATFORM_RESTART_TIMEOUT", grace
            )
            asyncio.get_running_loop().call_later(grace, events.append, "deadline")
        with patch("astrbot.core.core_lifecycle.threading") as threads:
            task = asyncio.create_task(core.restart())
            try:
                done, _ = await asyncio.wait({task}, timeout=2)
                assert done, "Restart blocked on platform cleanup"
                await task
                assert events == (["deadline", "cancelled"] if stall else [])
                for adapter in adapters:
                    adapter.terminate.assert_awaited_once()
                assert core.dashboard_shutdown_event.is_set()
                threads.Thread.return_value.start.assert_called_once()
            finally:
                release.set()
                await task

    @pytest.mark.asyncio
    async def test_restart_terminates_managers_and_starts_thread(
        self, lifecycle, mock_db
    ):
        """Test that restart terminates managers and starts reboot thread."""

        lifecycle.provider_manager = MagicMock()
        lifecycle.provider_manager.terminate = AsyncMock()

        lifecycle.platform_manager = MagicMock()
        lifecycle.platform_manager.terminate = AsyncMock()

        lifecycle.kb_manager = MagicMock()
        lifecycle.kb_manager.terminate = AsyncMock()

        lifecycle.dashboard_shutdown_event = asyncio.Event()

        lifecycle.astrbot_updater = MagicMock()

        # Replace only this module's reference; patching threading.Thread also
        # disables the executor worker used by asyncio.to_thread during shutdown.
        with patch("astrbot.core.core_lifecycle.threading") as mock_threading:
            await asyncio.wait_for(lifecycle.restart(), timeout=5)

            # Verify managers were terminated
            lifecycle.provider_manager.terminate.assert_awaited_once()
            lifecycle.platform_manager.terminate.assert_awaited_once()
            lifecycle.kb_manager.terminate.assert_awaited_once()
            mock_db.chat_usage_writer.close.assert_awaited_once()

            # Verify thread was started
            mock_threading.Thread.assert_called_once()
            mock_threading.Thread.return_value.start.assert_called_once()


class TestAstrBotCoreLifecycleLoadPipelineScheduler:
    """Tests for AstrBotCoreLifecycle.load_pipeline_scheduler method."""

    @pytest.mark.asyncio
    async def test_load_pipeline_scheduler_creates_schedulers(self, lifecycle):
        """Test that load_pipeline_scheduler creates schedulers for each config."""

        mock_astrbot_config_mgr = MagicMock()
        mock_astrbot_config_mgr.confs = {
            "config1": MagicMock(),
            "config2": MagicMock(),
        }

        mock_plugin_manager = MagicMock()

        mock_scheduler1 = MagicMock()
        mock_scheduler1.initialize = AsyncMock()

        mock_scheduler2 = MagicMock()
        mock_scheduler2.initialize = AsyncMock()

        with (
            patch(
                "astrbot.core.core_lifecycle.PipelineScheduler"
            ) as mock_scheduler_cls,
            patch("astrbot.core.core_lifecycle.PipelineContext"),
        ):
            # Configure mock to return different schedulers
            mock_scheduler_cls.side_effect = [mock_scheduler1, mock_scheduler2]

            lifecycle.astrbot_config_mgr = mock_astrbot_config_mgr
            lifecycle.plugin_manager = mock_plugin_manager

            result = await lifecycle.load_pipeline_scheduler()

            # Verify schedulers were created for each config
            assert len(result) == 2
            assert "config1" in result
            assert "config2" in result

    @pytest.mark.asyncio
    async def test_reload_pipeline_scheduler_updates_existing(self, lifecycle):
        """Test that reload_pipeline_scheduler updates existing scheduler."""

        mock_astrbot_config_mgr = MagicMock()
        mock_astrbot_config_mgr.confs = {
            "config1": MagicMock(),
        }

        mock_plugin_manager = MagicMock()

        mock_new_scheduler = MagicMock()
        mock_new_scheduler.initialize = AsyncMock()

        lifecycle.astrbot_config_mgr = mock_astrbot_config_mgr
        lifecycle.plugin_manager = mock_plugin_manager
        lifecycle.pipeline_scheduler_mapping = {}

        with (
            patch(
                "astrbot.core.core_lifecycle.PipelineScheduler"
            ) as mock_scheduler_cls,
            patch("astrbot.core.core_lifecycle.PipelineContext"),
        ):
            mock_scheduler_cls.return_value = mock_new_scheduler

            await lifecycle.reload_pipeline_scheduler("config1")

            # Verify scheduler was added to mapping
            assert "config1" in lifecycle.pipeline_scheduler_mapping
            mock_new_scheduler.initialize.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_reload_pipeline_scheduler_raises_for_missing_config(self, lifecycle):
        """Test that reload_pipeline_scheduler raises error for missing config."""

        mock_astrbot_config_mgr = MagicMock()
        mock_astrbot_config_mgr.confs = {}

        lifecycle.astrbot_config_mgr = mock_astrbot_config_mgr

        with pytest.raises(ValueError, match="配置文件 .* 不存在"):
            await lifecycle.reload_pipeline_scheduler("nonexistent")
