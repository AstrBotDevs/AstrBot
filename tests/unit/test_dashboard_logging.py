"""Regression tests for dashboard server console logging."""

import asyncio
import io
import logging
import sys
import threading
import time
from types import SimpleNamespace

from hypercorn.logging import Logger as HypercornLogger

from astrbot.core import LogBroker, LogManager
from astrbot.core import logger as astrbot_logger
from astrbot.core.platform.webhook_server import FastAPIWebhookServer
from astrbot.dashboard.server import AstrBotDashboard


def _capture_dashboard_config(monkeypatch, *, disable_access_log=True):
    config = {
        "dashboard": {
            "enable": True,
            "host": "127.0.0.1",
            "port": 6185,
            "disable_access_log": disable_access_log,
        }
    }
    dashboard = object.__new__(AstrBotDashboard)
    dashboard.core_lifecycle = SimpleNamespace(astrbot_config=config)
    dashboard.config = config
    dashboard.data_path = None
    dashboard.asgi_app = object()
    monkeypatch.setattr(dashboard, "check_port_in_use", lambda port: False)
    monkeypatch.setattr(dashboard, "_build_dashboard_credentials_display", lambda: "")
    monkeypatch.setenv("DASHBOARD_HOST", "127.0.0.1")
    monkeypatch.setenv("DASHBOARD_PORT", "6185")
    monkeypatch.setenv("DASHBOARD_SSL_ENABLE", "false")

    captured = {}

    def capture_serve(app, hypercorn_config, shutdown_trigger):
        captured["config"] = hypercorn_config
        return None

    monkeypatch.setattr("astrbot.dashboard.server.serve", capture_serve)
    dashboard.run()
    return captured["config"]


def _logger_state(logger):
    return (
        list(logger.handlers),
        list(logger.filters),
        logger.level,
        logger.propagate,
    )


def _restore_logger(logger, state):
    (
        logger.handlers,
        logger.filters,
        logger.level,
        logger.propagate,
    ) = state


def test_hypercorn_error_log_does_not_block_event_loop(monkeypatch):
    """Route startup records to the broker without synchronously using stderr."""
    entered = threading.Event()
    release = threading.Event()

    class BlockedStream(io.StringIO):
        def write(self, text):
            entered.set()
            release.wait(5)
            return super().write(text)

    monkeypatch.setattr(sys, "stderr", BlockedStream())
    error_logger = logging.getLogger("hypercorn.error")
    previous = _logger_state(error_logger)
    # Other logging tests may leave a queue bound to their own broker.
    error_logger.handlers.clear()
    previous_core = _logger_state(astrbot_logger)
    previous_broker = LogManager._log_broker
    broker = LogBroker()
    LogManager.set_queue_handler(astrbot_logger, broker)

    async def capture_webhook_serve(app, hypercorn_config, shutdown_trigger):
        captured["webhook_config"] = hypercorn_config

    captured = {}
    monkeypatch.setattr(
        "astrbot.core.platform.webhook_server.serve", capture_webhook_serve
    )

    failsafe = threading.Timer(2, release.set)
    failsafe.daemon = True
    failsafe.start()
    try:
        dashboard_config = _capture_dashboard_config(monkeypatch)
        dashboard_logger = HypercornLogger(dashboard_config)
        webhook_server = FastAPIWebhookServer("logging-regression")
        asyncio.run(webhook_server.run_task(host="127.0.0.1", port=6190))
        webhook_logger = HypercornLogger(captured["webhook_config"])

        async def emit_and_yield():
            started = time.monotonic()
            await dashboard_logger.info("Running on http://127.0.0.1:6185")
            await webhook_logger.info("Running on http://127.0.0.1:6190")
            await asyncio.sleep(0)
            return time.monotonic() - started

        elapsed = asyncio.run(asyncio.wait_for(emit_and_yield(), timeout=3))
        assert elapsed < 1, (
            f"Hypercorn logging stalled the event loop for {elapsed:.3f}s"
        )
        startup_messages = [
            entry["body"]
            for entry in broker.log_cache
            if entry["body"].startswith("Running on ")
        ]
        assert startup_messages == [
            "Running on http://127.0.0.1:6185",
            "Running on http://127.0.0.1:6190",
        ]
        assert not entered.is_set(), "Hypercorn synchronously wrote to blocked stderr"
    finally:
        failsafe.cancel()
        release.set()
        _restore_logger(error_logger, previous)
        _restore_logger(astrbot_logger, previous_core)
        LogManager._log_broker = previous_broker


def test_hypercorn_access_log_excludes_request_target(monkeypatch):
    """Keep path tokens and query credentials out of persistent access logs."""
    access_logger = logging.getLogger("hypercorn.access")
    previous = _logger_state(access_logger)
    messages = []

    class CaptureHandler(logging.Handler):
        def emit(self, record):
            messages.append(record.getMessage())

    try:
        config = _capture_dashboard_config(monkeypatch, disable_access_log=False)
        config.accesslog.addHandler(CaptureHandler())
        request = {
            "type": "http",
            "method": "GET",
            "path": "/api/file/path-token",
            "query_string": b"api_key=query-secret",
            "headers": [],
            "http_version": "1.1",
            "scheme": "http",
            "client": ("127.0.0.1", 12345),
        }
        response = {"status": 200, "headers": []}

        asyncio.run(HypercornLogger(config).access(request, response, 0.001))

        assert len(messages) == 1
        assert "GET" in messages[0]
        assert "200" in messages[0]
        assert "path-token" not in messages[0]
        assert "query-secret" not in messages[0]
        assert "/api/file" not in messages[0]
    finally:
        _restore_logger(access_logger, previous)
