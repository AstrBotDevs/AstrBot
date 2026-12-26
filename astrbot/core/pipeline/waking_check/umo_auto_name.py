from __future__ import annotations

import asyncio
from collections import OrderedDict
from typing import TYPE_CHECKING

from astrbot import logger
from astrbot.core.umo_alias import get_event_auto_name, normalize_umo_name

if TYPE_CHECKING:
    from astrbot.core.db import Database
    from astrbot.core.platform.astr_message_event import AstrMessageEvent

MAX_UMO_AUTO_NAME_CACHE_SIZE = 10_000


class UmoAutoNameRecorder:
    """Persist changed session and sender names without blocking waking."""

    def __init__(
        self,
        db_helper: Database | None,
        config_id: str,
    ) -> None:
        """Initialize the bounded cache and background writer state.

        Args:
            db_helper: Database used to persist automatic names.
            config_id: Pipeline configuration identifier used in the task name.
        """
        self.db_helper = db_helper
        self.config_id = config_id
        self._cache: OrderedDict[str, str] = OrderedDict()
        self._pending: OrderedDict[str, tuple[str, str]] = OrderedDict()
        self._sender_cache: OrderedDict[tuple[str, str], str] = OrderedDict()
        self._sender_pending: OrderedDict[tuple[str, str], tuple[str, str]] = (
            OrderedDict()
        )
        self._writer_task: asyncio.Task[None] | None = None

    def schedule(self, event: AstrMessageEvent) -> None:
        """Queue changed session and sender names from an awakened event.

        Args:
            event: Awakened event containing the UMO and display metadata.
        """
        if self.db_helper is None or event.event_kind != "message":
            return

        umo = event.unified_msg_origin
        auto_name = get_event_auto_name(event, fallback_to_id=False)
        sender_id = str(event.get_sender_id() or "")
        sender_name = normalize_umo_name(event.get_sender_name())
        # Sender changes must be recorded even when the group name is unchanged.
        if auto_name:
            self._queue_name(self._cache, self._pending, umo, sender_id, auto_name)
        if sender_id:
            self._queue_name(
                self._sender_cache,
                self._sender_pending,
                (umo, sender_id),
                sender_id,
                sender_name,
            )

        if (self._pending or self._sender_pending) and (
            self._writer_task is None or self._writer_task.done()
        ):
            task = asyncio.create_task(
                self._flush(),
                name=f"umo_auto_name_writer:{self.config_id}",
            )
            self._writer_task = task
            task.add_done_callback(self._on_writer_done)

    @staticmethod
    def _queue_name[Key](
        cache: OrderedDict[Key, str],
        pending: OrderedDict[Key, tuple[str, str]],
        key: Key,
        sender_id: str,
        name: str,
    ) -> None:
        """Keep the latest name and queue entry under the same typed identity."""
        cached_name = cache.get(key)
        if cached_name == name or (not name and cached_name):
            cache.move_to_end(key)
            return

        cache[key] = name
        cache.move_to_end(key)
        if len(cache) > MAX_UMO_AUTO_NAME_CACHE_SIZE:
            cache.popitem(last=False)

        pending[key] = (sender_id, name)
        pending.move_to_end(key)
        if len(pending) > MAX_UMO_AUTO_NAME_CACHE_SIZE:
            dropped_key, (_, dropped_name) = pending.popitem(last=False)
            if cache.get(dropped_key) == dropped_name:
                cache.pop(dropped_key, None)

    async def _flush(self) -> None:
        """Persist queued names sequentially, coalescing changes per identity."""
        if self.db_helper is None:
            return

        try:
            while self._pending or self._sender_pending:
                if self._pending:
                    key, (sender_id, name) = self._pending.popitem(last=False)
                else:
                    key, (sender_id, name) = self._sender_pending.popitem(last=False)
                umo = key[0] if isinstance(key, tuple) else key
                try:
                    async with self.db_helper.write() as uow:
                        if isinstance(key, tuple):
                            await uow.umo.upsert_sender(
                                umo=umo, sender_id=sender_id, sender_name=name
                            )
                        else:
                            await uow.umo.upsert_auto_name(
                                umo=umo, creator_sender_id=sender_id, auto_name=name
                            )
                except Exception as exc:
                    logger.warning(
                        "Failed to persist session or sender name for %s: %s",
                        key,
                        exc,
                    )
                    if isinstance(key, tuple):
                        if (
                            key not in self._sender_pending
                            and self._sender_cache.get(key) == name
                        ):
                            self._sender_cache.pop(key, None)
                    elif key not in self._pending and self._cache.get(key) == name:
                        self._cache.pop(key, None)
        finally:
            self._writer_task = None

    @staticmethod
    def _on_writer_done(task: asyncio.Task[None]) -> None:
        """Expose unexpected writer failures.

        Args:
            task: Completed automatic-name writer task.
        """
        if task.cancelled():
            return
        exc = task.exception()
        if exc is not None:
            logger.error("UMO automatic-name writer failed.", exc_info=exc)
