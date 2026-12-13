"""Serve SDK-declared pages without exposing the Runner client to the Dashboard."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from astrbot_sdk.errors import AstrBotSDKError, InvalidRequest

from astrbot.core import logger

if TYPE_CHECKING:
    from collections.abc import Callable

    from astrbot_sdk.runtime.stdio_client import PluginHandshake, StdioPluginClient

    from astrbot.core.star.star import StarMetadata


class SDKViews:
    """Manifest and file access for a running plugin."""

    def __init__(self, client: Callable[[], StdioPluginClient], external: bool):
        self._client = client
        self.external = external
        self.names: tuple[str, ...] = ()

    async def load(self, metadata: StarMetadata, handshake: PluginHandshake) -> None:
        """Cache available pages and validate declared chat actions.

        Args:
            metadata: Installation to receive the page names and translations.
            handshake: The Runner's action registrations.

        Raises:
            InvalidRequest: A chat view is missing its entry file or handlers.
        """
        try:
            items = [item async for item in self._client().invoke_views("manifest")]
        except Exception:
            logger.warning(
                "Cannot load views for %s", metadata.plugin_id, exc_info=True
            )
            items = []
        info = (items[0].get("info") or {}) if items else {}
        pages = info.get("pages") or []
        self.names = tuple(page["name"] for page in pages if page.get("name"))
        metadata.runner_view_names = frozenset(
            page["name"]
            for page in pages
            if any(file.get("path") == "index.html" for file in page.get("files", ()))
        )
        for locale, content in (info.get("i18n") or {}).items():
            try:
                metadata.i18n[locale] = json.loads(content)
            except (TypeError, json.JSONDecodeError):
                logger.warning(
                    "Invalid view translation for %s: %s", metadata.plugin_id, locale
                )
        actions = {
            handler.details.get("action_id")
            for handler in handshake.handlers
            if handler.kind.value == "ui_action"
        }
        for spec in metadata.views:
            if spec.target == "plugin_page":
                continue
            if spec.name not in metadata.runner_view_names or (
                None not in actions and set(spec.actions) - actions
            ):
                raise InvalidRequest(
                    f"view {spec.name!r} needs an entry file and handlers for its declared actions"
                )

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
        try:
            items = [
                item async for item in self._client().invoke_views("read", page, path)
            ]
        except (AstrBotSDKError, RuntimeError, OSError, ValueError) as exc:
            raise FileNotFoundError(path) from exc
        if not items:
            raise FileNotFoundError(path)
        info = items[0].get("info") or {}
        content = b"".join(item.get("chunk") or b"" for item in items[1:])
        return str(info.get("content_type") or "application/octet-stream"), content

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
        data = bytearray()
        try:
            async for item in self._client().invoke_views("icon", page, path):
                chunk = item.get("chunk")
                if not isinstance(chunk, bytes) or len(data) + len(chunk) > 512 * 1024:
                    raise FileNotFoundError(path)
                data.extend(chunk)
        except (AstrBotSDKError, RuntimeError, OSError, ValueError) as exc:
            raise FileNotFoundError(path) from exc
        if not data:
            raise FileNotFoundError(path)
        return bytes(data)
