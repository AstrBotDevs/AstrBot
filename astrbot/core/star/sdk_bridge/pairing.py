"""Review an external Runner before granting access to the Host."""

import asyncio
import secrets

from astrbot_plugin.capabilities import DEFAULT_CAPABILITY_IDS
from astrbot_plugin.errors import HostUnavailable, InvalidPluginMetadata, InvalidRequest
from astrbot_plugin.runtime.metadata import parse_metadata

from ..plugin_installation import PluginInstallError
from .asset_paths import plugin_asset_dir
from .policy import CAPABILITY_REGISTRY
from .runners import ExternalRunner


class PendingRemotePlugin:
    """Own a live, uninitialized connection until the operator decides."""

    def __init__(self, runner: ExternalRunner, token: str, url: str) -> None:
        self.ticket = secrets.token_urlsafe(32)
        self.runner = runner
        self.slot: dict = {"token": token}
        self.reviewed = False
        if url:
            self.slot["url"] = url
        self.task = asyncio.create_task(self._describe())
        self.expiry: asyncio.TimerHandle

    async def _describe(self) -> dict:
        from ..runtime.sdk import _asset_root

        try:
            await self.runner.open()
            declaration = await self.runner.describe()
        except (InvalidRequest, HostUnavailable) as exc:
            raise PluginInstallError(str(exc)) from None
        try:
            metadata = parse_metadata(declaration)
            plugin_asset_dir(_asset_root(), metadata.plugin_id)
            name = metadata.name.lower()
            if "/" in metadata.author or len(f"{name}_config.json".encode()) > 255:
                raise ValueError
        except (InvalidPluginMetadata, ValueError, TypeError, OSError):
            raise PluginInstallError("Invalid remote SDK plugin metadata.") from None

        # Only persist public identity fields. No Runner may select a local
        # config file, supply its own grants or overwrite connection settings.
        requested = metadata.capabilities.all_ids
        basic = {item for item in requested if CAPABILITY_REGISTRY.get(item) == "basic"}
        self.slot.update(
            name=name,
            plugin_id=metadata.plugin_id,
            version=metadata.version,
            desc=metadata.desc,
            display_name=metadata.display_name or metadata.name,
            capabilities=sorted(basic - DEFAULT_CAPABILITY_IDS),
        )
        if metadata.astrbot_version:
            self.slot["astrbot_version"] = metadata.astrbot_version
        return {
            "token": self.ticket,
            "runtime_kind": "sdk",
            "name": metadata.name,
            "author": metadata.author,
            "version": metadata.version,
            "previous_version": None,
            "capabilities": [
                {
                    "id": item,
                    "type": CAPABILITY_REGISTRY.get(item, "special"),
                    "required": item in metadata.capabilities.required_ids,
                    "granted": item in basic or item in DEFAULT_CAPABILITY_IDS,
                    "added": False,
                    "targets": [],
                }
                for item in sorted(requested | DEFAULT_CAPABILITY_IDS)
            ],
        }

    def review(self) -> dict:
        """Return the declaration bound to this socket or fail closed.

        Raises:
            PluginInstallError: The handshake failed or is no longer live.
        """
        if not self.task.done():
            raise PluginInstallError("Waiting for the remote Runner.")
        try:
            review = self.task.result()
        except PluginInstallError:
            raise
        except Exception:
            raise PluginInstallError("Remote Runner handshake failed.") from None
        if not self.runner.connected:
            raise PluginInstallError("The remote Runner disconnected. Connect again.")
        return review

    async def close(self) -> None:
        """Stop discovery and revoke the temporary listener claim."""
        self.expiry.cancel()
        self.task.cancel()
        await asyncio.gather(self.task, return_exceptions=True)
        await self.runner.close(final=True)
