"""Regression tests for dashboard server console logging."""

import asyncio
import io
import logging
import sys
import threading
import time
from types import SimpleNamespace

from astrbot.core.platform.webhook_server import FastAPIWebhookServer
from astrbot.dashboard.server import AstrBotDashboard
from hypercorn.logging import Logger as HypercornLogger


def test_hypercorn_error_log_does_not_block_event_loop(monkeypatch):
    """Keep Hypercorn's startup log off a synchronously blocked stderr."""
    entered = threading.Event()
    release = threading.Event()

    class BlockedStream(io.StringIO):
        def write(self, text):
            entered.set()
            release.wait(5)
            return super().write(text)

    config = {
        "dashboard": {
            "enable": True,
            "host": "127.0.0.1",
            "port": 6185,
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
    monkeypatch.setattr(sys, "stderr", BlockedStream())

    captured = {}

    def capture_serve(app, hypercorn_config, shutdown_trigger):
        captured["dashboard_config"] = hypercorn_config
        return None

    monkeypatch.setattr("astrbot.dashboard.server.serve", capture_serve)

    async def capture_webhook_serve(app, hypercorn_config, shutdown_trigger):
        captured["webhook_config"] = hypercorn_config

    monkeypatch.setattr(
        "astrbot.core.platform.webhook_server.serve", capture_webhook_serve
    )

    error_logger = logging.getLogger("hypercorn.error")
    previous = (
        list(error_logger.handlers),
        list(error_logger.filters),
        error_logger.level,
        error_logger.propagate,
    )
    failsafe = threading.Timer(2, release.set)
    failsafe.daemon = True
    failsafe.start()
    try:
        dashboard.run()
        dashboard_logger = HypercornLogger(captured["dashboard_config"])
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
        assert elapsed < 1, f"Hypercorn logging stalled the event loop for {elapsed:.3f}s"
    finally:
        failsafe.cancel()
        release.set()
        (
            error_logger.handlers,
            error_logger.filters,
            error_logger.level,
            error_logger.propagate,
        ) = previous
