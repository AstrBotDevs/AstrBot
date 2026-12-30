"""Network error handling utilities for providers."""

import os
import re
import ssl
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import httpx

from astrbot import logger
from astrbot.core.utils.error_redaction import safe_error
from astrbot.core.utils.http_ssl import build_ssl_context_with_certifi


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
    """Log proxy configuration without inferring the failed request's route.

    Args:
        provider_label: The provider name for log prefix (e.g., "OpenAI", "Gemini")
        error: The exception that occurred
        proxy: The proxy address if configured, or None/empty string
    """
    context = ""
    if proxy:
        context = " [Provider proxy configured]"
    else:
        variables = [
            name
            for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY")
            if os.getenv(name) or os.getenv(name.lower())
        ]
        if variables:
            context = f" [Proxy environment variables set: {', '.join(variables)}]"

    # Transport errors may echo a proxy URL without its original credentials.
    detail = re.sub(
        r"\b[a-zA-Z][a-zA-Z0-9+.-]*://\S+", "[REDACTED]", safe_error("", error)
    )
    logger.error(
        f"[{provider_label}] Network connection failed ({type(error).__name__}): "
        f"{detail}{context}"
    )


def create_proxy_client(
    provider_label: str,
    proxy: str | None = None,
    headers: dict[str, str] | None = None,
    verify: ssl.SSLContext | str | bool | None = None,
    httpx_module: Any = httpx,
    limits: Any = None,
) -> httpx.AsyncClient:
    """Create an httpx AsyncClient with proxy configuration if provided.

    Uses a hybrid SSL context that combines the system SSL certificate store
    with certifi as a fallback, ensuring compatibility across different
    environments including Windows where the system store may be incomplete.

    Defaults connection pool limits to match the OpenAI/Anthropic SDK defaults
    (max_connections=1000, max_keepalive_connections=100) so callers do not
    lose burst concurrency capacity compared to SDK-managed clients.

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
        limits: Optional httpx Limits override. Defaults to
                httpx_module.Limits(max_connections=1000, max_keepalive_connections=100)
                to match OpenAI/Anthropic SDK defaults.

    Returns:
        An httpx.AsyncClient created with the hybrid SSL context (system store + certifi); the proxy is applied only if one is provided.
    """
    resolved_verify = build_ssl_context_with_certifi() if verify is None else verify
    resolved_limits = (
        httpx_module.Limits(max_connections=1000, max_keepalive_connections=100)
        if limits is None
        else limits
    )
    if proxy:
        try:
            parsed = urlsplit(proxy)
            if parsed.username is not None or parsed.password is not None:
                host = parsed.hostname or ""
                if ":" in host and not host.startswith("["):
                    host = f"[{host}]"
                port = f":{parsed.port}" if parsed.port is not None else ""
                safe_proxy = urlunsplit(
                    (
                        parsed.scheme,
                        f"***@{host}{port}",
                        parsed.path,
                        parsed.query,
                        parsed.fragment,
                    )
                )
            elif not parsed.netloc and "@" in proxy:
                safe_proxy = f"***@{proxy.rsplit('@', 1)[1]}"
            else:
                safe_proxy = proxy
        except ValueError:
            safe_proxy = "[REDACTED]"
        logger.info(f"[{provider_label}] Using proxy: {safe_proxy}")
        return httpx_module.AsyncClient(
            proxy=proxy,
            verify=resolved_verify,
            headers=headers,
            limits=resolved_limits,
        )
    return httpx_module.AsyncClient(
        verify=resolved_verify, headers=headers, limits=resolved_limits
    )
