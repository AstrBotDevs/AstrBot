from __future__ import annotations

import asyncio
import base64
import json
import re
import shutil
import time
import uuid
from collections.abc import Iterator, Mapping
from contextlib import ExitStack, contextmanager
from contextvars import Context, ContextVar
from datetime import timedelta
from pathlib import Path
from typing import Any

from astrbot_sdk.assets import AssetRef
from astrbot_sdk.errors import (
    CapabilityDenied,
    InvalidRequest,
    NotFound,
    RateLimited,
)
from astrbot_sdk.file_transfer import FileTicket, TransferDirectory

from astrbot.core import logger
from astrbot.core.platform.astr_message_event import (
    AstrMessageEvent,
    current_message_event,
)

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


class AssetStore:
    """Filesystem-backed asset store namespaced per plugin."""

    def __init__(self, root: Path, plugin_id: str) -> None:
        """Initialize the store.

        Args:
            root: Asset root directory shared by all plugins.
            plugin_id: Owning plugin; every asset lives below its namespace.
        """
        self._plugin_id = plugin_id
        self._dir = root / plugin_id.replace("/", "_")
        self._pending_dir = self._dir / "pending"
        self._dir.mkdir(parents=True, exist_ok=True)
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
        # Restore timers after a Host restart without expiring legacy uploads.
        for path in self._dir.glob("ast_*.json"):
            try:
                meta = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if not isinstance(meta, dict) or meta.get("owner") != plugin_id:
                continue
            if meta.get("event_host", _HOST_ID) != _HOST_ID:
                self._delete(path.with_suffix(".bin"))
            elif "expires_at" in meta:
                self._schedule(path.with_suffix(".bin"), meta["expires_at"])

    @staticmethod
    def cleanup_plugin_assets(root: Path, plugin_id: str) -> None:
        """Remove owned uploads without touching retained history or pending reads.

        Args:
            root: Host asset root shared by all plugins.
            plugin_id: Full plugin ID whose files should be removed.
        """
        # The legacy directory name can collide, e.g. a_b/c and a/b_c.
        if (
            plugin_id.count("/") != 1
            or any(part in {"", ".", ".."} for part in plugin_id.split("/"))
            or any(char in plugin_id for char in "\\:\0")
        ):
            return
        directory = root / plugin_id.replace("/", "_")
        for folder in (root, directory):
            if (
                not folder.is_dir()
                or folder.resolve() != folder.parent.resolve() / folder.name
            ):
                return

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
            if not isinstance(meta, dict) or meta.get("owner") != plugin_id:
                continue
            if meta.get("event_host") == _HOST_ID:
                # The current event still owns delivery and cleanup.
                continue
            try:
                AssetStore._delete(path)
            except OSError as exc:
                logger.warning("Failed to remove SDK asset %s: %s", path, exc)

    @staticmethod
    @contextmanager
    def call_scope() -> Iterator[None]:
        """Keep temporary files in use until the Host operation finishes."""
        with ExitStack() as files:
            token = _CALL_FILES.set(files)
            try:
                yield
            finally:
                _CALL_FILES.reset(token)

    def resolve(self, asset: AssetRef, *, retain: bool = False) -> Path:
        """Resolve an asset and protect consumers that may outlive its reference.

        Args:
            asset: Plugin-owned attachment.
            retain: Preserve the path for Core history or an independent turn.

        Returns:
            A stable path for the operation, event, or Core record.
        """
        path, meta = self._lookup(asset.id)
        if retain and "owner" in meta:
            target = self._dir / "retained" / path.name
            if target.is_file():
                return target
            target.parent.mkdir(exist_ok=True)
        elif "expires_at" in meta or "event_host" in meta:
            # A timer can expire while an adapter or provider is awaiting I/O.
            files = _CALL_FILES.get()
            event = current_message_event.get()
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
        if meta.get("ticket") is None:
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
            meta.get("ticket") is not None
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
        safe = _safe_name(asset_id)
        path = self._dir / f"{safe}.bin"
        if not path.is_file():
            raise CapabilityDenied(f"unknown or foreign asset: {asset_id}")
        meta_path = self._dir / f"{safe}.json"
        meta = (
            json.loads(meta_path.read_text(encoding="utf-8"))
            if meta_path.is_file()
            else {}
        )
        if meta.get("owner", self._plugin_id) != self._plugin_id:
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
            for path in (self._dir / "retained").glob("*.bin")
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
            if operation.endswith("_scoped"):
                if (event is None) == (ttl is None):
                    raise InvalidRequest("expected one asset lifetime")
                if ttl is not None and (
                    type(ttl) not in (int, float)
                    or not 0 < ttl <= timedelta.max.total_seconds()
                ):
                    raise InvalidRequest("invalid asset lifetime")
            elif event is not None or ttl is not None:
                raise InvalidRequest("use a scoped upload for temporary assets")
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
