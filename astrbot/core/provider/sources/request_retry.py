import json
import re
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from typing import Any

from tenacity import (
    AsyncRetrying,
    RetryCallState,
    retry_if_exception,
    stop_after_attempt,
    wait_exponential,
)

from astrbot import logger
from astrbot.core.utils.config_number import coerce_int_config
from astrbot.core.utils.network_utils import is_connection_error

REQUEST_RETRY_ATTEMPTS = 5  # default value
REQUEST_RETRY_WAIT_MIN_S = 0.2
REQUEST_RETRY_WAIT_MAX_S = 30
REQUEST_RETRY_STATUS_CODES = {408, 409, 429, 500, 502, 503, 504, 529}

# Upstream relay/gateway pool exhaustion phrases (often wrapped in HTTP 500/503/429).
# Retrying or rotating API keys against the same endpoint cannot recover until
# upstream credentials or channel pools change, so fail fast immediately.
_UPSTREAM_POOL_EXHAUSTION_MARKERS = (
    "无可用凭证",
    "无可用渠道",
    "无可用节点",
    "no available credential",
    "no available channel",
    "upstream channel unavailable",
    "no healthy upstream",
)
# Per-key or billing-account quota exhaustion markers. Retrying the same key
# cannot recover, while rotating to another healthy backup key still can.
_KEY_QUOTA_EXHAUSTION_MARKERS = ("insufficient quota",)
_NON_RETRYABLE_EXHAUSTION_MARKERS = (
    *_UPSTREAM_POOL_EXHAUSTION_MARKERS,
    *_KEY_QUOTA_EXHAUSTION_MARKERS,
)
_ERROR_PAYLOAD_TEXT_KEYS = (
    "message",
    "msg",
    "detail",
    "error",
    "code",
    "type",
    "status",
    "reason",
)
_MAX_ERROR_PAYLOAD_DEPTH = 4
_MAX_ERROR_PAYLOAD_LIST_ITEMS = 10
MAX_ERROR_INSPECT_BYTES = 65_536


def _iter_payload_texts(payload: Any, *, depth: int = 0) -> Iterator[str]:
    if depth > _MAX_ERROR_PAYLOAD_DEPTH:
        return
    if isinstance(payload, str):
        bounded = payload[:MAX_ERROR_INSPECT_BYTES]
        if bounded.strip():
            yield bounded
        return
    if isinstance(payload, dict):
        for key in _ERROR_PAYLOAD_TEXT_KEYS:
            value = payload.get(key)
            if isinstance(value, str):
                bounded = value[:MAX_ERROR_INSPECT_BYTES]
                if bounded.strip():
                    yield bounded
            elif isinstance(value, (dict, list)):
                yield from _iter_payload_texts(value, depth=depth + 1)
        return
    if isinstance(payload, list):
        for item in payload[:_MAX_ERROR_PAYLOAD_LIST_ITEMS]:
            yield from _iter_payload_texts(item, depth=depth + 1)


def _iter_bounded_text(raw_text: str) -> Iterator[str]:
    if len(raw_text) <= MAX_ERROR_INSPECT_BYTES:
        stripped = raw_text.strip()
        if not stripped:
            return
        try:
            parsed = json.loads(stripped)
        except ValueError:
            parsed = None
        if isinstance(parsed, (dict, list, str)):
            yield from _iter_payload_texts(parsed)
        yield stripped
        return

    bounded = raw_text[:MAX_ERROR_INSPECT_BYTES].strip()
    if bounded:
        yield bounded


def _iter_error_texts(error: BaseException) -> Iterator[str]:
    """Yield readable error text fragments from provider SDK exceptions.

    Args:
        error: Exception raised by an upstream provider SDK or HTTP client.

    Yields:
        Bounded error text fragments extracted from structured payloads,
        HTTP response bodies, and exception messages.
    """
    for attr in ("details", "body", "response_json"):
        candidate = getattr(error, attr, None)
        if isinstance(candidate, (dict, list)):
            yield from _iter_payload_texts(candidate)
        elif isinstance(candidate, str):
            yield from _iter_bounded_text(candidate)

    response = getattr(error, "response", None)
    if response is not None:
        raw_bytes: bytes | bytearray | memoryview | None = None
        content_unreadable = False
        try:
            content = getattr(response, "content", None)
            if isinstance(content, (bytes, bytearray, memoryview)):
                raw_bytes = content
        except Exception:
            # Unread streaming httpx responses raise ResponseNotRead;
            # ignore body inspection rather than masking the upstream error.
            content_unreadable = True

        if raw_bytes is not None:
            if raw_bytes:
                bounded_bytes = bytes(memoryview(raw_bytes)[:MAX_ERROR_INSPECT_BYTES])
                bounded_text = bounded_bytes.decode("utf-8", errors="replace")
                if len(raw_bytes) <= MAX_ERROR_INSPECT_BYTES:
                    yield from _iter_bounded_text(bounded_text)
                elif bounded_text.strip():
                    yield bounded_text
        elif not content_unreadable:
            try:
                raw_text = getattr(response, "text", None)
            except Exception:
                raw_text = None
            if isinstance(raw_text, str):
                yield from _iter_bounded_text(raw_text)

    message = getattr(error, "message", None)
    if isinstance(message, str):
        bounded_message = message[:MAX_ERROR_INSPECT_BYTES]
        if bounded_message.strip():
            yield bounded_message

    error_str = str(error)
    bounded_error_str = error_str[:MAX_ERROR_INSPECT_BYTES]
    if bounded_error_str.strip():
        yield bounded_error_str


def _has_exhaustion_marker(error: BaseException, markers: tuple[str, ...]) -> bool:
    for text in _iter_error_texts(error):
        normalized = " ".join(re.sub(r"[_-]+", " ", text.lower()).split())
        if any(marker in normalized for marker in markers):
            return True
    return False


def is_upstream_exhaustion_error(error: BaseException) -> bool:
    """Check whether an error reports upstream pool or channel exhaustion.

    Args:
        error: Exception raised by an upstream provider request.

    Returns:
        True when the error reports upstream credential, channel, or node pool
        exhaustion that cannot recover by retrying or rotating API keys.
    """
    return _has_exhaustion_marker(error, _UPSTREAM_POOL_EXHAUSTION_MARKERS)


def is_key_quota_exhaustion_error(error: BaseException) -> bool:
    """Check whether an error reports per-key quota exhaustion.

    Args:
        error: Exception raised by an upstream provider request.

    Returns:
        True when the error reports deterministic quota exhaustion for the
        current API key.
    """
    return _has_exhaustion_marker(error, _KEY_QUOTA_EXHAUSTION_MARKERS)


def is_deterministic_exhaustion_error(error: BaseException) -> bool:
    """Check whether an upstream error reports deterministic exhaustion.

    Args:
        error: Exception raised by an upstream provider request.

    Returns:
        True when the error matches a deterministic credential, channel, or
        quota exhaustion marker that should fail fast instead of retrying.
    """
    return _has_exhaustion_marker(error, _NON_RETRYABLE_EXHAUSTION_MARKERS)


def get_error_status_code(error: BaseException) -> int | None:
    """Extract an integer HTTP status code from a provider exception.

    Args:
        error: Exception raised by an upstream provider SDK or HTTP client.

    Returns:
        The HTTP status code if present on the exception or its response,
        otherwise None.
    """
    for attr in ("status_code", "status", "code"):
        value = getattr(error, attr, None)
        if isinstance(value, int) and not isinstance(value, bool):
            return value

    response = getattr(error, "response", None)
    if response is not None:
        status_code = getattr(response, "status_code", None)
        if isinstance(status_code, int) and not isinstance(status_code, bool):
            return status_code

    return None


def _is_retryable_provider_request_error(
    error: BaseException,
    *,
    retry_rate_limits: bool,
) -> bool:
    if is_connection_error(error):
        return True

    error_type_name = type(error).__name__
    if error_type_name in {"APIConnectionError", "APITimeoutError"}:
        return True

    status_code = get_error_status_code(error)
    if status_code is None:
        return False

    if status_code == 429 and not retry_rate_limits:
        return False

    if (
        status_code == 429 or 500 <= status_code <= 599
    ) and is_deterministic_exhaustion_error(error):
        return False

    return status_code in REQUEST_RETRY_STATUS_CODES or 500 <= status_code <= 599


def _log_retry(
    provider_label: str,
    retry_state: RetryCallState,
    max_attempts: int,
    log_error_details: bool = True,
) -> None:
    error = retry_state.outcome.exception() if retry_state.outcome else None
    detail = f": {error}" if log_error_details else ""
    logger.warning(
        f"[{provider_label}] Request failed with retryable error; "
        f"retrying ({retry_state.attempt_number + 1}/{max_attempts}): "
        f"{type(error).__name__}{detail}"
    )


def _build_retrying(
    provider_label: str,
    *,
    retry_rate_limits: bool,
    max_attempts: int | None = None,
    log_error_details: bool = True,
) -> AsyncRetrying:
    max_attempts = coerce_int_config(
        max_attempts if max_attempts is not None else REQUEST_RETRY_ATTEMPTS,
        default=REQUEST_RETRY_ATTEMPTS,
        min_value=1,
        field_name="request_max_retries",
        source=provider_label,
    )

    return AsyncRetrying(
        retry=retry_if_exception(
            lambda error: _is_retryable_provider_request_error(
                error,
                retry_rate_limits=retry_rate_limits,
            )
        ),
        stop=stop_after_attempt(max_attempts),
        wait=wait_exponential(
            multiplier=1,
            min=REQUEST_RETRY_WAIT_MIN_S,
            max=REQUEST_RETRY_WAIT_MAX_S,
        ),
        before_sleep=lambda retry_state: _log_retry(
            provider_label,
            retry_state,
            max_attempts,
            log_error_details,
        ),
        reraise=True,
    )


async def retry_provider_request[T](
    provider_label: str,
    request_factory: Callable[[], Awaitable[T]],
    *,
    retry_rate_limits: bool = True,
    max_attempts: int | None = None,
    log_error_details: bool = True,
) -> T:
    """Run a provider request with bounded retries.

    Args:
        provider_label: Provider name included in retry logs.
        request_factory: Callable that starts a request on each attempt.
        retry_rate_limits: Whether HTTP 429 responses can be retried.
        max_attempts: Maximum attempts, including the initial request.
        log_error_details: Include exception messages in retry logs. Disable
            when messages may contain credentials or private request content.

    Returns:
        The successful request result.

    Raises:
        Exception: The final request error when retries are exhausted.
    """
    retrying = _build_retrying(
        provider_label,
        retry_rate_limits=retry_rate_limits,
        max_attempts=max_attempts,
        log_error_details=log_error_details,
    )

    async for attempt in retrying:
        with attempt:
            return await request_factory()

    raise RuntimeError("Provider request retry loop exited unexpectedly.")


@asynccontextmanager
async def retry_provider_request_context[T](
    provider_label: str,
    context_manager_factory: Callable[[], AbstractAsyncContextManager[T]],
    *,
    retry_rate_limits: bool = True,
    max_attempts: int | None = None,
) -> AsyncIterator[T]:
    manager: AbstractAsyncContextManager[T] | None = None

    async def _enter_context() -> T:
        nonlocal manager
        manager = context_manager_factory()
        return await manager.__aenter__()

    value = await retry_provider_request(
        provider_label,
        _enter_context,
        retry_rate_limits=retry_rate_limits,
        max_attempts=max_attempts,
    )

    if manager is None:
        raise RuntimeError("Provider request context was not created.")

    try:
        yield value
    except BaseException as error:
        if await manager.__aexit__(type(error), error, error.__traceback__):
            return
        raise
    else:
        await manager.__aexit__(None, None, None)
