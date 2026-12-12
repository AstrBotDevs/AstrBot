"""Network error handling utilities for providers."""

import re
import ssl
from typing import Any

import httpx

from astrbot import logger
from astrbot.utils.http_ssl_common import build_ssl_context_with_certifi

_SYSTEM_SSL_CTX = build_ssl_context_with_certifi()
_PROXY_URL_RE = re.compile(r"\b(?:https?|socks5h?|socks4a?)://[^\s,;]+", re.IGNORECASE)


def _redact_proxy_endpoints(message: str) -> str:
    """Replace URL-shaped proxy endpoints in an exception message."""
    return _PROXY_URL_RE.sub("<redacted>", message)


def is_connection_error(exc: BaseException) -> bool:
    """Check if an exception is a connection/network related error.

    Uses explicit exception type checking instead of brittle string matching.
    Handles httpx network errors, timeouts, and common Python network exceptions.

    Args:
        exc: The exception to check

    Returns:
        True if the exception is a connection/network error
    """
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        if isinstance(current, (httpx.RequestError, OSError)):
            return True
        seen.add(id(current))
        current = current.__cause__
    return False


def log_connection_failure(
    provider_label: str,
    error: Exception,
    proxy: str | None = None,
) -> None:
    """Log a connection failure with the configured proxy source.

    If proxy is not provided, will fall back to checking os.environ for
    http_proxy/https_proxy environment variables.

    The log names which configuration is present, not the address or the route
    the request took: an environment proxy may be bypassed by NO_PROXY.

    Args:
        provider_label: The provider name for log prefix (e.g., "OpenAI", "Gemini")
        error: The exception that occurred
        proxy: The proxy address if configured, or None/empty string
    """
    import os

    error_type = type(error).__name__

    env_proxy = any(
        os.environ.get(name, "").strip()
        for name in (
            "http_proxy",
            "https_proxy",
            "all_proxy",
            "HTTP_PROXY",
            "HTTPS_PROXY",
            "ALL_PROXY",
        )
    )

    if proxy:
        logger.error(
            f"[{provider_label}] Network connection failed ({error_type}). "
            f"A proxy is configured for this provider; "
            f"error: {_redact_proxy_endpoints(str(error))}"
        )
    elif env_proxy:
        logger.error(
            f"[{provider_label}] Network connection failed ({error_type}). "
            f"Environment proxy variables are set; "
            f"error: {_redact_proxy_endpoints(str(error))}"
        )
    else:
        logger.error(
            f"[{provider_label}] Network connection failed ({error_type}): {error}"
        )


def create_proxy_client(
    provider_label: str,
    proxy: str | None = None,
    headers: dict[str, str] | None = None,
    verify: ssl.SSLContext | str | bool | None = None,
    httpx_module: Any = httpx,
) -> httpx.AsyncClient:
    """Create an httpx AsyncClient with proxy configuration if provided.

    Uses a hybrid SSL context that combines the system SSL certificate store
    with certifi as a fallback, ensuring compatibility across different
    environments including Windows where the system store may be incomplete.

    Note: The caller is responsible for closing the client when done.
    Consider using the client as a context manager or calling aclose() explicitly.

    Args:
        provider_label: The provider name for log prefix (e.g., "OpenAI", "Gemini")
        proxy: The proxy address (e.g., "http://127.0.0.1:7890"), or None/empty
        headers: Optional custom headers to include in every request
        verify: Optional override for TLS verification. Defaults to the hybrid
                SSL context (system store + certifi) when not provided.
        httpx_module: Optional httpx module to construct AsyncClient from. This is
            useful when a provider SDK performs isinstance checks against its own
            httpx import.

    Returns:
        An httpx.AsyncClient created with the hybrid SSL context (system store + certifi); the proxy is applied only if one is provided.
    """
    resolved_verify = _SYSTEM_SSL_CTX if verify is None else verify
    if proxy:
        logger.info(f"[{provider_label}] Using proxy: {proxy}")
        return httpx_module.AsyncClient(
            proxy=proxy, verify=resolved_verify, headers=headers
        )
    return httpx_module.AsyncClient(verify=resolved_verify, headers=headers)
