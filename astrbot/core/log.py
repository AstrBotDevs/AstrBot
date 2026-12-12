"""日志系统，统一将标准 logging 输出转发到 loguru。"""

import asyncio
import json
import logging
import os
import sys
import tempfile
import threading
import time
from asyncio import Queue
from collections import deque
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from loguru import logger as _raw_loguru_logger
from opentelemetry.trace import format_span_id, format_trace_id, get_current_span

from astrbot.core.config.default import VERSION
from astrbot.core.utils.astrbot_path import (
    get_astrbot_config_path,
    get_astrbot_data_path,
)
from astrbot.core.utils.console_sink import BoundedConsoleSink
from astrbot.core.utils.telemetry import (
    bounded_attributes,
    bounded_text,
)

CACHED_SIZE = 500

PLUGIN_LOGGER_PREFIX = "astrbot.plugin."
"""Prefix of per-plugin logger names; full name is ``astrbot.plugin.<plugin_name>``."""

PLUGIN_PATH_MARKERS = ("data/plugins/", "astrbot/builtin_stars/")
"""Path segments (POSIX form) of the plugin store and the built-in plugins."""

PLUGIN_LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")
"""Allowed per-plugin log levels."""


@dataclass
class LogContext:
    """Platform metadata attached to logs emitted inside an async operation.

    Attributes:
        platform_id: Unique configured platform instance ID.
        platform_type: Platform adapter type, such as ``telegram``.
        active: Whether copied async contexts may still use this metadata.
    """

    platform_id: str | None
    platform_type: str | None
    active: bool = True


_log_context: ContextVar[LogContext | None] = ContextVar(
    "astrbot_log_context",
    default=None,
)


@contextmanager
def log_context(
    platform_id: str | None,
    platform_type: str | None,
) -> Iterator[None]:
    """Bind platform metadata to logs in the current execution context.

    Copied contexts share the same mutable object. Marking it inactive on exit
    prevents detached tasks from retaining stale event platform metadata.

    Args:
        platform_id: Unique configured platform instance ID.
        platform_type: Platform adapter type.

    Yields:
        Control while the platform metadata is active.
    """
    context = LogContext(platform_id=platform_id, platform_type=platform_type)
    token = _log_context.set(context)
    try:
        yield
    finally:
        context.active = False
        _log_context.reset(token)


if TYPE_CHECKING:
    from loguru import Record


class _RecordEnricherFilter(logging.Filter):
    """为 logging.LogRecord 注入 AstrBot 日志字段。"""

    def filter(self, record: logging.LogRecord) -> bool:
        if record.name.startswith(PLUGIN_LOGGER_PREFIX):
            # Records from a per-plugin logger are tagged with the plugin name.
            plugin_name = record.name[len(PLUGIN_LOGGER_PREFIX) :]
            record.plugin_tag = f"[{plugin_name}]"
            record.source = "plugin"
            record.plugin_name = plugin_name
        else:
            # Core code can log on behalf of a plugin (the plugin loader reports
            # load failures), in which case it stamps the plugin name on the
            # record. Other records are attributed to a plugin by their source
            # file. Both have to yield the same identifier: the Dashboard log
            # page builds its plugin filter from the distinct ``plugin_name``
            # values of the retained records.
            stamped_plugin_name = getattr(record, "plugin_name", None)
            plugin_name = stamped_plugin_name or _plugin_name_from_path(record.pathname)
            if plugin_name:
                plugin_name = _plugin_name_aliases.get(plugin_name, plugin_name)
            if not plugin_name:
                record.plugin_tag = "[Core]"
            elif stamped_plugin_name:
                record.plugin_tag = f"[{plugin_name}]"
            else:
                record.plugin_tag = "[Plug]"
            record.source = "plugin" if plugin_name else "core"
            record.plugin_name = plugin_name
        record.short_levelname = _get_short_level_name(record.levelname)
        record.astrbot_version_tag = (
            f" [v{VERSION}]" if record.levelno >= logging.WARNING else ""
        )
        record.source_file = _build_source_file(record.pathname)
        record.source_line = record.lineno
        record.is_trace = record.name == "astrbot.trace"
        record.category = getattr(record, "category", None) or "system"
        context = _log_context.get()
        context_is_active = context is not None and context.active
        record.platform_id = getattr(record, "platform_id", None) or (
            context.platform_id if context_is_active else None
        )
        record.platform_type = getattr(record, "platform_type", None) or (
            context.platform_type if context_is_active else None
        )
        span = get_current_span()
        # Copied task contexts can still reference a span after its execution ends.
        if span.is_recording():
            trace_context = span.get_span_context()
            record.trace_id = format_trace_id(trace_context.trace_id)
            record.span_id = format_span_id(trace_context.span_id)
        return True


class _QueueAnsiColorFilter(logging.Filter):
    """Attach ANSI color prefix for WebUI console rendering."""

    _LEVEL_COLOR = {
        "DEBUG": "\u001b[1;34m",
        "INFO": "\u001b[1;36m",
        "WARNING": "\u001b[1;33m",
        "ERROR": "\u001b[31m",
        "CRITICAL": "\u001b[1;31m",
    }

    def filter(self, record: logging.LogRecord) -> bool:
        record.ansi_prefix = self._LEVEL_COLOR.get(record.levelname, "\u001b[0m")
        record.ansi_reset = "\u001b[0m"
        return True


_plugin_name_aliases: dict[str, str] = {}
"""Plugin directory names mapped to the name their records are attributed to.

A plugin directory does not have to match the name in the plugin's metadata, so
the loader registers the mapping once a plugin loads. Records emitted through
the plugin's dedicated logger and records whose source file is inside the plugin
directory then share a single identifier in the Dashboard log filter. The entry
is dropped again when the plugin is unloaded or removed.
"""


def _plugin_name_from_path(pathname: str | None) -> str | None:
    """Return the plugin directory that contains a log record's source file.

    Paths are compared with POSIX separators so plugin attribution works on
    every platform, not only on systems whose paths use ``/``.

    Args:
        pathname: Source file path of the log record.

    Returns:
        The plugin directory name, or None if the file is not part of a plugin.
        The directory name is the plugin identifier for a plugin that never
        loaded; loaded plugins are resolved through ``_plugin_name_aliases``.
    """
    if not pathname:
        return None
    norm_path = os.path.normpath(pathname).replace("\\", "/")
    for marker in PLUGIN_PATH_MARKERS:
        index = norm_path.find(marker)
        if index < 0:
            continue
        plugin_name = norm_path[index + len(marker) :].split("/", 1)[0]
        if plugin_name:
            return plugin_name
    return None


_SHORT_LEVEL_NAMES = {
    "DEBUG": "DBUG",
    "INFO": "INFO",
    "WARNING": "WARN",
    "ERROR": "ERRO",
    "CRITICAL": "CRIT",
}


def _get_short_level_name(level_name: str) -> str:
    return _SHORT_LEVEL_NAMES.get(level_name, level_name[:4].upper())


def _build_source_file(pathname: str | None) -> str:
    if not pathname:
        return "unknown"
    dirname = os.path.dirname(pathname)
    return (
        os.path.basename(dirname) + "." + os.path.basename(pathname).replace(".py", "")
    )


def _patch_record(record: "Record") -> None:
    extra = record["extra"]
    extra.setdefault("plugin_tag", "[Core]")
    extra.setdefault("short_levelname", _get_short_level_name(record["level"].name))
    level_no = record["level"].no
    extra.setdefault("astrbot_version_tag", f" [v{VERSION}]" if level_no >= 30 else "")
    extra.setdefault("source_file", _build_source_file(record["file"].path))
    extra.setdefault("source_line", record["line"])
    extra.setdefault("is_trace", False)
    extra.setdefault("category", "system")
    extra.setdefault("source", "core")
    extra.setdefault("plugin_name", None)
    extra.setdefault("platform_id", None)
    extra.setdefault("platform_type", None)
    extra.setdefault(
        "trace_tag",
        (
            f" [trace_id={extra['trace_id']} span_id={extra.get('span_id', '')}]"
            if extra.get("trace_id")
            else ""
        ),
    )


_loguru = _raw_loguru_logger.patch(_patch_record)


class _LoguruInterceptHandler(logging.Handler):
    """将 logging 记录转发到 loguru。"""

    def emit(self, record: logging.LogRecord) -> None:
        try:
            level: str | int = _loguru.level(record.levelname).name
        except ValueError:
            level = record.levelno

        payload = {
            "plugin_tag": getattr(record, "plugin_tag", "[Core]"),
            "short_levelname": getattr(
                record,
                "short_levelname",
                _get_short_level_name(record.levelname),
            ),
            "astrbot_version_tag": getattr(record, "astrbot_version_tag", ""),
            "source_file": getattr(
                record, "source_file", _build_source_file(record.pathname)
            ),
            "source_line": getattr(record, "source_line", record.lineno),
            "is_trace": getattr(record, "is_trace", record.name == "astrbot.trace"),
            "category": getattr(record, "category", None) or "system",
            "source": getattr(record, "source", "core"),
            "plugin_name": getattr(record, "plugin_name", None),
            "platform_id": getattr(record, "platform_id", None),
            "platform_type": getattr(record, "platform_type", None),
            "trace_id": getattr(record, "trace_id", None),
            "span_id": getattr(record, "span_id", None),
        }

        _loguru.bind(**payload).opt(exception=record.exc_info).log(
            level,
            record.getMessage(),
        )


class LogBroker:
    """日志代理类，用于缓存和分发日志消息。"""

    def __init__(self) -> None:
        self.log_cache = deque(maxlen=CACHED_SIZE)
        self.subscribers: list[Queue] = []
        self._subscriber_lock = threading.Lock()
        self._subscriber_loops: dict[Queue, asyncio.AbstractEventLoop | None] = {}
        self._pending_callbacks: dict[Queue, int] = {}

    def register(self) -> Queue:
        q = Queue(maxsize=CACHED_SIZE + 10)
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = None
        with self._subscriber_lock:
            self.subscribers.append(q)
            self._subscriber_loops[q] = loop
            self._pending_callbacks[q] = 0
        return q

    def unregister(self, q: Queue) -> None:
        with self._subscriber_lock:
            self.subscribers.remove(q)
            self._subscriber_loops.pop(q, None)
            self._pending_callbacks.pop(q, None)

    def publish(self, log_entry: dict) -> None:
        if log_entry.get("type") != "trace":
            self.log_cache.append(log_entry)
        try:
            current_loop = asyncio.get_running_loop()
        except RuntimeError:
            current_loop = None
        for q in tuple(self.subscribers):
            owner = self._subscriber_loops.get(q)
            if owner is None or owner is current_loop:
                try:
                    q.put_nowait(log_entry)
                except asyncio.QueueFull:
                    pass
                continue
            # Reserve space before scheduling: queued callbacks must also be
            # bounded when a background writer reports errors to a slow loop.
            with self._subscriber_lock:
                if (
                    q not in self._pending_callbacks
                    or q.qsize() + self._pending_callbacks[q] >= q.maxsize
                    or owner.is_closed()
                ):
                    continue
                self._pending_callbacks[q] += 1

            def enqueue(queue=q, entry=log_entry):
                with self._subscriber_lock:
                    if queue not in self._pending_callbacks:
                        return
                    self._pending_callbacks[queue] -= 1
                try:
                    queue.put_nowait(entry)
                except asyncio.QueueFull:
                    pass

            try:
                owner.call_soon_threadsafe(enqueue)
            except RuntimeError:
                with self._subscriber_lock:
                    if q in self._pending_callbacks:
                        self._pending_callbacks[q] -= 1


class LogQueueHandler(logging.Handler):
    """日志处理器，用于将日志消息发送到 LogBroker。"""

    def __init__(self, log_broker: LogBroker) -> None:
        super().__init__()
        self.log_broker = log_broker

    def emit(self, record: logging.LogRecord) -> None:
        log_entry = self.format(record)
        self.log_broker.publish(
            {
                "level": record.levelname,
                "time": time.time(),
                "data": bounded_text(log_entry),
                "timestamp": str(int(record.created * 10**9)),
                "observed_timestamp": str(time.time_ns()),
                "severity_text": record.levelname,
                "severity_number": {10: 5, 20: 9, 30: 13, 40: 17, 50: 21}.get(
                    record.levelno, 0
                ),
                "body": bounded_text(record.getMessage()),
                **(
                    {
                        "trace_id": record.trace_id,
                        "span_id": getattr(record, "span_id", None),
                        "trace_flags": 1,
                    }
                    if getattr(record, "trace_id", None)
                    else {}
                ),
                "attributes": bounded_attributes(
                    {
                        "astrbot.category": getattr(record, "category", None)
                        or "system",
                        "astrbot.source": getattr(record, "source", "core"),
                        "astrbot.plugin_name": getattr(record, "plugin_name", None),
                        "astrbot.platform_id": getattr(record, "platform_id", None),
                        "astrbot.platform_type": getattr(record, "platform_type", None),
                        "code.file.path": record.pathname,
                        "code.line.number": record.lineno,
                    }
                ),
                "resource": {
                    "attributes": {
                        "service.name": "astrbot",
                        "service.version": VERSION,
                    }
                },
                "instrumentation_scope": {"name": record.name},
                "category": getattr(record, "category", None) or "system",
                "source": getattr(record, "source", "core"),
                "plugin_name": getattr(record, "plugin_name", None),
                "platform_id": getattr(record, "platform_id", None),
                "platform_type": getattr(record, "platform_type", None),
            },
        )


class LogManager:
    _LOGGER_HANDLER_FLAG = "_astrbot_loguru_handler"
    _ENRICH_FILTER_FLAG = "_astrbot_enrich_filter"

    _configured = False
    _console_sink_id: int | None = None
    _console_output: BoundedConsoleSink | None = None
    _file_sink_id: int | None = None
    _plugin_logger_names: set[str] = set()
    _plugin_level_overrides: dict[str, str] | None = None
    _log_broker: "LogBroker | None" = None
    _NOISY_LOGGER_LEVELS: dict[str, int] = {
        "aiosqlite": logging.WARNING,
        "filelock": logging.WARNING,
        "asyncio": logging.WARNING,
        "tzlocal": logging.WARNING,
        "apscheduler": logging.WARNING,
        "httpx": logging.WARNING,
        "httpcore": logging.WARNING,
    }

    @classmethod
    def _default_log_path(cls) -> str:
        return os.path.join(get_astrbot_data_path(), "logs", "astrbot.log")

    @classmethod
    def _resolve_log_path(cls, configured_path: str | None) -> str:
        if not configured_path:
            return cls._default_log_path()
        if os.path.isabs(configured_path):
            return configured_path
        return os.path.join(get_astrbot_data_path(), configured_path)

    @classmethod
    def _setup_loguru(cls) -> None:
        if cls._configured:
            return

        _loguru.remove()
        if cls._console_output is None:
            cls._console_output = BoundedConsoleSink(sys.stdout)
        cls._console_sink_id = _loguru.add(
            cls._console_output,
            level="DEBUG",
            colorize=cls._console_output.isatty(),
            filter=lambda record: not record["extra"].get("is_trace", False),
            format=(
                "<green>[{time:YYYY-MM-DD HH:mm:ss.SSS}]</green> {extra[plugin_tag]} "
                "<level>[{extra[short_levelname]}]</level>{extra[astrbot_version_tag]} "
                "[{extra[source_file]}:{extra[source_line]}]: <level>{message}</level>"
            ),
        )
        cls._configured = True

    @classmethod
    def get_console_status(cls) -> dict | None:
        """Read console counters for diagnostics without logging to the console.

        Returns:
            Current console status, or None before console setup.
        """
        if cls._console_output is None:
            return None
        return cls._console_output.get_status()

    @classmethod
    def _setup_root_bridge(cls) -> None:
        root_logger = logging.getLogger()

        has_handler = any(
            getattr(handler, cls._LOGGER_HANDLER_FLAG, False)
            for handler in root_logger.handlers
        )
        if not has_handler:
            handler = _LoguruInterceptHandler()
            setattr(handler, cls._LOGGER_HANDLER_FLAG, True)
            root_logger.addHandler(handler)
        root_logger.setLevel(logging.DEBUG)
        for name, level in cls._NOISY_LOGGER_LEVELS.items():
            logging.getLogger(name).setLevel(level)

    @classmethod
    def _ensure_logger_enricher_filter(cls, logger: logging.Logger) -> None:
        has_filter = any(
            getattr(existing_filter, cls._ENRICH_FILTER_FLAG, False)
            for existing_filter in logger.filters
        )
        if not has_filter:
            enrich_filter = _RecordEnricherFilter()
            setattr(enrich_filter, cls._ENRICH_FILTER_FLAG, True)
            logger.addFilter(enrich_filter)

    @classmethod
    def _ensure_logger_intercept_handler(cls, logger: logging.Logger) -> None:
        has_handler = any(
            getattr(handler, cls._LOGGER_HANDLER_FLAG, False)
            for handler in logger.handlers
        )
        if not has_handler:
            handler = _LoguruInterceptHandler()
            setattr(handler, cls._LOGGER_HANDLER_FLAG, True)
            logger.addHandler(handler)

    @classmethod
    def GetLogger(cls, log_name: str = "default") -> logging.Logger:
        cls._setup_loguru()
        cls._setup_root_bridge()

        logger = logging.getLogger(log_name)
        cls._ensure_logger_enricher_filter(logger)
        cls._ensure_logger_intercept_handler(logger)
        logger.setLevel(logging.DEBUG)
        logger.propagate = False
        return logger

    @classmethod
    def _plugin_log_levels_path(cls) -> Path:
        return Path(get_astrbot_config_path()) / "plugin_log_levels.json"

    @classmethod
    def _load_plugin_level_overrides(cls) -> dict[str, str]:
        """Lazily load persisted per-plugin log level overrides from disk."""
        if cls._plugin_level_overrides is None:
            cls._plugin_level_overrides = {}
            try:
                with cls._plugin_log_levels_path().open(encoding="utf-8") as f:
                    data = json.load(f)
                if isinstance(data, dict):
                    cls._plugin_level_overrides = {
                        str(name): str(level).upper()
                        for name, level in data.items()
                        if str(level).upper() in PLUGIN_LOG_LEVELS
                    }
            except (OSError, ValueError):
                pass
        return cls._plugin_level_overrides

    @classmethod
    def get_plugin_log_level(cls, plugin_name: str) -> str | None:
        """Get the log level override of a plugin.

        Args:
            plugin_name: The plugin name.

        Returns:
            The configured level name, or None if the plugin follows the global level.
        """
        return cls._load_plugin_level_overrides().get(plugin_name)

    @classmethod
    def set_plugin_log_level(cls, plugin_name: str, level: str | None) -> None:
        """Persist and apply a per-plugin log level override.

        Args:
            plugin_name: The plugin name.
            level: The level name to apply, or None to follow the global level.

        Raises:
            ValueError: If the level name is not valid.
        """
        overrides = dict(cls._load_plugin_level_overrides())
        if level is None:
            overrides.pop(plugin_name, None)
        else:
            level = level.upper()
            if level not in PLUGIN_LOG_LEVELS:
                raise ValueError(f"Invalid log level: {level}")
            overrides[plugin_name] = level

        config_path = cls._plugin_log_levels_path()
        config_path.parent.mkdir(parents=True, exist_ok=True)
        temp_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                "w",
                encoding="utf-8",
                dir=config_path.parent,
                prefix=f".{config_path.name}.",
                suffix=".tmp",
                delete=False,
            ) as f:
                temp_path = Path(f.name)
                json.dump(overrides, f, indent=2)
                f.flush()
                os.fsync(f.fileno())
            temp_path.replace(config_path)
        except Exception:
            if temp_path is not None:
                temp_path.unlink(missing_ok=True)
            raise

        cls._plugin_level_overrides = overrides

        if plugin_name in cls._plugin_logger_names:
            logging.getLogger(f"{PLUGIN_LOGGER_PREFIX}{plugin_name}").setLevel(
                cls._effective_plugin_log_level(plugin_name)
            )

    @classmethod
    def _effective_plugin_log_level(cls, plugin_name: str) -> int:
        override = cls.get_plugin_log_level(plugin_name)
        if override:
            return logging.getLevelName(override)
        base_level = logging.getLogger("astrbot").level
        return base_level if base_level > 0 else logging.INFO

    @classmethod
    def register_plugin_name_alias(
        cls,
        dir_name: str | None,
        plugin_name: str | None,
    ) -> None:
        """Attribute a plugin directory to the plugin name used by its logger.

        Args:
            dir_name: Directory name of the plugin inside the plugin store.
            plugin_name: Plugin name from the plugin metadata; ignored when
                empty, in which case the directory name stays the identifier.
        """
        if dir_name and plugin_name:
            _plugin_name_aliases[dir_name] = plugin_name

    @classmethod
    def forget_plugin_name_alias(cls, dir_name: str | None) -> None:
        """Stop attributing a plugin directory to its previous plugin name.

        The alias only describes the plugin that currently occupies the
        directory. It is dropped when that plugin is unloaded or removed, so a
        different plugin installed into the same directory is not attributed to
        the previous plugin's name.

        Args:
            dir_name: Directory name of the plugin inside the plugin store;
                ignored when empty.
        """
        if dir_name:
            _plugin_name_aliases.pop(dir_name, None)

    @classmethod
    def get_plugin_logger(cls, plugin_name: str) -> logging.Logger:
        """Get or create the dedicated logger for a plugin.

        The logger is isolated from the global ``astrbot`` logger so its level
        can be tuned independently. Its level defaults to the persisted
        per-plugin override, falling back to the current global level.

        Args:
            plugin_name: The plugin name.

        Returns:
            The plugin's dedicated logger.
        """
        plugin_logger = cls.GetLogger(f"{PLUGIN_LOGGER_PREFIX}{plugin_name}")
        if plugin_name not in cls._plugin_logger_names:
            cls._plugin_logger_names.add(plugin_name)
            if cls._log_broker is not None:
                cls.set_queue_handler(plugin_logger, cls._log_broker)
        # GetLogger() resets the level to DEBUG, so re-apply the effective level.
        plugin_logger.setLevel(cls._effective_plugin_log_level(plugin_name))
        return plugin_logger

    @classmethod
    def set_queue_handler(cls, logger: logging.Logger, log_broker: LogBroker) -> None:
        cls._log_broker = log_broker

        targets = [logger]
        if logger.name == "astrbot":
            targets.extend(
                logging.getLogger(f"{PLUGIN_LOGGER_PREFIX}{name}")
                for name in cls._plugin_logger_names
            )
            # Both application entry points initialize the core logger here.
            # Include Hypercorn so its records reach the dashboard broker too.
            targets.append(cls.GetLogger("hypercorn.error"))
        for target in targets:
            cls._ensure_logger_enricher_filter(target)

            if any(isinstance(handler, LogQueueHandler) for handler in target.handlers):
                continue

            handler = LogQueueHandler(log_broker)
            handler.setLevel(logging.DEBUG)
            handler.addFilter(_QueueAnsiColorFilter())
            handler.setFormatter(
                logging.Formatter(
                    "%(ansi_prefix)s[%(asctime)s.%(msecs)03d] %(plugin_tag)s [%(short_levelname)s]%(astrbot_version_tag)s "
                    "[%(source_file)s:%(source_line)d]: %(message)s%(ansi_reset)s",
                    datefmt="%Y-%m-%d %H:%M:%S",
                ),
            )
            target.addHandler(handler)

    @classmethod
    def _remove_sink(cls, sink_id: int | None) -> None:
        if sink_id is None:
            return
        try:
            _loguru.remove(sink_id)
        except ValueError:
            pass

    @classmethod
    def _add_file_sink(
        cls,
        *,
        file_path: str,
        level: int,
        max_mb: int | None,
        backup_count: int,
    ) -> int:
        os.makedirs(os.path.dirname(file_path) or ".", exist_ok=True)
        rotation = f"{max_mb} MB" if max_mb and max_mb > 0 else None
        retention = (
            backup_count if rotation and backup_count and backup_count > 0 else None
        )
        logging_level_name = logging.getLevelName(level)
        if isinstance(logging_level_name, int):
            logging_level_name = "INFO"
        return _loguru.add(
            file_path,
            level=logging_level_name,
            format=(
                "[{time:YYYY-MM-DD HH:mm:ss.SSS}] {extra[plugin_tag]} "
                "[{extra[short_levelname]}]{extra[astrbot_version_tag]} "
                "[{extra[source_file]}:{extra[source_line]}]{extra[trace_tag]}: {message}"
            ),
            encoding="utf-8",
            rotation=rotation,
            retention=retention,
            enqueue=True,
            filter=lambda record: not record["extra"].get("is_trace", False),
        )

    @classmethod
    def configure_logger(
        cls,
        logger: logging.Logger,
        config: dict | None,
        override_level: str | None = None,
    ) -> None:
        if not config:
            return

        level = override_level or config.get("log_level")
        if level:
            try:
                logger.setLevel(level)
            except Exception:
                logger.setLevel(logging.INFO)

            # Sync the console loguru sink and root logger to the configured
            try:
                configured_level = logging.getLevelName(logger.level)
                if isinstance(configured_level, str):
                    if cls._console_output is None:
                        cls._console_output = BoundedConsoleSink(sys.stdout)
                    new_sink_id = _loguru.add(
                        cls._console_output,
                        level=configured_level,
                        colorize=cls._console_output.isatty(),
                        filter=lambda record: (
                            not record["extra"].get("is_trace", False)
                        ),
                        format=(
                            "<green>[{time:HH:mm:ss.SSS}]</green> {extra[plugin_tag]} "
                            "<level>[{extra[short_levelname]}]</level>{extra[astrbot_version_tag]} "
                            "[{extra[source_file]}:{extra[source_line]}]: <level>{message}</level>"
                        ),
                    )
                    _loguru.remove(cls._console_sink_id)
                    cls._console_sink_id = new_sink_id
            except Exception:
                pass

            root_logger = logging.getLogger()
            root_logger.setLevel(logger.level)
            for name, level in cls._NOISY_LOGGER_LEVELS.items():
                logging.getLogger(name).setLevel(level)

            # Plugin loggers without an explicit override follow the global level.
            plugin_level = logger.level
            overrides = cls._load_plugin_level_overrides()
            for name in cls._plugin_logger_names:
                if name not in overrides:
                    logging.getLogger(f"{PLUGIN_LOGGER_PREFIX}{name}").setLevel(
                        plugin_level
                    )

        if "log_file" in config:
            file_conf = config.get("log_file") or {}
            enable_file = bool(file_conf.get("enable", False))
            file_path = file_conf.get("path")
            max_mb = file_conf.get("max_mb")
        else:
            enable_file = bool(config.get("log_file_enable", False))
            file_path = config.get("log_file_path")
            max_mb = config.get("log_file_max_mb")

        cls._remove_sink(cls._file_sink_id)
        cls._file_sink_id = None

        if not enable_file:
            return

        try:
            cls._file_sink_id = cls._add_file_sink(
                file_path=cls._resolve_log_path(file_path),
                level=logger.level,
                max_mb=max_mb,
                backup_count=3,
            )
        except Exception as e:
            logger.error(f"Failed to add file sink: {e}")
