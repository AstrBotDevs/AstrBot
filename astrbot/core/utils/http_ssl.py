import asyncio
import logging
import ssl
import threading
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from typing import Any
from weakref import WeakKeyDictionary

import aiohttp

from astrbot.utils.http_ssl_common import (
    build_ssl_context_with_certifi as _build_ssl_context,
)

logger = logging.getLogger("astrbot")

_SHARED_TLS_CONTEXT: ssl.SSLContext | None = None
_SHARED_TLS_CONTEXT_LOCK = threading.Lock()
_DEFAULT_CLIENT_SESSION = aiohttp.ClientSession
_SHARED_HTTP_SESSIONS: WeakKeyDictionary[
    asyncio.AbstractEventLoop, aiohttp.ClientSession
] = WeakKeyDictionary()


def build_ssl_context_with_certifi() -> ssl.SSLContext:
    """Build an SSL context from system trust store and add certifi CAs."""
    global _SHARED_TLS_CONTEXT

    if _SHARED_TLS_CONTEXT is not None:
        return _SHARED_TLS_CONTEXT

    with _SHARED_TLS_CONTEXT_LOCK:
        if _SHARED_TLS_CONTEXT is not None:
            return _SHARED_TLS_CONTEXT

        _SHARED_TLS_CONTEXT = _build_ssl_context(log_obj=logger)
        return _SHARED_TLS_CONTEXT


def build_tls_connector() -> aiohttp.TCPConnector:
    return aiohttp.TCPConnector(ssl=build_ssl_context_with_certifi())


@asynccontextmanager
async def shared_tls_session(
    *,
    client_session_cls: Any = _DEFAULT_CLIENT_SESSION,
    connector_factory: Callable[[], Any] = build_tls_connector,
) -> AsyncIterator[aiohttp.ClientSession]:
    """Yield a per-event-loop pooled ClientSession backed by the shared TLS context.

    Falls back to a scoped session when ``client_session_cls`` is monkeypatched in
    tests so fake session doubles remain isolated per call.

    Args:
        client_session_cls: Session constructor, overridable for monkeypatched callers.
        connector_factory: Factory used when creating a new connector.

    Yields:
        Active ``aiohttp.ClientSession`` bound to the running event loop.
    """
    if client_session_cls is not _DEFAULT_CLIENT_SESSION:
        async with client_session_cls(
            trust_env=True,
            connector=connector_factory(),
        ) as temp_session:
            yield temp_session
        return

    loop = asyncio.get_running_loop()
    session = _SHARED_HTTP_SESSIONS.get(loop)
    if session is None or session.closed:
        session = aiohttp.ClientSession(
            trust_env=True,
            connector=build_tls_connector(),
        )
        _SHARED_HTTP_SESSIONS[loop] = session
    yield session
