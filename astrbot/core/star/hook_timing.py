"""Process-local timing for registered plugin callbacks."""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass
from time import perf_counter_ns
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .star_handler import EventType, StarHandlerMetadata, StarHandlerRegistry


@dataclass(slots=True)
class HookTiming:
    count: int = 0
    average_ms: float = 0.0

    def record(self, elapsed_ns: int) -> None:
        """Include one finished invocation in the process-local mean.

        Args:
            elapsed_ns: Time spent running or awaiting the callback.
        """
        self.count += 1
        self.average_ms += (elapsed_ns / 1_000_000 - self.average_ms) / self.count

    @contextmanager
    def measure(self) -> Iterator[None]:
        """Time a callback, including exits caused by errors or cancellation."""
        start = perf_counter_ns()
        try:
            yield
        finally:
            self.record(perf_counter_ns() - start)


def hook_timing(handler: StarHandlerMetadata) -> HookTiming:
    """Get the shared accumulator for this registered callback.

    Args:
        handler: Callback about to run or be rebound by the plugin manager.

    Returns:
        The same accumulator for concurrent invocations of this registration.
    """
    timing = getattr(handler, "timing", None)
    if timing is None:
        if _replacements is not None:
            timing = _replacements.get((handler.event_type, handler.handler_full_name))
        if timing is None:
            timing = HookTiming()
        handler.timing = timing
    return timing


_replacements: dict[tuple[EventType, str], HookTiming] | None = None


def remember_hook_timing(handler: StarHandlerMetadata) -> None:
    """Keep an outgoing callback's accumulator until the locked replacement ends.

    Args:
        handler: Registration being removed by the plugin manager.
    """
    if _replacements is None:
        return

    from .star_handler import EventType

    if handler.event_type != EventType.OnCallingFuncToolEvent:
        # A dispatch may already hold this registration but not have started it yet.
        _replacements[(handler.event_type, handler.handler_full_name)] = hook_timing(
            handler
        )


@asynccontextmanager
async def preserve_hook_timings(registry: StarHandlerRegistry) -> AsyncIterator[None]:
    """Reattach surviving callback timers after a plugin replacement or rollback.

    Args:
        registry: Handler registry under the plugin manager's lifecycle lock.
    """
    global _replacements
    saved: dict[tuple[EventType, str], HookTiming] = {}
    _replacements = saved
    try:
        yield
    finally:
        _replacements = None
        if saved:
            for handler in registry:
                timing = saved.get((handler.event_type, handler.handler_full_name))
                if timing is not None:
                    handler.timing = timing
