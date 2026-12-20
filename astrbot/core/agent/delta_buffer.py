"""Bounded, synchronous coalescing for live model output."""

import asyncio
from collections.abc import Callable
from time import monotonic

_TEXT_BATCH_SIZE = 3
_REASONING_BATCH_SIZE = 5
_MAX_WAIT = 0.020
_MAX_CHARS = 1024


class DeltaBuffer:
    """Publish the first increment immediately, then combine adjacent text."""

    def __init__(self) -> None:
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
                _REASONING_BATCH_SIZE if reasoning else _TEXT_BATCH_SIZE
            ):
                self._flush()
            return

        self._flush()
        publish(text, reasoning)
        self._position = position
        self._reasoning = reasoning
        self._deadline = monotonic() + _MAX_WAIT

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
        self._deadline = monotonic() + _MAX_WAIT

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
