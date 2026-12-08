import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from time import monotonic

from astrbot import logger
from astrbot.core.utils.config_number import coerce_int_config
from astrbot.core.utils.network_utils import is_connection_error

REQUEST_RETRY_ATTEMPTS = 5  # default value
REQUEST_RETRY_WAIT_MIN_S = 0.2
REQUEST_RETRY_WAIT_MAX_S = 30
REQUEST_RETRY_STATUS_CODES = {408, 409, 429, 500, 502, 503, 504, 529}
LONG_TIMEOUT_THRESHOLD_S = 60.0
LONG_TIMEOUT_MAX_ATTEMPTS = 2
MIN_RETRY_REMAINING_TIMEOUT_S = 1.0
DEFAULT_TOTAL_TIMEOUT_MIN_S = 180.0
DEFAULT_TOTAL_TIMEOUT_CAP_S = 420.0
_TIMEOUT_ERROR_NAMES = frozenset(
    {"APITimeoutError", "ReadTimeout", "ConnectTimeout", "WriteTimeout", "PoolTimeout"}
)


def _get_status_code(error: BaseException) -> int | None:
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


def _is_timeout_error(error: BaseException) -> bool:
    if isinstance(error, TimeoutError):
        return True
    if type(error).__name__ in _TIMEOUT_ERROR_NAMES:
        return True
    return _get_status_code(error) in {408, 504}


def compute_request_total_timeout(
    per_attempt_timeout: float | None,
    configured_total_timeout: float | None = None,
) -> float | None:
    """Compute the wall-clock retry budget for a provider request.

    Preserves at least one full ``per_attempt_timeout`` for slow reasoning models
    while preventing stacked retries from multiplying a long timeout into tens
    of minutes of silent blocking.

    Args:
        per_attempt_timeout: Single-attempt timeout in seconds, if configured.
        configured_total_timeout: Explicit total timeout override in seconds.

    Returns:
        Positive wall-clock budget in seconds, or ``None`` when unbounded.
    """
    if configured_total_timeout is not None and not isinstance(
        configured_total_timeout, bool
    ):
        try:
            explicit = float(configured_total_timeout)
        except (TypeError, ValueError):
            explicit = 0.0
        if explicit > 0:
            return explicit

    if per_attempt_timeout is None or isinstance(per_attempt_timeout, bool):
        return None
    try:
        attempt_s = float(per_attempt_timeout)
    except (TypeError, ValueError):
        return None
    if attempt_s <= 0:
        return None
    return min(
        max(attempt_s * 1.5, DEFAULT_TOTAL_TIMEOUT_MIN_S),
        max(attempt_s, DEFAULT_TOTAL_TIMEOUT_CAP_S),
    )


def _is_retryable_provider_request_error(
    error: BaseException,
    *,
    retry_rate_limits: bool,
) -> bool:
    if isinstance(error, TimeoutError) or is_connection_error(error):
        return True

    error_type_name = type(error).__name__
    if error_type_name in {"APIConnectionError", "APITimeoutError"}:
        return True

    status_code = _get_status_code(error)
    if status_code is None:
        return False

    if status_code == 429 and not retry_rate_limits:
        return False

    return status_code in REQUEST_RETRY_STATUS_CODES or 500 <= status_code <= 599


async def retry_provider_request[T](
    provider_label: str,
    request_factory: Callable[[], Awaitable[T]],
    *,
    retry_rate_limits: bool = True,
    max_attempts: int | None = None,
    log_error_details: bool = True,
    total_timeout: float | None = None,
    per_attempt_timeout: float | None = None,
) -> T:
    """Run a provider request with bounded retries and wall-clock timeout budget.

    Args:
        provider_label: Provider name included in retry logs.
        request_factory: Callable that starts a request on each attempt.
        retry_rate_limits: Whether HTTP 429 responses can be retried.
        max_attempts: Maximum attempts, including the initial request.
        log_error_details: Include exception messages in retry logs. Disable
            when messages may contain credentials or private request content.
        total_timeout: Optional total wall-clock budget in seconds across all
            attempts. Each attempt is clamped to the remaining budget.
        per_attempt_timeout: Optional configured single-attempt timeout in
            seconds used to detect long-timeout failures.

    Returns:
        The successful request result.

    Raises:
        Exception: The final request error when retries or budget are exhausted.
    """
    effective_max_attempts = coerce_int_config(
        max_attempts if max_attempts is not None else REQUEST_RETRY_ATTEMPTS,
        default=REQUEST_RETRY_ATTEMPTS,
        min_value=1,
        field_name="request_max_retries",
        source=provider_label,
    )
    deadline = (
        monotonic() + float(total_timeout)
        if total_timeout is not None and total_timeout > 0
        else None
    )

    attempt_number = 0
    while True:
        attempt_number += 1
        attempt_started = monotonic()
        remaining = (deadline - attempt_started) if deadline is not None else None
        try:
            coro = request_factory()
            if remaining is not None:
                return await asyncio.wait_for(coro, timeout=max(0.0, remaining))
            return await coro
        except Exception as error:
            if not _is_retryable_provider_request_error(
                error,
                retry_rate_limits=retry_rate_limits,
            ):
                raise

            elapsed = monotonic() - attempt_started
            is_long_timeout = _is_timeout_error(error) and (
                elapsed >= LONG_TIMEOUT_THRESHOLD_S
                or (
                    per_attempt_timeout is not None
                    and per_attempt_timeout >= LONG_TIMEOUT_THRESHOLD_S
                )
            )
            if is_long_timeout:
                effective_max_attempts = min(
                    effective_max_attempts, LONG_TIMEOUT_MAX_ATTEMPTS
                )

            if attempt_number >= effective_max_attempts:
                raise

            # Exponential backoff matching tenacity wait_exponential(multiplier=1).
            delay = min(
                max(float(2 ** (attempt_number - 1)), float(REQUEST_RETRY_WAIT_MIN_S)),
                float(REQUEST_RETRY_WAIT_MAX_S),
            )
            if deadline is not None:
                remaining_after_error = deadline - monotonic()
                min_remaining = min(
                    MIN_RETRY_REMAINING_TIMEOUT_S,
                    float(total_timeout) * 0.1 if total_timeout else 0.0,
                )
                if remaining_after_error < min_remaining:
                    logger.warning(
                        f"[{provider_label}] Retry wall-clock budget exhausted after "
                        f"attempt {attempt_number}; aborting retries to allow fallback."
                    )
                    raise
                delay = min(
                    delay,
                    max(0.0, remaining_after_error - min_remaining),
                )

            detail = f": {error}" if log_error_details else ""
            logger.warning(
                f"[{provider_label}] Request failed with retryable error; "
                f"retrying ({attempt_number + 1}/{effective_max_attempts}): "
                f"{type(error).__name__}{detail}"
            )
            if delay > 0:
                await asyncio.sleep(delay)


@asynccontextmanager
async def retry_provider_request_context[T](
    provider_label: str,
    context_manager_factory: Callable[[], AbstractAsyncContextManager[T]],
    *,
    retry_rate_limits: bool = True,
    max_attempts: int | None = None,
    total_timeout: float | None = None,
    per_attempt_timeout: float | None = None,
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
        total_timeout=total_timeout,
        per_attempt_timeout=per_attempt_timeout,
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
