import asyncio
import os
import threading
from collections import defaultdict
from copy import deepcopy
from dataclasses import dataclass
from typing import Any, TypeVar, overload

from apscheduler.schedulers.background import BackgroundScheduler
from deprecated import deprecated
from sqlmodel import delete

from astrbot import logger
from astrbot.core.db import BaseDatabase
from astrbot.core.db.po import Preference

from .astrbot_path import get_astrbot_data_path

_VT = TypeVar("_VT")
_MISSING = object()


@dataclass(slots=True)
class _StringWrite:
    value: str
    completion: asyncio.Future[None]


def _copy_cached(value: Any) -> Any:
    # Return the immutable string, not its private receipt. Mutable values need a copy.
    return value.value if isinstance(value, _StringWrite) else deepcopy(value)


_WriteOperation = tuple[
    str,
    str,
    str,
    str | None,
    Any,
    asyncio.Future[None] | None,
]


class SharedPreferences:
    def __init__(self, db_helper: BaseDatabase, json_storage_path=None) -> None:
        if json_storage_path is None:
            json_storage_path = os.path.join(
                get_astrbot_data_path(),
                "shared_preferences.json",
            )
        self.path = json_storage_path
        self.db_helper = db_helper
        self.temporary_cache: dict[str, dict[str, Any]] = defaultdict(dict)
        """automatically clear per 24 hours. Might be helpful in some cases XD"""

        # In-memory overlay of preferences written through this process. It gives
        # read-after-write visibility for both sync and async APIs while writes
        # are asynchronously persisted through the FIFO write queue.
        #
        # This is intentionally NOT a full mirror of the preferences table: the
        # table can hold gigabytes of plugin KV data, so preloading it at startup
        # (as PR #9649 did) can OOM the process. Reads that miss the overlay fall
        # back to point queries against the database: async reads await the async
        # engine, while deprecated synchronous reads use a dedicated sync SQLite
        # connection so they never block on (or deadlock against) the async pool.
        # See https://github.com/AstrBotDevs/AstrBot/pull/9649 for the original
        # deadlock scenario and design rationale.
        self._cache: dict[tuple[str, str, str], Any] = {}
        self._cache_lock = threading.RLock()
        self._cache_initialized = False
        self._initializing = False
        self._initialize_lock = asyncio.Lock()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._write_queue: asyncio.Queue[_WriteOperation] | None = None
        self._writer_task: asyncio.Task[None] | None = None
        self._pending_writes: list[_WriteOperation] = []
        self._warned_sync_read_unsupported = False
        self._warned_sync_range_read_unsupported = False

        self._scheduler = BackgroundScheduler()
        self._scheduler.add_job(
            self._clear_temporary_cache, "interval", hours=24, id="clear_sp_temp_cache"
        )
        self._scheduler.start()

    def _clear_temporary_cache(self) -> None:
        self.temporary_cache.clear()

    def _apply_cache_operation(self, operation: _WriteOperation) -> None:
        """Apply one preference mutation to the in-memory cache.

        Args:
            operation: Queued write operation to reflect in memory.
        """
        action, scope, scope_id, key, value, _ = operation
        with self._cache_lock:
            if action == "put" and key is not None:
                self._cache[(scope, scope_id, key)] = deepcopy(value)
            elif action == "remove" and key is not None:
                self._cache.pop((scope, scope_id, key), None)
            elif action == "clear":
                keys = [
                    cache_key
                    for cache_key in self._cache
                    if cache_key[0] == scope and cache_key[1] == scope_id
                ]
                for cache_key in keys:
                    self._cache.pop(cache_key, None)
            elif action == "replace_scope_key" and key is not None:
                for cache_key in list(self._cache):
                    if cache_key[0] == scope and cache_key[2] == key:
                        self._cache.pop(cache_key)
                for target_id, target_value in value.items():
                    self._cache[(scope, target_id, key)] = deepcopy(target_value)

    def _schedule_write(self) -> None:
        """Move submitted writes onto the owning loop's FIFO in order."""
        queue = self._write_queue
        if queue is None or self._loop is not asyncio.get_running_loop():
            return
        with self._cache_lock:
            if not self._pending_writes:
                return
            for pending in self._pending_writes:
                queue.put_nowait(pending)
            self._pending_writes.clear()
        if self._writer_task is None or self._writer_task.done():
            self._writer_task = self._loop.create_task(
                self._drain_write_queue(), name="shared_preferences_writer"
            )
            self._writer_task.add_done_callback(self._defer_unstarted_writes)

    def _defer_unstarted_writes(self, writer: asyncio.Task[None] | None = None) -> None:
        """Keep unstarted mutations for the next flush or loop binding.

        Args:
            writer: Finished writer, or None when taking over a stopped loop.
        """
        if writer is not None:
            if writer is not self._writer_task or not writer.cancelled():
                return
            self._writer_task = None
        queue = self._write_queue
        if queue is None:
            return
        with self._cache_lock:
            deferred = []
            while not queue.empty():
                operation = queue.get_nowait()
                completion = operation[-1]
                if writer is not None and completion is not None:
                    completion.cancel()
                deferred.append((*operation[:-1], None))
                queue.task_done()
            self._pending_writes[:0] = deferred

    def _submit_write(self, operation: _WriteOperation) -> None:
        """Update the cache and schedule persistence in the same order.

        Args:
            operation: Preference mutation to apply and persist.
        """
        with self._cache_lock:
            self._apply_cache_operation(operation)
            self._pending_writes.append(operation)
        loop = self._loop
        if loop is None or not loop.is_running() or self._initializing:
            return

        try:
            running_loop = asyncio.get_running_loop()
        except RuntimeError:
            running_loop = None
        if running_loop is loop:
            self._schedule_write()
        else:
            try:
                loop.call_soon_threadsafe(self._schedule_write)
            except RuntimeError:
                pass  # The next initialization replays the pending write.

    async def _drain_write_queue(self) -> None:
        """Persist queued preference mutations in FIFO order."""
        queue = self._write_queue
        if queue is None:
            return
        while True:
            try:
                operation = queue.get_nowait()
            except asyncio.QueueEmpty:
                return

            action, scope, scope_id, key, value, completion = operation
            try:
                if action == "put" and key is not None:
                    await self.db_helper.insert_preference_or_update(
                        scope,
                        scope_id,
                        key,
                        {"val": value},
                    )
                elif action == "remove" and key is not None:
                    await self.db_helper.remove_preference(scope, scope_id, key)
                elif action == "clear":
                    await self.db_helper.clear_preferences(scope, scope_id)
                elif action == "replace_scope_key" and key is not None:
                    async with self.db_helper.get_db() as session:
                        async with session.begin():
                            await session.execute(
                                delete(Preference).where(
                                    Preference.scope == scope, Preference.key == key
                                )
                            )
                            session.add_all(
                                [
                                    Preference(
                                        scope=scope,
                                        scope_id=target_id,
                                        key=key,
                                        value={"val": target_value},
                                    )
                                    for target_id, target_value in value.items()
                                ]
                            )
                else:
                    raise ValueError(f"Unknown preference write operation: {action}")
            except asyncio.CancelledError:
                if completion is not None:
                    completion.cancel()
                raise
            except Exception as exc:
                if action == "replace_scope_key":
                    # Failed replacements must fall back to the committed rows.
                    with self._cache_lock:
                        for cache_key in list(self._cache):
                            if cache_key[0] == scope and cache_key[2] == key:
                                self._cache.pop(cache_key)
                logger.error(
                    "Failed to persist shared preference operation %s for %s/%s: %s",
                    action,
                    scope,
                    scope_id,
                    exc,
                    exc_info=True,
                )
                if completion is not None and not completion.done():
                    completion.set_exception(exc)
            else:
                if completion is not None and not completion.done():
                    completion.set_result(None)
            finally:
                queue.task_done()

    async def initialize(self) -> None:
        """Bind writes to the current event loop and replay pending writes.

        The preferences table is intentionally NOT preloaded here: it can be
        arbitrarily large, and reads fall back to point queries instead.

        Raises:
            RuntimeError: If another running event loop already owns the store.
        """
        loop = asyncio.get_running_loop()
        async with self._initialize_lock:
            if self._loop is loop and self._cache_initialized:
                return
            with self._cache_lock:
                self._initializing = True
            try:
                if self._loop is not None and self._loop is not loop:
                    if self._loop.is_running():
                        raise RuntimeError(
                            "SharedPreferences is already bound to another running "
                            "event loop."
                        )
                    self._defer_unstarted_writes()

                self._loop = loop
                self._write_queue = asyncio.Queue()
                self._writer_task = None

                with self._cache_lock:
                    for operation in self._pending_writes:
                        self._apply_cache_operation(operation)
                    self._cache_initialized = True
                    self._initializing = False
            except BaseException:
                with self._cache_lock:
                    self._initializing = False
                raise

            await self.flush()

    async def flush(self) -> None:
        """Wait until all queued synchronous preference writes are persisted.

        Raises:
            RuntimeError: If called from a different running event loop.
        """
        if self._loop is None or self._write_queue is None:
            with self._cache_lock:
                has_pending_writes = bool(self._pending_writes)
            if has_pending_writes:
                await self.initialize()
            return
        loop = asyncio.get_running_loop()
        if loop is not self._loop:
            if self._loop.is_running():
                raise RuntimeError(
                    "SharedPreferences writes must be flushed on their owning "
                    "event loop."
                )
            await self.initialize()
            return
        await asyncio.sleep(0)
        self._schedule_write()
        writer = self._writer_task
        await self._write_queue.join()
        if writer is not None:
            await asyncio.shield(writer)

    def invalidate_cache(self) -> None:
        """Clear the in-memory preference overlay and temporary cache.

        Call after external replacement of the ``preferences`` table (such as
        backup restore) so subsequent reads load the restored rows from the
        database instead of returning stale process-local overlay values.
        """
        with self._cache_lock:
            self._cache.clear()
            self.temporary_cache.clear()

    async def close(self) -> None:
        """Flush pending writes and stop the temporary-cache scheduler."""
        await self.flush()
        if self._scheduler.running:
            self._scheduler.shutdown(wait=False)

    async def get_async(
        self,
        scope: str,
        scope_id: str,
        key: str,
        default: _VT = None,
    ) -> _VT:
        """获取指定范围和键的偏好设置"""
        await self.initialize()
        if scope_id is None or key is None:
            return default
        with self._cache_lock:
            value = self._cache.get((scope, scope_id, key), _MISSING)
            if value is not _MISSING:
                return _copy_cached(value)
        preference = await self.db_helper.get_preference(scope, scope_id, key)
        if preference is None:
            return default
        return deepcopy(preference.value["val"])

    async def range_get_async(
        self,
        scope: str,
        scope_id: str | None = None,
        key: str | None = None,
    ) -> list[Preference]:
        """获取指定范围的偏好设置
        Note: 返回 Preference 列表，其中的 value 属性是一个 dict，value["val"] 为值。scope_id 和 key 可以为 None，这时返回该范围下所有的偏好设置。
        """
        await self.initialize()
        await self.flush()
        ret = await self.db_helper.get_preferences(scope, scope_id, key)
        return ret

    @overload
    async def session_get(
        self,
        umo: str,
        key: str,
        default: _VT = None,
    ) -> _VT: ...

    @overload
    async def session_get(
        self,
        umo: None,
        key: str,
        default: Any = None,
    ) -> list[Preference]: ...

    @overload
    async def session_get(
        self,
        umo: str,
        key: None,
        default: Any = None,
    ) -> list[Preference]: ...

    @overload
    async def session_get(
        self,
        umo: None,
        key: None,
        default: Any = None,
    ) -> list[Preference]: ...

    async def session_get(
        self,
        umo: str | None,
        key: str | None = None,
        default: _VT = None,
    ) -> _VT | list[Preference]:
        """获取会话范围的偏好设置

        Note: 当 umo 或者 key 为 None，时，返回 Preference 列表，其中的 value 属性是一个 dict，value["val"] 为值。
        """
        if umo is None or key is None:
            return await self.range_get_async("umo", umo, key)
        return await self.get_async("umo", umo, key, default)

    @overload
    async def global_get(self, key: None, default: Any = None) -> list[Preference]: ...

    @overload
    async def global_get(self, key: str, default: _VT = None) -> _VT: ...

    async def global_get(
        self,
        key: str | None,
        default: _VT = None,
    ) -> _VT | list[Preference]:
        """获取全局范围的偏好设置

        Note: 当 scope_id 或者 key 为 None，时，返回 Preference 列表，其中的 value 属性是一个 dict，value["val"] 为值。
        """
        if key is None:
            return await self.range_get_async("global", "global", key)
        return await self.get_async("global", "global", key, default)

    async def put_async(self, scope: str, scope_id: str, key: str, value: Any) -> None:
        """设置指定范围和键的偏好设置"""
        await self.initialize()
        completion = asyncio.get_running_loop().create_future()
        operation: _WriteOperation = (
            "put",
            scope,
            scope_id,
            key,
            deepcopy(value),
            completion,
        )
        self._submit_write(operation)
        await completion

    async def ensure_string(
        self, scope: str, scope_id: str, key: str, value: str
    ) -> None:
        """Wait for persistence of the latest matching string write.

        Args:
            scope: Preference scope.
            scope_id: Identifier within the scope.
            key: Preference key.
            value: String to persist.

        Raises:
            TypeError: If the value is not a string.
        """
        if not isinstance(value, str):
            raise TypeError("Expected a string preference")
        await self.initialize()
        address = (scope, scope_id, key)
        loop = asyncio.get_running_loop()
        with self._cache_lock:
            cached = self._cache.get(address)
            if (
                isinstance(cached, _StringWrite)
                and cached.value == value
                and cached.completion.get_loop() is loop
                and not cached.completion.cancelled()
                and (
                    not cached.completion.done()
                    or cached.completion.exception() is None
                )
            ):
                completion = cached.completion
            else:
                completion = loop.create_future()
                self._submit_write(("put", scope, scope_id, key, value, completion))
                # Every other mutation already replaces or removes this entry.
                self._cache[address] = _StringWrite(value, completion)
        await asyncio.shield(completion)

    async def session_put(self, umo: str, key: str, value: Any) -> None:
        await self.put_async("umo", umo, key, value)

    async def replace_scope_key(
        self, scope: str, key: str, values: dict[str, Any]
    ) -> None:
        """Atomically replace all records for a key within one scope.

        Args:
            scope: Target resource type.
            key: Preference key shared by the records.
            values: Complete mapping of scope IDs to their new values.
        """
        await self.initialize()
        completion = asyncio.get_running_loop().create_future()
        operation: _WriteOperation = (
            "replace_scope_key",
            scope,
            "",
            key,
            deepcopy(values),
            completion,
        )
        self._submit_write(operation)
        await completion

    async def global_put(self, key: str, value: Any) -> None:
        await self.put_async("global", "global", key, value)

    async def remove_async(self, scope: str, scope_id: str, key: str) -> None:
        """删除指定范围和键的偏好设置"""
        await self.initialize()
        completion = asyncio.get_running_loop().create_future()
        operation: _WriteOperation = (
            "remove",
            scope,
            scope_id,
            key,
            None,
            completion,
        )
        self._submit_write(operation)
        await completion

    async def session_remove(self, umo: str, key: str) -> None:
        await self.remove_async("umo", umo, key)

    async def global_remove(self, key: str) -> None:
        """删除全局偏好设置"""
        await self.remove_async("global", "global", key)

    async def clear_async(self, scope: str, scope_id: str) -> None:
        """清空指定范围的所有偏好设置"""
        await self.initialize()
        completion = asyncio.get_running_loop().create_future()
        operation: _WriteOperation = (
            "clear",
            scope,
            scope_id,
            None,
            None,
            completion,
        )
        self._submit_write(operation)
        await completion

    # ====
    # DEPRECATED METHODS
    # ====

    @deprecated(
        version="4.0.0",
        reason="Use get_async() instead. Plugins: use PluginKVStoreMixin.get_kv_data().",
    )
    def get(
        self,
        key: str,
        default: _VT = None,
        scope: str | None = None,
        scope_id: str | None = "",
    ) -> _VT:
        """获取偏好设置（已弃用）"""
        if scope_id == "":
            scope_id = "unknown"
        if scope_id is None or key is None:
            # result = asyncio.run(self.range_get_async(scope, scope_id, key))
            raise ValueError(
                "scope_id and key cannot be None when getting a specific preference.",
            )
        resolved_scope = scope or "unknown"
        resolved_scope_id = scope_id or "unknown"
        with self._cache_lock:
            value = self._cache.get((resolved_scope, resolved_scope_id, key), _MISSING)
            if value is not _MISSING:
                return default if value is None else _copy_cached(value)
        # Overlay miss: fall back to a point query through a dedicated
        # synchronous database connection. This briefly blocks the calling
        # thread (unavoidable for a synchronous API), but never touches the
        # async connection pool, so it cannot deadlock the event loop.
        get_sync = getattr(self.db_helper, "get_preference_sync", None)
        if get_sync is None:
            if not self._warned_sync_read_unsupported:
                self._warned_sync_read_unsupported = True
                logger.warning(
                    "SharedPreferences sync get() is not supported by database "
                    "backend %s; returning the default. Use get_async() instead.",
                    type(self.db_helper).__name__,
                )
            return default
        try:
            stored = get_sync(resolved_scope, resolved_scope_id, key)
        except Exception as exc:
            logger.warning(
                "SharedPreferences sync get() failed for %s/%s/%s: %s",
                resolved_scope,
                resolved_scope_id,
                key,
                exc,
            )
            return default
        if stored is None:
            return default
        value = stored.get("val")
        return default if value is None else deepcopy(value)

    @deprecated(version="4.0.0", reason="Use range_get_async() instead.")
    def range_get(
        self,
        scope: str,
        scope_id: str | None = None,
        key: str | None = None,
    ) -> list[Preference]:
        """Synchronously get preferences matching the supplied range.

        Historical values are loaded on demand through a dedicated synchronous
        database connection, then values written by this process are overlaid to
        preserve immediate read-after-write visibility without startup preload.

        Args:
            scope: Preference scope to query.
            scope_id: Optional identifier within the scope.
            key: Optional preference key.

        Returns:
            Preferences matching the supplied filters.
        """
        get_sync = getattr(self.db_helper, "get_preferences_sync", None)
        if get_sync is None:
            if not self._warned_sync_range_read_unsupported:
                self._warned_sync_range_read_unsupported = True
                logger.warning(
                    "SharedPreferences sync range_get() is not supported by "
                    "database backend %s; returning process-local values only. "
                    "Use range_get_async() instead.",
                    type(self.db_helper).__name__,
                )
            persisted: list[Preference] = []
        else:
            try:
                persisted = get_sync(scope, scope_id, key)
            except Exception as exc:
                logger.warning(
                    "SharedPreferences sync range_get() failed for %s/%s/%s: %s",
                    scope,
                    scope_id,
                    key,
                    exc,
                )
                persisted = []

        values = {
            (preference.scope, preference.scope_id, preference.key): preference
            for preference in persisted
        }
        with self._cache_lock:
            for (cache_scope, cache_scope_id, cache_key), value in self._cache.items():
                if (
                    cache_scope == scope
                    and (scope_id is None or cache_scope_id == scope_id)
                    and (key is None or cache_key == key)
                ):
                    values[(cache_scope, cache_scope_id, cache_key)] = Preference(
                        scope=cache_scope,
                        scope_id=cache_scope_id,
                        key=cache_key,
                        value={"val": _copy_cached(value)},
                    )
        return list(values.values())

    @deprecated(
        version="4.0.0",
        reason="Use put_async() instead. Plugins: use PluginKVStoreMixin.put_kv_data().",
    )
    def put(
        self, key, value, scope: str | None = None, scope_id: str | None = None
    ) -> None:
        """设置偏好设置（已弃用）"""
        operation: _WriteOperation = (
            "put",
            scope or "unknown",
            scope_id or "unknown",
            key,
            deepcopy(value),
            None,
        )
        self._submit_write(operation)

    @deprecated(
        version="4.0.0",
        reason="Use remove_async() instead. Plugins: use PluginKVStoreMixin.delete_kv_data().",
    )
    def remove(
        self, key, scope: str | None = None, scope_id: str | None = None
    ) -> None:
        """删除偏好设置（已弃用）"""
        operation: _WriteOperation = (
            "remove",
            scope or "unknown",
            scope_id or "unknown",
            key,
            None,
            None,
        )
        self._submit_write(operation)

    @deprecated(version="4.0.0", reason="Use clear_async() instead.")
    def clear(self, scope: str | None = None, scope_id: str | None = None) -> None:
        """清空偏好设置（已弃用）"""
        operation: _WriteOperation = (
            "clear",
            scope or "unknown",
            scope_id or "unknown",
            None,
            None,
            None,
        )
        self._submit_write(operation)
