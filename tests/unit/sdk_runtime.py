"""Exercise a single SDK installation through the real plugin lifecycle."""

from pathlib import Path

from astrbot.core.star.star import star_map
from astrbot.core.star.star_manager import PluginManager


class SDKTestPlugin:
    """Run one installation without reading global activation preferences."""

    def __init__(self, root: Path, context) -> None:
        self.root = root
        self.context = context
        self.manager = PluginManager(context, {})
        self.manager.plugin_store_path = str(root.parent)
        self.module_path = f"sdk_bridge.{root.name}"

    @property
    def plugin_id(self) -> str:
        return self.runtime.metadata.plugin_id

    async def start(self) -> None:
        """Use the production discovery and startup paths, preserving exceptions."""
        manager = self.manager
        modules = manager._get_modules(manager.plugin_store_path, include_sdk=True)
        (candidate,) = manager._plan_plugin_loads(
            modules, self.module_path, None, lambda *_: False
        )
        try:
            self.runtime = await manager._start_plugin(
                candidate, is_disabled=lambda *_: False, inactive_tools=(), alter_cmd={}
            )
        except BaseException:
            manager._cleanup_plugin_state(self.root.name)
            raise

    async def stop(self) -> None:
        """Terminate and unregister the installation even on test failure."""
        if metadata := star_map.get(self.module_path):
            await self.manager._terminate_plugin(metadata)
            await self.manager._unbind_plugin(metadata.name, self.module_path)
