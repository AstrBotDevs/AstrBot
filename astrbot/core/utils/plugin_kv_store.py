import math
from typing import Any, TypeVar

from pydantic import JsonValue, TypeAdapter

from astrbot.core import sp

SUPPORTED_VALUE_TYPES = int | float | str | bytes | bool | dict | list | None
_VT = TypeVar("_VT")
_JSON_VALUE = TypeAdapter(JsonValue)


def _validate_storage_numbers(value: Any) -> None:
    """Reject values Python's JSON encoder cannot represent safely."""
    stack = [value]
    seen: set[int] = set()
    while stack:
        item = stack.pop()
        if isinstance(item, float):
            if not math.isfinite(item):
                raise ValueError("Storage values must contain only finite numbers")
        elif isinstance(item, int) and not isinstance(item, bool):
            try:
                str(item)
            except ValueError as exc:
                raise ValueError(
                    "Storage integers exceed Python's JSON digit limit",
                ) from exc
        elif isinstance(item, dict):
            if id(item) in seen:
                continue
            seen.add(id(item))
            stack.extend(item.values())
        elif isinstance(item, (list, tuple)):
            if id(item) in seen:
                continue
            seen.add(id(item))
            stack.extend(item)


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
            value: JSON-compatible value with finite numbers to persist.

        Raises:
            ValueError: The value is not valid JSON or contains non-finite numbers.
        """
        validated = _JSON_VALUE.validate_python(value, strict=True)
        _validate_storage_numbers(validated)

        # SharedPreferences updates its cache before the database serializes the value.
        await sp.put_async(
            "plugin",
            self._plugin_id,
            self._validate_key(key),
            validated,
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

    async def items(self) -> list[tuple[str, JsonValue]]:
        """Return a snapshot of this plugin's key-value pairs ordered by key."""
        rows = await sp.range_get_async("plugin", self._plugin_id)
        return sorted((row.key, row.value["val"]) for row in rows)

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
        _validate_storage_numbers(value)
        await sp.put_async("plugin", self.plugin_id, key, value)

    async def get_kv_data(self, key: str, default: _VT) -> _VT | None:
        """获取指定插件存储的键值对"""
        return await sp.get_async("plugin", self.plugin_id, key, default)

    async def delete_kv_data(self, key: str) -> None:
        """删除指定插件存储的键值对"""
        await sp.remove_async("plugin", self.plugin_id, key)
