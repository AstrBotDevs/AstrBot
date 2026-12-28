"""Process-local timing for registered plugin callbacks."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from time import perf_counter_ns
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .star_handler import StarHandlerMetadata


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
        timing = handler.timing = HookTiming()
    return timing
