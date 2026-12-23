from __future__ import annotations

from typing import Any

from astrbot_plugin.errors import InvalidRequest, NotFound

from astrbot.core.utils.plugin_kv_store import PluginStorage


class StorageService:
    """Route SDK storage calls to the same KV store as in-process plugins."""

    capability_id = "storage.kv"

    def __init__(self, plugin_id: str) -> None:
        """Initialize the service.

        Args:
            plugin_id: Storage namespace of the calling plugin.
        """
        self._storage = PluginStorage(plugin_id)

    async def handle(self, operation: str, payload: dict[str, Any]) -> Any:
        """Decode one RPC using the identity bound by the Host.

        Args:
            operation: Storage operation requested by the Runner.
            payload: Arguments for the operation.

        Returns:
            A response containing the result, or an empty object for writes.

        Raises:
            InvalidRequest: A key or value is invalid.
            NotFound: The operation is unknown.
        """
        if operation == "clear":
            await self._storage.clear()
            return {}
        if operation == "keys":
            return {"keys": await self._storage.keys()}
        if operation == "iter_items":
            after = payload.get("after")
            if after is not None and not isinstance(after, str):
                raise InvalidRequest("storage cursor must be a string or null")
            items, has_more = await self._storage._items_page(after)
            return {"items": items, "has_more": has_more}
        if operation == "count":
            return {"count": await self._storage.count()}

        if operation not in {"get", "set", "delete", "has"}:
            raise NotFound(f"unknown storage operation: {operation}")
        key = payload.get("key")
        if not isinstance(key, str):
            raise InvalidRequest("storage key must be a string")
        if operation == "get":
            return {"value": await self._storage.get(key, payload.get("default"))}
        if operation == "set":
            try:
                await self._storage.set(key, payload.get("value"))
            except ValueError as exc:
                raise InvalidRequest("storage value must be JSON-compatible") from exc
            return {}
        if operation == "delete":
            await self._storage.delete(key)
            return {}
        return {"exists": await self._storage.has(key)}
