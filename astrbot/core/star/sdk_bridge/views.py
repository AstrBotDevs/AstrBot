"""Serve SDK-declared pages without exposing the Runner client to the Dashboard."""

from __future__ import annotations

import asyncio
import json
import mimetypes
from contextlib import aclosing
from pathlib import Path
from typing import TYPE_CHECKING

from astrbot_plugin.errors import AstrBotSDKError, InvalidRequest
from astrbot_plugin.resources import (
    MAX_ICON_BYTES,
    ResourceFile,
    validate_resource_paths,
)

from astrbot.core import logger

from ..runtime.base import available_views
from ..runtime.in_process import discover_local_views

if TYPE_CHECKING:
    from collections.abc import Callable

    from astrbot_plugin.runtime.client import PluginClient, PluginHandshake

    from astrbot.core.star.star import StarMetadata

    from .resources import ResourceCache


class SDKViews:
    """Manifest and file access for a running plugin."""

    def __init__(self, client: Callable[[], PluginClient], cache: ResourceCache | None):
        self._client = client
        self.external = cache is not None
        self.cache = cache
        self.files: dict[tuple[str, str, str], ResourceFile] = {}

    async def load(
        self, root: Path, metadata: StarMetadata, handshake: PluginHandshake
    ) -> None:
        """Resolve the plugin's views and validate declared chat actions.

        Args:
            root: Local installation directory or external slot.
            metadata: Installation to receive the resolved views and translations.
            handshake: The Runner's action registrations.

        Raises:
            InvalidRequest: A chat view is missing its entry file or handlers.
        """
        if self.external:
            async with aclosing(
                self._client().invoke_views("manifest", digests=True)
            ) as stream:
                frame = await anext(stream, None)
                if (
                    not isinstance(frame, dict)
                    or not isinstance(frame.get("info"), dict)
                    or await anext(stream, None) is not None
                ):
                    raise InvalidRequest("Expected one View manifest")
            info = frame["info"]
            self.files = await asyncio.to_thread(_parse_files, info)
            entries = {
                page
                for op, page, path in self.files
                if op == "read" and path == "index.html"
            }
            views = available_views(metadata.views, entries)
            metadata.i18n.clear()
            for locale, content in (info.get("i18n") or {}).items():
                try:
                    translation = json.loads(content)
                    if isinstance(translation, dict):
                        metadata.i18n[locale] = translation
                except (TypeError, json.JSONDecodeError):
                    logger.warning(
                        "Invalid view translation for %s: %s",
                        metadata.plugin_id,
                        locale,
                    )
        else:
            views = await asyncio.to_thread(discover_local_views, root, metadata.views)
            entries = {view.name for view in views}
        actions = {
            handler.details.get("action_id")
            for handler in handshake.handlers
            if handler.kind.value == "ui_action"
        }
        for spec in metadata.views:
            if spec.target == "plugin_page":
                continue
            if spec.name not in entries or (
                None not in actions and set(spec.actions) - actions
            ):
                raise InvalidRequest(
                    f"view {spec.name!r} needs an entry file and handlers for its declared actions"
                )
        metadata.views = views

    async def read(self, page: str, path: str) -> tuple[str, bytes]:
        """Read a page asset through the active Runner.

        Args:
            page: Declared page name.
            path: Page-relative file path.

        Returns:
            Content type and payload.

        Raises:
            FileNotFoundError: The Runner did not provide a file.
        """
        if self.cache is None:
            raise FileNotFoundError(path)
        try:
            file = self.files["read", page, path]
            data = await self.cache.view(self._client(), "read", page, file)
        except (KeyError, AstrBotSDKError, RuntimeError, OSError, ValueError) as exc:
            raise FileNotFoundError(path) from exc
        return mimetypes.guess_type(path)[0] or "application/octet-stream", data

    async def icon(self, page: str, path: str) -> bytes:
        """Read a declared icon, enforcing the Host response limit.

        Args:
            page: Declared page name.
            path: Icon declared for this page.

        Returns:
            Icon file bytes.

        Raises:
            FileNotFoundError: The file is invalid or exceeds 512 KiB.
        """
        if self.cache is None:
            raise FileNotFoundError(path)
        try:
            file = self.files["icon", page, path]
            return await self.cache.view(self._client(), "icon", page, file)
        except (KeyError, AstrBotSDKError, RuntimeError, OSError, ValueError) as exc:
            raise FileNotFoundError(path) from exc


def _parse_files(info: dict) -> dict[tuple[str, str, str], ResourceFile]:
    """Validate the external manifest before admitting paths to the cache.

    Args:
        info: Untrusted metadata from the current Runner.

    Returns:
        File descriptors keyed by operation, page and relative path.

    Raises:
        InvalidRequest: Invalid paths, conflicting digests or excessive sizes.
    """
    if (
        len(json.dumps(info, ensure_ascii=False, separators=(",", ":")).encode())
        > 4 * 1024 * 1024
    ):
        raise InvalidRequest("View manifest exceeds 4 MiB")
    pages = info.get("pages")
    icons = info.get("icons", {})
    if (
        not isinstance(pages, list)
        or not isinstance(icons, dict)
        or not isinstance(info.get("i18n", {}), dict)
        or not all(
            isinstance(page, dict)
            and isinstance(page.get("name"), str)
            and isinstance(page.get("files"), list)
            for page in pages
        )
    ):
        raise InvalidRequest("Invalid View manifest")
    if sum(len(page["files"]) for page in pages) + len(icons) > 8192:
        raise InvalidRequest("Too many View files")
    validate_resource_paths(page["name"] for page in pages)
    files = {}
    for page in pages:
        name = page["name"]
        if "/" in name:
            raise InvalidRequest("Invalid View name")
        entries = [ResourceFile.parse(item) for item in page["files"]]
        validate_resource_paths(file.path for file in entries)
        for file in entries:
            files["read", name, file.path] = file
    for name, raw in icons.items():
        icon = ResourceFile.parse(raw)
        if not icon.size:
            continue
        if icon.size > MAX_ICON_BYTES or Path(icon.path).suffix.lower() not in {
            ".png",
            ".webp",
            ".svg",
        }:
            raise InvalidRequest("Invalid View icon")
        files["icon", name, icon.path] = icon
    sizes = {}
    for file in files.values():
        if sizes.setdefault(file.digest, file.size) != file.size:
            raise InvalidRequest("Conflicting View sizes for one digest")
    if sum(sizes.values()) > 256 * 1024 * 1024:
        raise InvalidRequest("View manifest exceeds cache limits")
    return files
