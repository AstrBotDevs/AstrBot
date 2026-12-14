"""Plugin identity and invocation accounting at Core dispatch boundaries."""

from __future__ import annotations

import asyncio
import inspect
import logging
import time
from collections.abc import Iterator
from contextlib import AbstractContextManager, contextmanager
from contextvars import ContextVar
from typing import TYPE_CHECKING, Any
from uuid import uuid4

if TYPE_CHECKING:
    from astrbot.core.star.star import StarMetadata

logger = logging.getLogger("astrbot")

current_plugin_id: ContextVar[str | None] = ContextVar(
    "current_plugin_id", default=None
)
current_invocation_id: ContextVar[str | None] = ContextVar(
    "current_invocation_id", default=None
)


def plugin_failure(error: BaseException | str) -> dict[str, Any]:
    """Capture a failure category without retaining exception text or arguments.

    Args:
        error: Failure at a lifecycle or invocation boundary.

    Returns:
        Timestamp and a local exception name or recognized remote error code.
    """
    # Recording a failure must not call a plugin's exception properties.
    code = inspect.getattr_static(error, "code", None)
    if type(code) is not str or code not in (
        "UNSUPPORTED_SDK_VERSION",
        "UNSUPPORTED_SDK_PACKAGE",
        "CAPABILITY_DENIED",
        "INVALID_PLUGIN_DEFINITION",
        "INVALID_PLUGIN_METADATA",
        "INVALID_HANDLER_RESULT",
        "PLUGIN_IMPORT_ERROR",
        "DEADLINE_EXCEEDED",
        "HOST_UNAVAILABLE",
    ):
        code = (
            type(error).__name__ if isinstance(error, BaseException) else "load_failed"
        )
    return {"at": time.time(), "code": code}


class PluginInvocation:
    """Count a whole callback once, even if its generator yields repeatedly.

    The identity scope is deliberately shorter than the accounting scope.
    Downstream code running between yields must not inherit plugin authority.
    """

    def __init__(
        self, plugin_id: str | None, operation: str, owner: StarMetadata | None = None
    ) -> None:
        """Prepare a call using only the registered name and owner.

        Args:
            plugin_id: Identity resolved by the dispatcher.
            operation: Static handler, tool, or service name.
            owner: Registration metadata when already known by the dispatcher.
        """
        if owner is None and plugin_id:
            from astrbot.core.star.star import star_map

            owner = next(
                (p for p in star_map.values() if p.plugin_id == plugin_id), None
            )
        self.plugin_id = plugin_id
        self.activity = getattr(owner, "_activity", None)
        self.id = uuid4().hex if self.activity is not None else None
        self.operation = operation[:160]

    def scope(self) -> AbstractContextManager[None]:
        """Bind the identity only while executing plugin code."""
        return plugin_scope(self.plugin_id, self.id)

    def __enter__(self) -> PluginInvocation:
        if self.activity is not None:
            self.activity.total += 1
            self.activity.active[self.id] = (self.operation, time.monotonic())
            logger.debug(
                "Plugin %s invocation=%s operation=%s",
                self.plugin_id,
                self.id,
                self.operation,
            )
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        if self.activity is None:
            return
        del self.activity.active[self.id]
        if isinstance(exc, asyncio.CancelledError | GeneratorExit):
            self.activity.cancelled += 1
        elif exc_type is not None:
            self.activity.failed += 1
            self.activity.last_error = {
                **plugin_failure(exc),
                "operation": self.operation,
                "invocation_id": self.id,
            }
            logger.warning(
                "Plugin %s invocation=%s operation=%s failed (%s)",
                self.plugin_id,
                self.id,
                self.operation,
                self.activity.last_error["code"],
            )


def plugin_id_for_callback(callback: Any, module_path: str | None = None) -> str | None:
    """Resolve ownership for a registered callback or tool method.

    Args:
        callback: Registered callable.
        module_path: Module recorded by the tool registry, when available.

    Returns:
        The owning plugin ID if the callback belongs to a loaded plugin.
    """
    from astrbot.core.star.star import star_map

    callback = getattr(callback, "func", callback)
    owner_id = getattr(getattr(callback, "__self__", None), "plugin_id", None)
    if isinstance(owner_id, str):
        return owner_id
    module = module_path or getattr(callback, "__module__", "")
    if plugin := star_map.get(module):
        return plugin.plugin_id
    if module.startswith(("data.plugins.", "astrbot.builtin_stars.")):
        package = ".".join(module.split(".")[:3]) + "."
        for main, plugin in star_map.items():
            if main.startswith(package):
                return plugin.plugin_id
    return None


@contextmanager
def plugin_scope(
    plugin_id: str | None, invocation_id: str | None = None
) -> Iterator[None]:
    """Bind a plugin identity for the duration of one callback.

    Args:
        plugin_id: Registered plugin ID, or None to inherit the current identity.
        invocation_id: Correlation ID when entering an observed callback.

    Yields:
        Control while the plugin identity is active.
    """
    if plugin_id is None:
        yield
        return
    token = current_plugin_id.set(plugin_id)
    call_token = current_invocation_id.set(invocation_id)
    try:
        yield
    finally:
        current_invocation_id.reset(call_token)
        current_plugin_id.reset(token)
