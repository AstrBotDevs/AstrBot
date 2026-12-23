"""Shared WebSocket listener for externally spawned plugin Runners.

Local plugins are spawned by the Host and talk over stdio. External
plugins (another machine, a container, a future non-Python SDK) dial out
to this listener instead; a per-plugin bearer token presented during the
HTTP upgrade claims the connection for its configured plugin slot.
"""

from __future__ import annotations

import asyncio

from astrbot_plugin.runtime.transport import WebSocketTransport
from astrbot_plugin.runtime.ws_listener import WSPluginListener

from astrbot.core import logger


class ExternalRunnerListener:
    """Accept external Runner connections and route them by bearer token."""

    def __init__(self, host: str, port: int) -> None:
        """Configure the listener for one bind address."""
        self.host = host
        self.port = port
        self._claims: dict[str, asyncio.Queue[WebSocketTransport]] = {}
        self._listener = WSPluginListener(
            host,
            port,
            authenticate=self._authenticate,
            on_connection=self._on_connection,
            logger=logger,
        )
        self._bind_lock = asyncio.Lock()
        self._started = False

    async def start(self) -> None:
        """Share one bind operation across concurrently starting plugin slots."""
        async with self._bind_lock:
            if self._started:
                return
            await self._listener.start()
            self.port = self._listener.port
            self._started = True
            logger.info(f"SDK bridge external listener on {self.host}:{self.port}")

    async def stop(self) -> None:
        """Close the listener and drop every pending claim."""
        self._claims.clear()
        async with self._bind_lock:
            await self._listener.close()
            self._started = False

    def register(self, token: str) -> asyncio.Queue[WebSocketTransport]:
        """Register one plugin slot and return its connection claim queue.

        Raises:
            ValueError: Another slot already uses this token.
        """
        if token in self._claims:
            raise ValueError("duplicate external runner token")
        queue: asyncio.Queue[WebSocketTransport] = asyncio.Queue()
        self._claims[token] = queue
        return queue

    @property
    def empty(self) -> bool:
        """Whether the last installation released this listener."""
        return not self._claims

    async def unregister(self, token: str) -> None:
        """Revoke a slot and close connections its supervisor never claimed.

        Args:
            token: Bearer token of the plugin being stopped.
        """
        queue = self._claims.pop(token, None)
        if queue is not None and not queue.empty():
            await asyncio.gather(
                *(queue.get_nowait().close() for _ in range(queue.qsize()))
            )

    def _authenticate(self, token: str | None) -> bool:
        return token is not None and token in self._claims

    async def _on_connection(
        self,
        transport: WebSocketTransport,
        token: str,
    ) -> None:
        queue = self._claims.get(token)
        if queue is None:
            # The slot was unregistered between upgrade and handler start.
            return
        await queue.put(transport)
        await transport.wait_closed()
