"""Attribute chat work that has a more specific origin than its ambient event."""

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

from astrbot.core.utils.plugin_scope import plugin_scope

chat_request_kind: ContextVar[str | None] = ContextVar(
    "chat_request_kind", default=None
)


@contextmanager
def chat_usage_scope(
    kind: str | None = None, plugin_id: str | None = None
) -> Iterator[None]:
    """Set the usage category and plugin owner for this operation.

    Args:
        kind: A more specific request category, when known.
        plugin_id: The owner of the initiating plugin request, when known.

    Yields:
        Control within the attribution scope.
    """
    token = chat_request_kind.set(kind or chat_request_kind.get())
    try:
        with plugin_scope(plugin_id):
            yield
    finally:
        chat_request_kind.reset(token)
