"""Process-local activity for one installed plugin, shared by both runtimes."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from itertools import islice
from typing import Any


@dataclass(slots=True)
class PluginActivity:
    """Track live calls and counters without retaining messages or arguments."""

    started_at: float | None = None
    _started: float = 0.0
    total: int = 0
    failed: int = 0
    cancelled: int = 0
    active: dict[str, tuple[str, float]] = field(default_factory=dict)
    last_error: dict[str, Any] | None = None

    def ready(self) -> None:
        """Start a new uptime clock while preserving counters across reconnects."""
        self.started_at = time.time()
        self._started = time.monotonic()

    def snapshot(self, kind: str, state: str) -> dict[str, Any]:
        """Read the state without making an RPC or awaiting plugin code.

        Args:
            kind: Runtime selected for the installation.
            state: Current lifecycle state determined by the runtime.

        Returns:
            A bounded snapshot using epoch seconds for timestamps and
            monotonic seconds for elapsed time.
        """
        now = time.monotonic()
        # Insertion order is start order. Keep the five oldest calls in view.
        oldest = [
            {"id": call_id, "operation": operation, "elapsed_seconds": now - start}
            for call_id, (operation, start) in islice(self.active.items(), 5)
        ]
        running = state == "ready" and self.started_at is not None
        return {
            "kind": kind,
            "state": state,
            "started_at": self.started_at if running else None,
            "uptime_seconds": now - self._started if running else None,
            "calls": {
                "total": self.total,
                "failed": self.failed,
                "cancelled": self.cancelled,
                "active": len(self.active),
                "oldest": oldest,
            },
            "last_error": self.last_error.copy() if self.last_error else None,
        }
