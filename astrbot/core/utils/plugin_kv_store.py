from collections.abc import AsyncIterator
from typing import Any, TypeVar

from pydantic import JsonValue, TypeAdapter

from astrbot.core.storage import sp

SUPPORTED_VALUE_TYPES = int | float | str | bytes | bool | dict | list | None
_VT = TypeVar("_VT")
_JSON_VALUE = TypeAdapter(JsonValue)


class PluginStorage:
    """Persistent key-value storage bound to one plugin, including across awaits."""

    def __init__(self, plugin_id: str | None) -> None:
        """Bind the storage handle to its owner.

        Args:
            plugin_id: Full plugin identity captured from the current callback.

        Raises:
            RuntimeError: No plugin is active.
        """
        # An absent scope ID would turn a range read into a cross-plugin query.
        if not plugin_id:
            raise RuntimeError("Access context.storage from a plugin callback")
        self._plugin_id = plugin_id

    @staticmethod
    def _validate_key(key: str) -> str:
        # None is a wildcard for preference queries. Never pass it as a key.
        if not isinstance(key, str):
            raise TypeError("Storage keys must be strings")
        return key

    async def get(self, key: str, default: Any = None) -> Any:
        """Read one value.

        Args:
            key: Storage key.
            default: Fallback for a missing key.

        Returns:
            The stored value, including None, or the fallback.
        """
        return await sp.get_async(
            "plugin", self._plugin_id, self._validate_key(key), default
        )

    async def set(self, key: str, value: JsonValue) -> None:
        """Insert or replace a value.

        Args:
            key: Storage key.
            value: JSON-compatible value to persist.

        Raises:
            ValueError: The value contains unsupported data.
        """
        # SharedPreferences updates its cache before the database serializes the value.
        await sp.put_async(
            "plugin",
            self._plugin_id,
            self._validate_key(key),
            _JSON_VALUE.validate_python(value, strict=True),
        )

    async def delete(self, key: str) -> None:
        """Delete a key if present.

        Args:
            key: Storage key.
        """
        await sp.remove_async("plugin", self._plugin_id, self._validate_key(key))

    async def has(self, key: str) -> bool:
        """Check whether a key exists without reading its value.

        Args:
            key: Storage key.

        Returns:
            True even if the stored value is None.
        """
        matches = await sp.count_async(
            "plugin", self._plugin_id, key=self._validate_key(key)
        )
        return matches > 0

    async def clear(self) -> None:
        """Delete all KV entries belonging to this plugin."""
        await sp.clear_async("plugin", self._plugin_id)

    async def keys(self) -> list[str]:
        """Return this plugin's keys in ascending order."""
        return await sp.keys_async("plugin", self._plugin_id)

    async def _items_page(
        self, after: str | None
    ) -> tuple[list[tuple[str, JsonValue]], bool]:
        """Read a page for the bound plugin, shared by both runtimes.

        Args:
            after: Last key returned, or None for the first page.

        Returns:
            Ordered entries and whether more entries remain.
        """
        return await sp.items_page_async("plugin", self._plugin_id, after)

    async def iter_items(self) -> AsyncIterator[tuple[str, JsonValue]]:
        """Fetch this plugin's entries in ascending key order, one page at a time.

        Yields:
            A key and its stored JSON value.
        """
        after = None
        while True:
            page, has_more = await self._items_page(after)
            for item in page:
                yield item
            if not has_more:
                return
            after = page[-1][0]
            del page, item

    async def count(self) -> int:
        """Return the number of keys belonging to this plugin."""
        return await sp.count_async("plugin", self._plugin_id)


class PluginKVStoreMixin:
    """为插件提供键值存储功能的 Mixin 类"""

    plugin_id: str

    async def put_kv_data(
        self,
        key: str,
        value: SUPPORTED_VALUE_TYPES,
    ) -> None:
        """为指定插件存储一个键值对"""
        await sp.put_async("plugin", self.plugin_id, key, value)

    async def get_kv_data(self, key: str, default: _VT) -> _VT | None:
        """获取指定插件存储的键值对"""
        return await sp.get_async("plugin", self.plugin_id, key, default)

    async def delete_kv_data(self, key: str) -> None:
        """删除指定插件存储的键值对"""
        await sp.remove_async("plugin", self.plugin_id, key)
