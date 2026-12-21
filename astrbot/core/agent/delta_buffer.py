"""Bounded, synchronous coalescing for live model output."""

import asyncio
from collections.abc import Callable
from time import monotonic
from typing import Literal, cast

Batching = Literal["light", "moderate", "heavy"]
DEFAULT_BATCHING: Batching = "moderate"
# Maximum text increments, reasoning increments and window in seconds.
_PRESETS: dict[Batching, tuple[int, int, float]] = {
    "light": (3, 5, 0.025),
    "moderate": (9, 15, 0.060),
    "heavy": (30, 50, 0.200),
}
_MAX_CHARS = 1024


def validate_batching(value: object) -> Batching:
    """Validate a profile at registration or before opening a model stream.

    Args:
        value: Profile supplied by a plugin.

    Returns:
        The validated batching profile.

    Raises:
        ValueError: If the profile is unknown.
    """
    if not isinstance(value, str) or value not in _PRESETS:
        raise ValueError("batching must be 'light', 'moderate' or 'heavy'")
    return cast(Batching, value)


class DeltaBuffer:
    """Publish the first increment immediately, then combine adjacent text."""

    def __init__(self, batching: Batching = DEFAULT_BATCHING) -> None:
        self._text_size, self._reasoning_size, self._max_wait = _PRESETS[batching]
        self._position: tuple[str, int] | None = None
        self._reasoning = False
        self._deadline = 0.0
        self._pending: list[str] = []
        self._publish: Callable[[str, bool], None] | None = None
        self._timer: asyncio.TimerHandle | None = None

    def push(
        self,
        text: str,
        publish: Callable[[str, bool], None],
        *,
        reasoning: bool,
        position: tuple[str, int] | None = None,
    ) -> None:
        """Publish or buffer an increment without extending an open window.

        Args:
            text: New content from the model.
            publish: Sink bound to the first increment of a batch.
            reasoning: Whether this increment is reasoning.
            position: Message and part identity for structured agent events.
        """
        remaining = self._deadline - monotonic()
        if (
            remaining > 0
            and self._reasoning == reasoning
            and self._position == position
            and len(text) <= _MAX_CHARS
        ):
            if self._timer is None:
                try:
                    loop = asyncio.get_running_loop()
                except RuntimeError:
                    # A synchronous producer cannot schedule a tail flush.
                    publish(text, reasoning)
                    return
                self._publish = publish
                self._timer = loop.call_later(remaining, self._flush)
            self._pending.append(text)
            if len(self._pending) >= (
                self._reasoning_size if reasoning else self._text_size
            ):
                self._flush()
            return

        self._flush()
        publish(text, reasoning)
        self._position = position
        self._reasoning = reasoning
        self._deadline = monotonic() + self._max_wait

    def _flush(self) -> None:
        """Publish a buffered tail once, even during upstream silence."""
        if not self._pending:
            return
        publish = self._publish
        assert publish is not None and self._timer is not None
        self._timer.cancel()
        self._timer = None
        self._publish = None
        text = "".join(self._pending)
        self._pending.clear()
        publish(text, self._reasoning)
        self._deadline = monotonic() + self._max_wait

    def finish(self, *, cancel: bool = False) -> None:
        """End a run of adjacent deltas and reset the first-chunk deadline.

        Args:
            cancel: Discard the pending tail when a consumer goes away.
        """
        if cancel:
            if self._timer is not None:
                self._timer.cancel()
            self._timer = None
            self._publish = None
            self._pending.clear()
        else:
            self._flush()
        self._deadline = 0.0
