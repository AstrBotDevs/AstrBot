from __future__ import annotations

from typing import Any, Protocol


class HostService(Protocol):
    """Serve one capability namespace for bridged SDK plugins."""

    capability_id: str

    async def handle(self, operation: str, payload: dict[str, Any]) -> Any:
        """Execute one operation within this service's capability namespace.

        Args:
            operation: Operation name requested by the plugin.
            payload: Decoded operation input.

        Returns:
            Operation result to encode back to the plugin.

        Raises:
            NotFound: The operation is unknown.
            InvalidRequest: The payload is malformed.
        """
        ...
