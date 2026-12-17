"""Tests for the plugin-aware logger exposed by ``astrbot.api``."""

import asyncio
import json
import logging
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

import astrbot.api as api
from astrbot.core.log import LogBroker, LogManager, LogQueueHandler, log_context
from astrbot.core.star import Star
from astrbot.core.star.star import StarMetadata, star_map


@pytest.fixture
def isolated_logger_state(monkeypatch: pytest.MonkeyPatch):
    """Isolate global logger levels and sink state for level tests."""
    loggers = [
        logging.getLogger(),
        *(logging.getLogger(name) for name in LogManager._NOISY_LOGGER_LEVELS),
    ]
    previous_levels = {logger: logger.level for logger in loggers}
    console_output = MagicMock()
    console_output.isatty.return_value = False
    monkeypatch.setattr(LogManager, "_configured_level", None, raising=False)
    monkeypatch.setattr(LogManager, "_configured", LogManager._configured)
    monkeypatch.setattr(LogManager, "_console_output", console_output)
    monkeypatch.setattr(LogManager, "_console_sink_id", LogManager._console_sink_id)
    monkeypatch.setattr(LogManager, "_plugin_logger_names", set())
    monkeypatch.setattr(LogManager, "_plugin_level_overrides", {})
    monkeypatch.setattr(LogManager, "_log_broker", None)
    monkeypatch.setattr("astrbot.core.log._loguru", MagicMock())
    yield
    for logger, level in previous_levels.items():
        logger.setLevel(level)


class _RecordingHandler(logging.Handler):
    """Capture records emitted through the root logging handler."""

    def __init__(self) -> None:
        super().__init__()
        self.records: list[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)


def test_queue_log_contains_structured_source_and_platform_fields() -> None:
    """Ensure queue entries expose fields used by Dashboard log filters."""
    broker = LogBroker()
    plugin_logger = logging.Logger("astrbot.plugin.weather")
    LogManager.set_queue_handler(plugin_logger, broker)

    with log_context("qq-bot-1", "aiocqhttp"):
        plugin_logger.info("Weather updated", extra={"category": "user_chat"})

    entry = broker.log_cache[-1]
    assert entry["source"] == "plugin"
    assert entry["plugin_name"] == "weather"
    assert entry["platform_id"] == "qq-bot-1"
    assert entry["platform_type"] == "aiocqhttp"
    assert entry["category"] == "user_chat"


@pytest.mark.asyncio
async def test_detached_task_does_not_keep_expired_log_context() -> None:
    """Ensure a detached task cannot retain an event's expired platform."""
    broker = LogBroker()
    core_logger = logging.Logger("astrbot.context_test")
    LogManager.set_queue_handler(core_logger, broker)
    release_task = asyncio.Event()

    async def emit_after_context_exit() -> None:
        """Emit a log after the parent context has ended."""
        await release_task.wait()
        core_logger.info("Background task completed")

    with log_context("telegram-bot-1", "telegram"):
        task = asyncio.create_task(emit_after_context_exit())

    release_task.set()
    await task

    entry = broker.log_cache[-1]
    assert entry["source"] == "core"
    assert entry["plugin_name"] is None
    assert entry["platform_id"] is None
    assert entry["platform_type"] is None


@pytest.mark.asyncio
async def test_concurrent_log_contexts_do_not_mix_platforms() -> None:
    """Ensure concurrent message tasks retain their own platform metadata."""
    broker = LogBroker()
    core_logger = logging.Logger("astrbot.concurrent_context_test")
    LogManager.set_queue_handler(core_logger, broker)

    async def emit_for_platform(platform_id: str, platform_type: str) -> None:
        """Emit one log inside a platform context.

        Args:
            platform_id: Unique platform instance ID.
            platform_type: Platform adapter type.
        """
        with log_context(platform_id, platform_type):
            await asyncio.sleep(0)
            core_logger.info(platform_id)

    await asyncio.gather(
        emit_for_platform("qq-bot-1", "aiocqhttp"),
        emit_for_platform("telegram-bot-1", "telegram"),
    )

    qq_entry = next(entry for entry in broker.log_cache if "qq-bot-1" in entry["data"])
    telegram_entry = next(
        entry for entry in broker.log_cache if "telegram-bot-1" in entry["data"]
    )
    assert qq_entry["platform_type"] == "aiocqhttp"
    assert telegram_entry["platform_type"] == "telegram"


def test_plugin_logger_cache_refreshes_after_plugin_rename(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Ensure a cached logger follows the latest plugin metadata name.

    Args:
        monkeypatch: Pytest fixture used to isolate the plugin registry change.
    """
    module_path = "data.plugins.cache_refresh.main"
    caller_module = "data.plugins.cache_refresh.helpers"
    monkeypatch.setattr(LogManager, "_plugin_logger_names", set())
    monkeypatch.setattr(LogManager, "_plugin_level_overrides", {})
    monkeypatch.setitem(
        star_map,
        module_path,
        StarMetadata(name="old_name", module_path=module_path),
    )
    api._logger_cache.pop(caller_module, None)

    try:
        old_logger = api._resolve_caller_logger(caller_module)
        star_map[module_path] = StarMetadata(
            name="new_name",
            module_path=module_path,
        )
        new_logger = api._resolve_caller_logger(caller_module)

        assert old_logger.name == "astrbot.plugin.old_name"
        assert new_logger.name == "astrbot.plugin.new_name"
    finally:
        api._logger_cache.pop(caller_module, None)


def test_global_level_sync_updates_plugin_loggers(
    monkeypatch: pytest.MonkeyPatch,
    isolated_logger_state: None,
) -> None:
    """Ensure global level syncing updates plugins without overrides.

    Args:
        monkeypatch: Pytest fixture used to isolate LogManager class state.
    """
    plugin_name = "mock_level_sync"
    plugin_logger = logging.getLogger(f"astrbot.plugin.{plugin_name}")
    previous_level = plugin_logger.level
    global_logger = logging.Logger("global_level_sync")
    monkeypatch.setattr(LogManager, "_plugin_logger_names", {plugin_name})
    monkeypatch.setattr(LogManager, "_plugin_level_overrides", {})

    try:
        LogManager.configure_logger(global_logger, {"log_level": "WARNING"})

        assert global_logger.level == logging.WARNING
        assert plugin_logger.level == logging.WARNING
    finally:
        plugin_logger.setLevel(previous_level)


def test_legacy_plugin_without_super_uses_dedicated_logger(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Ensure the historical API logger works without ``Star.__init__``.

    Args:
        monkeypatch: Pytest fixture used to isolate logger and registry state.
    """
    module_path = "data.plugins.legacy_logger.main"
    namespace = {
        "__name__": module_path,
        "Star": Star,
        "logger": api.logger,
    }
    exec(
        "class LegacyPlugin(Star):\n"
        "    def __init__(self, context):\n"
        "        self.context = context\n"
        "    def logger_state(self):\n"
        "        return (\n"
        "            logger.name,\n"
        "            logger.getEffectiveLevel(),\n"
        "            logger.isEnabledFor(20),\n"
        "            logger.isEnabledFor(30),\n"
        "        )\n",
        namespace,
    )
    star_map[module_path].name = "legacy_logger"
    monkeypatch.setattr(LogManager, "_plugin_logger_names", set())
    monkeypatch.setattr(LogManager, "_log_broker", None)
    monkeypatch.setattr(
        LogManager,
        "_plugin_level_overrides",
        {"legacy_logger": "WARNING"},
    )
    api._logger_cache.pop(module_path, None)

    try:
        plugin = namespace["LegacyPlugin"](object())

        assert plugin.logger_state() == (
            "astrbot.plugin.legacy_logger",
            logging.WARNING,
            False,
            True,
        )
        assert "legacy_logger" in LogManager._plugin_logger_names
    finally:
        api._logger_cache.pop(module_path, None)


def test_queue_handler_only_scans_plugins_for_global_logger(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Ensure registering a plugin logger does not rescan every plugin.

    Args:
        monkeypatch: Pytest fixture used to isolate LogManager class state.
    """
    broker = LogBroker()
    existing_name = "queue_handler_existing"
    existing_logger = logging.getLogger(f"astrbot.plugin.{existing_name}")
    previous_handlers = existing_logger.handlers.copy()
    previous_filters = existing_logger.filters.copy()
    existing_logger.handlers.clear()
    existing_logger.filters.clear()
    plugin_logger = logging.Logger("astrbot.plugin.queue_handler_new")
    global_logger = logging.Logger("astrbot")
    monkeypatch.setattr(LogManager, "_plugin_logger_names", {existing_name})
    monkeypatch.setattr(LogManager, "_log_broker", None)

    try:
        LogManager.set_queue_handler(plugin_logger, broker)

        assert any(
            isinstance(handler, LogQueueHandler) for handler in plugin_logger.handlers
        )
        assert not any(
            isinstance(handler, LogQueueHandler) for handler in existing_logger.handlers
        )

        LogManager.set_queue_handler(global_logger, broker)

        assert any(
            isinstance(handler, LogQueueHandler) for handler in global_logger.handlers
        )
        assert any(
            isinstance(handler, LogQueueHandler) for handler in existing_logger.handlers
        )
    finally:
        existing_logger.handlers[:] = previous_handlers
        existing_logger.filters[:] = previous_filters


def test_plugin_log_level_is_persisted_atomically(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Ensure a plugin log-level update atomically replaces its config file.

    Args:
        tmp_path: Temporary directory for the persisted configuration.
        monkeypatch: Pytest fixture used to isolate LogManager class state.
    """
    config_path = tmp_path / "plugin_log_levels.json"
    monkeypatch.setattr(
        LogManager,
        "_plugin_log_levels_path",
        MagicMock(return_value=config_path),
    )
    monkeypatch.setattr(LogManager, "_plugin_level_overrides", {})
    monkeypatch.setattr(LogManager, "_plugin_logger_names", set())

    LogManager.set_plugin_log_level("atomic_plugin", "warning")

    assert json.loads(config_path.read_text(encoding="utf-8")) == {
        "atomic_plugin": "WARNING"
    }
    assert LogManager._plugin_level_overrides == {"atomic_plugin": "WARNING"}
    assert not list(tmp_path.glob("*.tmp"))


def test_plugin_log_level_write_failure_preserves_previous_state(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Ensure a failed atomic replace preserves disk and memory state.

    Args:
        tmp_path: Temporary directory for the persisted configuration.
        monkeypatch: Pytest fixture used to isolate LogManager class state.
    """
    config_path = tmp_path / "plugin_log_levels.json"
    config_path.write_text('{"existing_plugin": "INFO"}', encoding="utf-8")
    previous_overrides = {"existing_plugin": "INFO"}
    monkeypatch.setattr(
        LogManager,
        "_plugin_log_levels_path",
        MagicMock(return_value=config_path),
    )
    monkeypatch.setattr(
        LogManager,
        "_plugin_level_overrides",
        previous_overrides,
    )
    monkeypatch.setattr(LogManager, "_plugin_logger_names", set())

    with (
        patch.object(Path, "replace", side_effect=OSError("replace failed")),
        pytest.raises(OSError, match="replace failed"),
    ):
        LogManager.set_plugin_log_level("new_plugin", "ERROR")

    assert json.loads(config_path.read_text(encoding="utf-8")) == previous_overrides
    assert LogManager._plugin_level_overrides is previous_overrides
    assert not list(tmp_path.glob("*.tmp"))


def test_log_queue_handler_handles_record_with_trace_id_without_span_id() -> None:
    """Ensure LogQueueHandler does not fail when trace_id is set without span_id."""
    broker = LogBroker()
    handler = LogQueueHandler(broker)
    handler.setFormatter(logging.Formatter("%(message)s"))

    record = logging.LogRecord(
        name="astrbot.test",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg="Record with trace_id only",
        args=(),
        exc_info=None,
    )
    record.trace_id = "1234567890abcdef1234567890abcdef"

    handler.emit(record)

    entry = broker.log_cache[-1]
    assert entry["trace_id"] == "1234567890abcdef1234567890abcdef"
    assert entry["span_id"] is None
    assert entry["trace_flags"] == 1


def test_debug_level_enables_noisy_logger_debug_and_reconfigure_restores(
    isolated_logger_state: None,
) -> None:
    """Enable noisy debug output only while configured at DEBUG."""
    global_logger = logging.getLogger("astrbot.debug_noisy_regression")
    LogManager.configure_logger(global_logger, {"log_level": "DEBUG"})

    for name in LogManager._NOISY_LOGGER_LEVELS:
        assert logging.getLogger(name).getEffectiveLevel() == logging.DEBUG

    LogManager.GetLogger("debug_noisy_regression.direct")
    LogManager.get_plugin_logger("debug_noisy_regression")
    root_logger = logging.getLogger()
    assert root_logger.getEffectiveLevel() == logging.DEBUG
    for name in LogManager._NOISY_LOGGER_LEVELS:
        assert logging.getLogger(name).getEffectiveLevel() == logging.DEBUG

    handler = _RecordingHandler()
    root_logger.addHandler(handler)
    try:
        logging.getLogger("httpx").debug("httpx debug probe")
        logging.getLogger("httpcore").debug("httpcore debug probe")
        logging.getLogger("debug_noisy_regression.library").debug("library debug probe")
        assert [(record.name, record.getMessage()) for record in handler.records] == [
            ("httpx", "httpx debug probe"),
            ("httpcore", "httpcore debug probe"),
            ("debug_noisy_regression.library", "library debug probe"),
        ]
        handler.records.clear()

        LogManager.configure_logger(global_logger, {"log_level": "WARNING"})
        LogManager.GetLogger("debug_noisy_regression.after_warning")
        LogManager.get_plugin_logger("debug_noisy_regression_after_warning")
        assert root_logger.getEffectiveLevel() == logging.WARNING
        for name in LogManager._NOISY_LOGGER_LEVELS:
            noisy_logger = logging.getLogger(name)
            assert noisy_logger.getEffectiveLevel() == logging.WARNING
            assert not noisy_logger.isEnabledFor(logging.DEBUG)

        logging.getLogger("httpx").debug("filtered httpx debug probe")
        logging.getLogger("debug_noisy_regression.library").debug("filtered library")
        logging.getLogger("httpcore").warning("httpcore warning probe")
        assert [(record.name, record.getMessage()) for record in handler.records] == [
            ("httpcore", "httpcore warning probe")
        ]
    finally:
        root_logger.removeHandler(handler)


def test_numeric_debug_level_enables_noisy_debug_output(
    isolated_logger_state: None,
) -> None:
    """Accept a numeric DEBUG level in the loaded configuration."""
    global_logger = logging.getLogger("astrbot.numeric_debug_regression")
    LogManager.configure_logger(global_logger, {"log_level": logging.DEBUG})

    LogManager.GetLogger("numeric_debug_regression.direct")
    assert logging.getLogger().getEffectiveLevel() == logging.DEBUG
    for name in LogManager._NOISY_LOGGER_LEVELS:
        noisy_logger = logging.getLogger(name)
        assert noisy_logger.getEffectiveLevel() == logging.DEBUG
        assert noisy_logger.isEnabledFor(logging.DEBUG)


@pytest.mark.parametrize("level", ["INFO", "WARNING", "ERROR", "CRITICAL"])
def test_non_debug_levels_keep_noisy_loggers_at_warning(
    isolated_logger_state: None,
    level: str,
) -> None:
    """Keep noisy debug suppressed for every non-DEBUG configuration."""
    expected_level = logging.getLevelName(level)
    global_logger = logging.getLogger(f"astrbot.non_debug_{level.lower()}")
    LogManager.configure_logger(global_logger, {"log_level": level})

    LogManager.GetLogger(f"non_debug_{level.lower()}.direct")
    LogManager.get_plugin_logger(f"non_debug_{level.lower()}")
    root_logger = logging.getLogger()
    assert root_logger.getEffectiveLevel() == expected_level
    for name in LogManager._NOISY_LOGGER_LEVELS:
        noisy_logger = logging.getLogger(name)
        assert noisy_logger.getEffectiveLevel() == logging.WARNING
        assert not noisy_logger.isEnabledFor(logging.DEBUG)
