from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import mimetypes
import os
import re
import shutil
import stat
import tempfile
import time
import uuid
from collections.abc import Iterator, Mapping
from contextlib import ExitStack, contextmanager
from contextvars import Context, ContextVar
from datetime import timedelta
from ipaddress import ip_address
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from urllib.request import url2pathname

import aiohttp
from astrbot_plugin.assets import AssetRef
from astrbot_plugin.errors import (
    CapabilityDenied,
    InvalidRequest,
    NotFound,
    RateLimited,
)
from astrbot_plugin.events import MessageEvent
from astrbot_plugin.file_transfer import FileTicket, TransferDirectory, snapshot_file

from astrbot.core import logger
from astrbot.core.platform.astr_message_event import (
    AstrMessageEvent,
    current_message_event,
)
from astrbot.core.star.sdk_bridge.asset_paths import plugin_asset_dir
from astrbot.core.utils.astrbot_path import get_astrbot_temp_path
from astrbot.core.utils.media_utils import (
    EventMedia,
    MediaReference,
    detect_image_mime_type_async,
)

_MEDIA_EVENT: ContextVar[AstrMessageEvent | None] = ContextVar("sdk_media_event")

# Reloading a plugin must not collect assets from an active event in this Host.
_HOST_ID = uuid.uuid4().hex
# There can be several stores for a path over its lifetime, but only one timer.
_EXPIRY_TIMERS: dict[Path, asyncio.TimerHandle] = {}
_CALL_FILES: ContextVar[ExitStack | None] = ContextVar("sdk_call_files", default=None)
_CHUNK_BYTES = 256 * 1024
_MAX_ASSET_BYTES = 50 * 1024 * 1024
_MAX_TOTAL_BYTES = 256 * 1024 * 1024
_PENDING_TTL_SECONDS = 3600
_DOWNLOAD_CLAIM_SECONDS = 60


class _MediaConnector(aiohttp.TCPConnector):
    """Check the actual connection addresses, including redirects and IP literals."""

    async def _resolve_host(self, host: str, port: int, traces=None):
        addresses = await super()._resolve_host(host, port, traces)
        for address in addresses:
            ip = ip_address(address["host"])
            ip = getattr(ip, "ipv4_mapped", None) or ip
            if not ip.is_global or ip.is_multicast:
                raise InvalidRequest("media URL must resolve to a public address")
        return addresses


def _checked_media_path(media: EventMedia) -> Path:
    """Check the original file identity before lending a path to a reader.

    Args:
        media: Registered file or resolved input within the current event.

    Returns:
        The resolved Core path, never a path supplied by the Runner.

    Raises:
        InvalidRequest: The input is unavailable, replaced or modified.
        RateLimited: The file exceeds the transfer limit.
    """
    path = media.path
    if path is None:
        raise InvalidRequest("event asset has not been prepared")
    try:
        info = path.lstat()
    except OSError:
        raise InvalidRequest("media file is unavailable") from None
    original = media.local_stat
    if not stat.S_ISREG(info.st_mode) or (
        original is not None
        and (
            not os.path.samestat(info, original)
            or info.st_size != original.st_size
            or info.st_mtime_ns != original.st_mtime_ns
        )
    ):
        raise InvalidRequest("media file has changed")
    if info.st_size > _MAX_ASSET_BYTES:
        raise RateLimited("asset exceeds the single-file size limit")
    media.local_stat = info
    return path


def _inline_chunks(source: str) -> Iterator[bytes]:
    """Decode inline media a bounded block at a time.

    Args:
        source: Base64 text or an inline data URI.

    Yields:
        Decoded binary blocks.

    Raises:
        InvalidRequest: The input is not valid inline media.
        RateLimited: The input exceeds the per-file limit.
    """
    if source.startswith(("http://", "https://")):
        raise InvalidRequest("download remote media before synchronous use")
    start = source.index(",") + 1 if source.startswith("data:") else 0
    if source.startswith("base64://"):
        start = len("base64://")
    if start and len(source) - start > ((_MAX_ASSET_BYTES + 2) // 3) * 4:
        raise RateLimited("asset exceeds the single-file size limit")
    # Keep slices aligned to four encoded characters. Padding is valid
    # only at the end of the original payload, never between blocks.
    block = 512 * 1024
    carry = ""
    size = 0
    for offset in range(start, len(source), block):
        payload = source[offset : offset + block]
        if not start:
            # Agent InlineMedia may contain MIME line breaks. Keep the
            # last quartet until EOF in case only whitespace follows it.
            payload = carry + "".join(payload.split())
            if offset + block < len(source):
                cut = max(0, (len(payload) - 1) // 4 * 4)
                payload, carry = payload[:cut], payload[cut:]
        if offset + block < len(source) and "=" in payload:
            raise InvalidRequest("invalid base64 media")
        try:
            decoded = base64.b64decode(
                payload + "=" * (-len(payload) % 4), validate=True
            )
        except ValueError:
            raise InvalidRequest("invalid base64 media") from None
        size += len(decoded)
        if size > _MAX_ASSET_BYTES:
            raise RateLimited("asset exceeds the single-file size limit")
        yield decoded


class AssetStore:
    """Filesystem-backed asset store namespaced per plugin."""

    def __init__(self, root: Path, plugin_id: str) -> None:
        """Initialize the store.

        Args:
            root: Asset root directory shared by all plugins.
            plugin_id: Owning plugin; every asset lives below its namespace.
        """
        self._plugin_id = plugin_id
        self._root = root
        self._dir = plugin_asset_dir(root, plugin_id)
        self._history_dir = self._dir / ".history"
        self._pending_dir = self._dir / "pending"
        # Core records store paths. Do not move existing history or infer
        # ownership from a flattened directory shared by multiple plugin IDs.
        self._legacy_dir = root / plugin_id.replace("/", "_")
        self._legacy_history = (
            root / ".history" / hashlib.sha256(plugin_id.encode()).hexdigest()
        )
        self._legacy_uploads: dict[str, Path] = {}
        for directory in (self._pending_dir, self._history_dir):
            if directory.is_symlink() or directory.is_junction():
                raise ValueError("Unexpected link in plugin asset directory")
        self._pending_dir.mkdir(parents=True, exist_ok=True)

        self._pending: dict[str, dict[str, Any]] = {}
        # Staged uploads and reader links cannot survive their Host process.
        # A plugin reload in this process may still have an active reader.
        for part in self._pending_dir.iterdir():
            if (
                part.name.startswith(("up_", "read_"))
                and part.suffix in {".part", ".json", ".bin"}
                and not part.stem.endswith(f"_{_HOST_ID}")
            ):
                part.unlink(missing_ok=True)
        # Restore timers and account for owned uploads from the previous layout.
        for path, meta in self._owned_uploads(root, plugin_id):
            if meta.get("event_host", _HOST_ID) != _HOST_ID:
                self._delete(path)
                continue
            if path.parent == self._legacy_dir:
                self._legacy_uploads[path.stem] = path
            if "expires_at" in meta:
                self._schedule(path, meta["expires_at"])

    @staticmethod
    def _owned_uploads(root: Path, plugin_id: str) -> Iterator[tuple[Path, dict]]:
        """Find only verified uploads, excluding history and active transfers.

        Args:
            root: Host asset root shared by all plugins.
            plugin_id: Exact owner ID, including the author/name separator.

        Yields:
            Regular files and their matching ownership descriptors.
        """
        try:
            current = plugin_asset_dir(root, plugin_id)
        except ValueError:
            return
        for directory in (current, root / plugin_id.replace("/", "_")):
            if (
                directory.is_symlink()
                or directory.is_junction()
                or not directory.is_dir()
            ):
                continue
            for descriptor in directory.glob("ast_*.json"):
                path = descriptor.with_suffix(".bin")
                if (
                    not re.fullmatch(r"ast_[0-9a-f]{16}\.json", descriptor.name)
                    or descriptor.is_symlink()
                    or not descriptor.is_file()
                    or path.is_symlink()
                    or (path.exists() and not path.is_file())
                ):
                    continue
                try:
                    meta = json.loads(descriptor.read_text(encoding="utf-8"))
                except (OSError, ValueError, RecursionError):
                    continue
                if isinstance(meta, dict) and meta.get("owner") == plugin_id:
                    yield path, meta

    @staticmethod
    def cleanup_plugin_assets(root: Path, plugin_id: str) -> None:
        """Remove owned uploads without touching retained history or pending reads.

        Args:
            root: Host asset root shared by all plugins.
            plugin_id: Full plugin ID whose files should be removed.
        """
        for path, meta in AssetStore._owned_uploads(root, plugin_id):
            if meta.get("event_host") == _HOST_ID:
                # The current event still owns delivery and cleanup.
                continue
            try:
                AssetStore._delete(path)
            except OSError as exc:
                logger.warning("Failed to remove SDK asset %s: %s", path, exc)

    @staticmethod
    @contextmanager
    def call_scope(
        event: AstrMessageEvent | None = None, *, result: bool = False
    ) -> Iterator[None]:
        """Restrict an RPC to its caller's event and protect temporary uploads.

        Args:
            event: Live source looked up by the Host, or None for background calls.
            result: Keep outgoing files until the platform has sent the result.
        """
        with ExitStack() as files:
            source = _MEDIA_EVENT.set(event)
            token = _CALL_FILES.set(None if result else files)
            try:
                yield
            finally:
                _CALL_FILES.reset(token)
                _MEDIA_EVENT.reset(source)

    def lazy_media(
        self,
        event: AstrMessageEvent,
        source: str | Path,
        *,
        media_type: str | None = None,
        filename: str | None = None,
        trusted_local: bool = False,
    ) -> AssetRef:
        """Register media without reading, downloading or decoding it.

        Args:
            event: Owner of the reference and its eventual file.
            source: Media URL, inline data or Core-managed file.
            media_type: Optional MIME type.
            filename: Optional display name.
            trusted_local: Set only for a file prepared by Core, never raw history.

        Returns:
            The same reference for all consumers of this event and source.

        Raises:
            InvalidRequest: The source is malformed or an untrusted file.
        """
        local_stat = None
        if isinstance(source, str) and source.startswith("data:"):
            header = re.match(r"data:([^;,]{0,96})(?:;[^,]{0,128})?;base64,", source)
            if not header:
                raise InvalidRequest("expected base64 media")
            media_type = media_type or header[1] or None
        elif isinstance(source, Path) or (
            not source.startswith(("base64://", "https://", "http://"))
            # Third-party runtimes also supply unprefixed base64 images.
            and not re.fullmatch(r"[a-zA-Z0-9+/]{48,}={0,2}", source)
        ):
            if isinstance(source, str) and source.startswith("file://"):
                url = urlsplit(source)
                if url.netloc:
                    raise InvalidRequest("unsupported media location")
                source = url2pathname(url.path)
            path = Path(source)
            managed = path.parent in (
                self._dir,
                self._history_dir,
                self._legacy_dir,
                self._legacy_dir / "retained",
            ) and re.fullmatch(r"ast_[0-9a-f]{16}\.bin", path.name)
            history = path.parent in (
                self._history_dir,
                self._legacy_history,
            ) and re.fullmatch(r"[0-9a-f]{32}\.bin", path.name)
            if (
                not trusted_local
                and not history
                and not managed
                and str(source) not in getattr(event, "_temporary_local_files", ())
            ):
                raise InvalidRequest("untrusted media path")
            try:
                local_stat = path.lstat()
                if not stat.S_ISREG(local_stat.st_mode):
                    raise InvalidRequest("expected a regular media file")
                source = path.resolve(strict=True)
                root = self._root.resolve()
                if (
                    history or managed
                ) and source.parent != root / path.parent.relative_to(self._root):
                    raise InvalidRequest("untrusted media path")
                if managed:
                    # A retained upload still needs a matching live descriptor.
                    original, meta = self._lookup(source.stem)
                    if meta.get("owner") != self._plugin_id or not os.path.samestat(
                        original.lstat(), local_stat
                    ):
                        raise InvalidRequest("untrusted media path")
                    filename = filename or meta.get("filename")
                    media_type = media_type or meta.get("media_type")
                elif (
                    not history
                    and source.is_relative_to(root)
                    and source.parent != root
                ):
                    # A later hook may see an attachment explicitly published
                    # on this event, never arbitrary files in a plugin directory.
                    result = event._media.get(str(source))
                    if (
                        not trusted_local
                        or result is None
                        or not result.published
                        or result.local_stat is None
                        or not os.path.samestat(result.local_stat, local_stat)
                    ):
                        raise InvalidRequest("untrusted media path")
            except (OSError, ValueError, RuntimeError, CapabilityDenied):
                raise InvalidRequest("media file is unavailable") from None
            filename = filename or source.name
        # Verify ownership before consulting the cache, including for raw history.
        entry = event._media.register(
            str(source), preserve_on_handoff=not isinstance(source, Path)
        )
        if isinstance(source, Path) and entry.path is None:
            event._media.bind(entry, source, media_type)
        if entry.reference is None:
            entry.local_stat = local_stat
            if filename and not media_type:
                media_type = mimetypes.guess_type(filename)[0]
        ref = event._media.expose(entry, filename=filename, media_type=media_type)
        return AssetRef(
            id=ref.id, filename=ref.filename, media_type=ref.media_type, size=ref.size
        )

    @staticmethod
    def share_wait_media(
        event: AstrMessageEvent, parent: AstrMessageEvent, message: MessageEvent
    ) -> None:
        """Pass only the matched message's media to the waiting handler.

        Args:
            event: Short-lived event being intercepted.
            parent: Original event that owns the waiting handler.
            message: Public response delivered to the waiter.
        """
        stack = list(message.message.chain)
        while stack:
            part = stack.pop()
            stack.extend(getattr(part, "chain", ()) or ())
            stack.extend(getattr(part, "nodes", ()) or ())
            stack.extend(getattr(part, "content", ()) or ())
            ref = getattr(part, "source", None)
            if not isinstance(ref, AssetRef):
                continue
            media = event._media.references.get(ref.id)
            if media is None:
                continue
            parent._media.expose(media)
            path = media.path
            if path is not None:
                for tracked in tuple(event._temporary_local_files):
                    if Path(tracked).resolve() == path:
                        event.untrack_temporary_local_file(tracked)
                        parent.track_temporary_local_file(tracked)

    @staticmethod
    def _event_asset(
        asset_id: str,
    ) -> tuple[AstrMessageEvent, EventMedia, MediaReference]:
        """Look up a reference strictly within the active Host event.

        Args:
            asset_id: Opaque ID from an SDK request.

        Returns:
            Event, its media entry and the original public reference.

        Raises:
            CapabilityDenied: The event is inactive or does not own the asset.
        """
        event = _MEDIA_EVENT.get(current_message_event.get())
        if event is not None:
            media = event._media.references.get(asset_id)
            if media is not None and media.reference is not None:
                return event, media, media.reference
        raise CapabilityDenied("unknown or expired event asset")

    async def materialize(self, asset_id: str) -> None:
        """Prepare an input once for all SDK and Core readers of this event.

        Args:
            asset_id: Event reference or an already stored upload.
        """
        if not asset_id.startswith("evt_"):
            return
        event, media, ref = self._event_asset(asset_id)
        async with media.lock:
            if media.path is not None:
                _checked_media_path(media)
                return
            source = media.source
            directory = Path(get_astrbot_temp_path()).resolve()
            directory.mkdir(exist_ok=True, parents=True)
            with tempfile.NamedTemporaryFile(
                dir=directory, prefix="media_sdk_", delete=False
            ) as writer:
                path = Path(writer.name)
            try:
                if source.startswith(("http://", "https://")):
                    async with (
                        aiohttp.ClientSession(
                            connector=_MediaConnector(),
                            timeout=aiohttp.ClientTimeout(total=30),
                            auto_decompress=False,
                            headers={"Accept-Encoding": "identity"},
                        ) as session,
                        session.get(source) as response,
                    ):
                        response.raise_for_status()
                        if (response.content_length or 0) > _MAX_ASSET_BYTES:
                            raise RateLimited(
                                "asset exceeds the single-file size limit"
                            )
                        with path.open("wb") as writer:
                            async for chunk in response.content.iter_chunked(
                                _CHUNK_BYTES
                            ):
                                if writer.tell() + len(chunk) > _MAX_ASSET_BYTES:
                                    raise RateLimited(
                                        "asset exceeds the single-file size limit"
                                    )
                                await asyncio.to_thread(writer.write, chunk)
                else:
                    with path.open("wb") as writer:
                        task = asyncio.create_task(
                            asyncio.to_thread(writer.writelines, _inline_chunks(source))
                        )
                        try:
                            await asyncio.shield(task)
                        except asyncio.CancelledError:
                            await task
                            raise
                mime = ref.media_type or await detect_image_mime_type_async(
                    path, default_mime_type=None
                )
                if self._event_asset(asset_id)[1] is not media:
                    raise CapabilityDenied("media event has expired")
                if mime and (suffix := mimetypes.guess_extension(mime)):
                    path = path.rename(path.with_suffix(suffix))
                media.local_stat = path.lstat()
                event.track_temporary_local_file(str(path))
                event._media.bind(media, path, mime)
            except BaseException as exc:
                path.unlink(missing_ok=True)
                if isinstance(
                    exc, (TimeoutError, aiohttp.ClientError, OSError, ValueError)
                ):
                    raise InvalidRequest("unable to prepare event media") from None
                raise

    def validate_reference(self, asset: AssetRef) -> None:
        """Check the caller's access to an attachment without reading its bytes.

        Args:
            asset: Event media or an owned upload.

        Raises:
            CapabilityDenied: If the reference is expired or belongs to another plugin.
        """
        if asset.id.startswith("evt_"):
            self._event_asset(asset.id)
        else:
            self._lookup(asset.id)

    async def resolve_input(
        self,
        asset: AssetRef,
        *,
        retain: bool = False,
        until_close: ExitStack | None = None,
    ) -> Path:
        """Materialize only the attachment consumed by the current operation.

        Args:
            asset: Plugin-owned upload or active event reference.
            retain: Keep a durable path for history or independent turns.
            until_close: Borrow an input for a temporary session across RPC calls.

        Returns:
            A validated local file with the requested lifetime.
        """
        await self.materialize(asset.id)
        return self.resolve(asset, retain=retain, until_close=until_close)

    async def resolve_result(self, asset: AssetRef) -> Path:
        """Expose a published upload to downstream hooks on the same event.

        Args:
            asset: An explicit attachment in the outgoing chain.

        Returns:
            A validated file for the platform adapter.
        """
        path = await self.resolve_input(asset)
        event = _MEDIA_EVENT.get(current_message_event.get())
        if event is not None and not asset.id.startswith("evt_"):
            entry = event._media.register(str(path.resolve()))
            entry.local_stat = path.lstat()
            entry.published = True
            event._media.expose(
                entry, filename=asset.filename, media_type=asset.media_type
            )
        return path

    def resolve(
        self,
        asset: AssetRef,
        *,
        retain: bool = False,
        until_close: ExitStack | None = None,
    ) -> Path:
        """Resolve an asset and protect consumers that may outlive its reference.

        Args:
            asset: Plugin-owned attachment.
            retain: Preserve the path for Core history or an independent turn.
            until_close: Release the borrowed path when this scope closes.

        Returns:
            A stable path for the operation, event, or Core record.
        """
        path, meta = self._lookup(asset.id)
        if retain:
            if path.parent in (self._history_dir, self._legacy_history):
                return path
            if (
                self._history_dir.resolve()
                != self._root.resolve() / self._history_dir.relative_to(self._root)
            ):
                raise InvalidRequest("untrusted media history path")
            self._history_dir.mkdir(exist_ok=True)
            if asset.id.startswith("evt_"):
                # Event media may only be borrowed until the event finishes.
                target = self._history_dir / f"{uuid.uuid4().hex}.bin"
                if (files := _CALL_FILES.get()) is not None:

                    def discard_failed_write(exc_type, _exc, _tb):
                        if exc_type is not None:
                            target.unlink(missing_ok=True)

                    files.push(discard_failed_write)
            else:
                target = self._history_dir / path.name
                if target.is_symlink():
                    raise InvalidRequest("untrusted media history path")
                if target.is_file():
                    return target
        elif until_close is not None:
            target = self._pending_dir / f"read_{uuid.uuid4().hex}_{_HOST_ID}.bin"
            until_close.callback(target.unlink, missing_ok=True)
        elif "expires_at" in meta or "event_host" in meta:
            # A timer can expire while an adapter or provider is awaiting I/O.
            files = _CALL_FILES.get()
            event = _MEDIA_EVENT.get(current_message_event.get())
            if files is None and (event is None or "event_host" in meta):
                return path
            target = self._pending_dir / f"read_{uuid.uuid4().hex}_{_HOST_ID}.bin"
            if files is not None:
                files.callback(target.unlink, missing_ok=True)
            elif event is not None:
                event.track_temporary_local_file(str(target))
        else:
            return path
        try:
            target.hardlink_to(path)
        except OSError:
            try:
                shutil.copyfile(path, target)
            except OSError:
                target.unlink(missing_ok=True)
                raise
        return target

    def stat(self, asset_id: str) -> dict[str, Any]:
        """Read asset metadata."""
        path, meta = self._lookup(asset_id)
        return {
            "size": path.stat().st_size,
            "media_type": meta.get("media_type"),
            "filename": meta.get("filename"),
        }

    def read(self, asset_id: str, offset: int, length: int) -> bytes:
        """Read one byte range of an asset."""
        if offset < 0 or not 0 < length <= _CHUNK_BYTES:
            raise InvalidRequest("invalid asset read range")
        path, _ = self._lookup(asset_id)
        with path.open("rb") as handle:
            if asset_id.startswith("evt_"):
                _, media, _ = self._event_asset(asset_id)
                if media.local_stat is None or not os.path.samestat(
                    media.local_stat, os.fstat(handle.fileno())
                ):
                    raise InvalidRequest("media file has changed")
            handle.seek(offset)
            return handle.read(length)

    def put(
        self,
        data: bytes | Path,
        *,
        filename: str | None,
        media_type: str | None,
        ttl_seconds: float | None = None,
        event: AstrMessageEvent | None = None,
    ) -> AssetRef:
        """Commit bytes or a completed upload and bind its cleanup to the Host.

        Args:
            data: Inline payload or a staged file owned by this store.
            filename: Display name, never used to construct a path.
            media_type: Declared media type.
            ttl_seconds: Time after commit until the asset expires.
            event: Event that owns the file until delivery completes.

        Returns:
            A plugin-scoped asset reference.
        """
        size = len(data) if isinstance(data, bytes) else data.stat().st_size
        self._check_quota(size)
        asset_id = f"ast_{uuid.uuid4().hex[:16]}"
        path = self._dir / f"{asset_id}.bin"
        meta = {
            "owner": self._plugin_id,
            "filename": filename,
            "media_type": media_type,
        }
        if event is not None:
            meta["event_host"] = _HOST_ID
        elif ttl_seconds is not None:
            meta["expires_at"] = time.time() + ttl_seconds
        try:
            if isinstance(data, bytes):
                path.write_bytes(data)
            else:
                data.replace(path)
            path.with_suffix(".json").write_text(json.dumps(meta), encoding="utf-8")
            if event is not None:
                event.track_temporary_local_file(str(path))
                event.track_temporary_local_file(str(path.with_suffix(".json")))
            elif ttl_seconds is not None:
                self._schedule(path, meta["expires_at"])
        except Exception:
            self._delete(path)
            raise
        return AssetRef(
            id=asset_id, filename=filename, media_type=media_type, size=size
        )

    def release(self, asset_id: str, event: AstrMessageEvent | None = None) -> None:
        """Release an upload after a pending reply can consume it.

        Args:
            asset_id: Reference owned by this installation.
            event: Current Host event, if called from a handler.

        Raises:
            CapabilityDenied: The reference is foreign or predates ownership records.
        """
        if asset_id.startswith("evt_"):
            self._event_asset(asset_id)
            return  # Borrowers cannot release a shared event file.
        path, meta = self._lookup(asset_id)
        if "owner" not in meta:
            raise CapabilityDenied("legacy assets may still belong to Core history")
        if "event_host" in meta:
            return
        if event is None:
            self._delete(path)
        else:
            # A handler may return a reply after its async context manager exits.
            meta.pop("expires_at", None)
            meta["event_host"] = _HOST_ID
            path.with_suffix(".json").write_text(json.dumps(meta), encoding="utf-8")
            if timer := _EXPIRY_TIMERS.pop(path, None):
                timer.cancel()
            event.track_temporary_local_file(str(path))
            event.track_temporary_local_file(str(path.with_suffix(".json")))

    def _schedule(self, path: Path, expires_at: float) -> None:
        """Recover an expiry timer or collect an already expired file."""
        delay = expires_at - time.time()
        if delay <= 0:
            self._delete(path)
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            # Synchronous store access still enforces expiry in _lookup.
            return
        if previous := _EXPIRY_TIMERS.pop(path, None):
            previous.cancel()
        # A long deadline must not keep the invocation's context alive.
        _EXPIRY_TIMERS[path] = loop.call_later(
            delay, self._delete, path, context=Context()
        )

    @staticmethod
    def _delete(path: Path) -> None:
        """Remove a validated Host asset and cancel any pending expiry."""
        if timer := _EXPIRY_TIMERS.pop(path, None):
            timer.cancel()
        path.unlink(missing_ok=True)
        path.with_suffix(".json").unlink(missing_ok=True)

    def begin_pending(self, meta: dict[str, Any]) -> str:
        """Reserve quota and keep the upload scoped to this Runner connection."""
        size = meta.get("size")
        if type(size) is not int or size < 0:
            raise InvalidRequest("invalid upload size")
        self._check_quota(size)
        upload_id = f"up_{uuid.uuid4().hex[:16]}"
        part = self._pending_dir / f"{upload_id}_{_HOST_ID}.part"
        if meta.get("ticket") is None and "retain_id" not in meta:
            part.touch(exist_ok=False)
        self._pending[upload_id] = {**meta, "seq": 0, "part": part}
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return upload_id
        self._pending[upload_id]["timer"] = loop.call_later(
            _PENDING_TTL_SECONDS, self.abort_pending, upload_id, context=Context()
        )
        return upload_id

    def append_pending(self, upload_id: str, seq: int, data: bytes) -> None:
        """Reject out-of-order chunks and data beyond the reserved size."""
        meta = self._pending.get(upload_id)
        if meta is None:
            raise NotFound(f"unknown upload: {upload_id}")
        part = meta["part"]
        if (
            meta.get("committing")
            or meta.get("ticket") is not None
            or seq != meta["seq"]
            or not 0 < len(data) <= _CHUNK_BYTES
            or part.stat().st_size + len(data) > meta["size"]
        ):
            self.abort_pending(upload_id)
            raise InvalidRequest("invalid upload sequence or size")
        with part.open("ab") as handle:
            handle.write(data)
        meta["seq"] += 1

    async def commit_pending(self, upload_id: str) -> AssetRef:
        """Commit a complete upload, removing its staging file even on error."""
        meta = self._pending.get(upload_id)
        if meta is None or meta.get("committing"):
            raise NotFound(f"unknown upload: {upload_id}")
        meta["committing"] = True
        part = meta["part"]
        try:
            if ticket := meta.get("ticket"):
                # Keep the reservation while copying. The event or connection
                # may expire before the private snapshot finishes.
                await ticket.snapshot(part, meta["size"])
            elif source_id := meta.get("retain_id"):
                # A platform may overwrite its file after delivery. Snapshot the
                # validated reader instead of moving or hard-linking the source.
                path, _ = self._lookup(source_id)
                expected = path.lstat()
                with path.open("rb") as reader:
                    if not os.path.samestat(expected, os.fstat(reader.fileno())):
                        raise InvalidRequest("media file has changed")
                    await snapshot_file(reader, part, meta["size"])
                self._lookup(source_id)  # Recheck ownership and expiry after I/O.
            if self._pending.get(upload_id) is not meta:
                raise NotFound("upload expired during handoff")
            if part.stat().st_size != meta["size"]:
                raise InvalidRequest("uploaded size does not match declaration")
            self._pending.pop(upload_id)
            return self.put(
                part,
                filename=meta.get("filename"),
                media_type=meta.get("media_type"),
                event=meta.get("event"),
                ttl_seconds=meta.get("ttl_seconds"),
            )
        finally:
            self._pending.pop(upload_id, None)
            if timer := meta.get("timer"):
                timer.cancel()
            if ticket := meta.get("ticket"):
                ticket.discard()
            part.unlink(missing_ok=True)

    def abort_pending(self, upload_id: str) -> None:
        """Discard only a pending upload belonging to this connection."""
        if meta := self._pending.pop(upload_id, None):
            if meta.get("committing"):
                return  # The active commit owns both files until its worker returns.
            if ticket := meta.get("ticket"):
                ticket.discard()
            if timer := meta.get("timer"):
                timer.cancel()
            meta["part"].unlink(missing_ok=True)

    def abort_all_pending(self, source_token: str | None = None) -> None:
        """Discard unfinished transfers on invocation end or Runner disconnect."""
        for upload_id, meta in list(self._pending.items()):
            if source_token is None or meta.get("source_token") == source_token:
                self.abort_pending(upload_id)

    def _lookup(self, asset_id: str) -> tuple[Path, dict[str, Any]]:
        if asset_id.startswith("evt_"):
            _, media, ref = self._event_asset(asset_id)
            return _checked_media_path(media), {
                "media_type": ref.media_type or media.mime_type,
                "filename": ref.filename,
            }
        safe = _safe_name(asset_id)
        path = self._dir / f"{safe}.bin"
        if not path.exists() and safe in self._legacy_uploads:
            path = self._legacy_uploads[safe]
        meta_path = path.with_suffix(".json")
        if (
            path.parent.resolve()
            != self._root.resolve() / path.parent.relative_to(self._root)
            or path.is_symlink()
            or not path.is_file()
            or meta_path.is_symlink()
            or not meta_path.is_file()
        ):
            raise CapabilityDenied(f"unknown or foreign asset: {asset_id}")
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        if not isinstance(meta, dict) or meta.get("owner") != self._plugin_id:
            raise CapabilityDenied(f"unknown or foreign asset: {asset_id}")
        if "expires_at" in meta and meta["expires_at"] <= time.time():
            self._delete(path)
            raise CapabilityDenied(f"expired asset: {asset_id}")
        return path, meta

    def _check_quota(self, incoming: int) -> None:
        if incoming > _MAX_ASSET_BYTES:
            raise RateLimited("asset exceeds the single-file size limit")
        # A retained link and its live SDK reference share a single quota entry.
        sizes = {path.name: path.stat().st_size for path in self._dir.glob("*.bin")}
        sizes.update(
            (path.name, path.stat().st_size)
            for path in self._history_dir.glob("ast_*.bin")
        )
        sizes.update(
            (path.name, path.stat().st_size)
            for path in self._legacy_uploads.values()
            if path.is_file()
        )
        total = sum(sizes.values())
        total += sum(meta["size"] for meta in self._pending.values())
        if total + incoming > _MAX_TOTAL_BYTES:
            raise RateLimited("plugin asset quota exceeded")


def _safe_name(value: str) -> str:
    """Restrict identifiers to safe filename characters."""
    safe = "".join(char for char in value if char.isalnum() or char in "_-")
    if not safe or value != safe:
        raise InvalidRequest("invalid asset identifier")
    return safe


class AssetTransferService:
    """Serve the assets.transfer capability against the plugin asset store."""

    capability_id = "assets.transfer"

    def __init__(
        self,
        store: AssetStore,
        sources: Mapping[str, AstrMessageEvent],
        transfer_dir: TransferDirectory = lambda: None,
    ) -> None:
        """Initialize the service.

        Args:
            store: Plugin-namespaced asset store.
            sources: Active events bound to the calling Runner.
            transfer_dir: Directory shared with this Runner, if available.
        """
        self._store = store
        self._sources = sources
        self._transfer_dir = transfer_dir

    async def handle(self, operation: str, payload: dict[str, Any]) -> Any:
        """Serve transfers, resolving all lifetime claims on the Host."""
        directory = self._transfer_dir() if payload.get("local_file") is True else None
        if operation in {
            "upload",
            "upload_begin",
            "upload_scoped",
            "upload_begin_scoped",
            "retain",
            "release",
        }:
            token = payload.get("source_token")
            ttl = payload.get("ttl_seconds")
            event = self._sources.get(token) if isinstance(token, str) else None
            if operation == "release":
                # Background tasks can inherit a token after its invocation ended.
                self._store.release(str(payload["asset_id"]), event)
                return {}
            if token is not None and event is None:
                raise InvalidRequest("missing or expired asset source")
            scoped = event is not None or ttl is not None
            if scoped and operation in {"upload", "upload_begin"}:
                raise InvalidRequest("use a scoped upload for temporary assets")
            if (event is not None and ttl is not None) or (
                operation.endswith("_scoped") and not scoped
            ):
                raise InvalidRequest("expected one asset lifetime")
            if ttl is not None and (
                type(ttl) not in (int, float)
                or not 0 < ttl <= timedelta.max.total_seconds()
            ):
                raise InvalidRequest("invalid asset lifetime")
            if operation == "retain":
                asset_id = str(payload["asset_id"])
                await self._store.materialize(asset_id)
                if token is not None and self._sources.get(token) is not event:
                    raise InvalidRequest("expired asset source")
                upload_id = self._store.begin_pending(
                    {
                        **self._store.stat(asset_id),
                        "retain_id": asset_id,
                        "source_token": token,
                        "event": event,
                        "ttl_seconds": ttl,
                    }
                )
                return {"asset": await self._store.commit_pending(upload_id)}
            metadata = {
                "filename": payload.get("filename"),
                "media_type": payload.get("media_type"),
                "event": event,
                "ttl_seconds": ttl,
            }
            if operation.startswith("upload_begin"):
                ticket = FileTicket.issue(directory) if directory is not None else None
                upload_id = self._store.begin_pending(
                    {
                        **metadata,
                        "size": payload.get("size"),
                        "source_token": token,
                        "ticket": ticket,
                    }
                )
                result = {"upload_id": upload_id}
                if ticket:
                    result["file_ticket"] = ticket.path.name
                return result
            return {
                "asset": self._store.put(_decode_chunk(payload, "data"), **metadata)
            }
        if operation == "upload_chunk":
            self._store.append_pending(
                str(payload["upload_id"]),
                int(payload.get("seq", 0)),
                _decode_chunk(payload, "data"),
            )
            return {}
        if operation == "upload_commit":
            return {
                "asset": await self._store.commit_pending(str(payload["upload_id"]))
            }
        if operation == "upload_abort":
            self._store.abort_pending(str(payload["upload_id"]))
            return {}
        if operation == "stat":
            asset_id = str(payload["asset_id"])
            await self._store.materialize(asset_id)
            stat = self._store.stat(asset_id)
            if directory is not None:
                ticket = FileTicket.issue(directory)
                await ticket.write(
                    self._store.resolve(AssetRef(id=asset_id)), stat["size"]
                )
                # A dropped reply leaves no Runner to claim the disposable copy.
                asyncio.get_running_loop().call_later(
                    _DOWNLOAD_CLAIM_SECONDS, ticket.discard, context=Context()
                )
                stat["file_ticket"] = ticket.path.name
            return stat
        if operation == "read":
            await self._store.materialize(str(payload["asset_id"]))
            data = self._store.read(
                str(payload["asset_id"]),
                int(payload["offset"]),
                int(payload["length"]),
            )
            return {"data": base64.b64encode(data).decode("ascii")}
        raise NotFound(f"unknown assets operation: {operation}")


def _decode_chunk(payload: dict[str, Any], key: str) -> bytes:
    """Decode a base64 chunk field."""
    raw = payload.get(key)
    if not isinstance(raw, str):
        raise InvalidRequest(f"missing chunk field: {key}")
    try:
        return base64.b64decode(raw, validate=True)
    except ValueError as exc:
        raise InvalidRequest("invalid base64 chunk") from exc
