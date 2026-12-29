"""Exercise a single SDK installation through the real plugin lifecycle."""

from pathlib import Path
from unittest.mock import AsyncMock

import yaml

from astrbot.core.message import components
from astrbot.core.platform.astr_message_event import AstrMessageEvent
from astrbot.core.platform.astrbot_message import AstrBotMessage, MessageMember
from astrbot.core.platform.message_type import MessageType
from astrbot.core.platform.platform_metadata import PlatformMetadata
from astrbot.core.star.star import star_map
from astrbot.core.star.star_handler import star_handlers_registry
from astrbot.core.star.star_manager import PluginManager
from astrbot.core.utils.pip_installer import PipInstaller


def core_event(text: str = "greet 2", *parts) -> AstrMessageEvent:
    """Build a real Core event without a live adapter."""
    message = AstrBotMessage()
    message.type = MessageType.FRIEND_MESSAGE
    message.self_id = "bot"
    message.session_id = "user-1"
    message.message_id = "m-1"
    message.sender = MessageMember(user_id="user-1", nickname="Moon")
    message.message = list(parts) or [components.Plain(text)]
    message.raw_message = ("user-1", "user-1", {})
    event = AstrMessageEvent(
        text,
        message,
        PlatformMetadata("webchat", "", "webchat", support_ui_interaction=True),
        message.session_id,
    )
    event.send = AsyncMock()
    return event


def write_sdk_plugin(plugin_root: Path, source: str, *, capabilities=None) -> None:
    plugin_root.mkdir()
    (plugin_root / "metadata.yaml").write_text(
        yaml.safe_dump(
            {
                "schema_version": 2,
                "name": f"plugin_{plugin_root.name}",
                "desc": "bridge test plugin",
                "author": "AstrBot",
                "version": "1.0.0",
                "runtime": {
                    "api": "sdk",
                    "entrypoint": "main:TestPlugin",
                },
                "capabilities": {"required": capabilities or []},
            },
        ),
        "utf-8",
    )
    (plugin_root / "main.py").write_text(source, "utf-8")


class SDKTestPlugin:
    """Run one installation without reading global activation preferences."""

    def __init__(self, root: Path, context) -> None:
        self.root = root
        self.context = context
        self.manager = PluginManager(context, {}, PipInstaller(""))
        self.manager.plugin_store_path = str(root.parent)
        self.module_path = f"sdk_bridge.{root.name}"

    @property
    def plugin_id(self) -> str:
        return self.runtime.metadata.plugin_id

    async def start(self) -> None:
        """Use the production discovery and startup paths, preserving exceptions."""
        manager = self.manager
        modules, scan_errors, failures = manager._get_plugin_modules(self.module_path)
        assert not scan_errors and not failures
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

    async def invoke(self, name, event, **kwargs):
        """Run a registered message handler through its final acknowledgement."""
        handler = star_handlers_registry.star_handlers_map[f"{self.module_path}_{name}"]
        async for _ in handler.handler(event, **kwargs):
            pass

    async def stop(self) -> None:
        """Terminate and unregister the installation even on test failure."""
        if metadata := star_map.get(self.module_path):
            await self.manager._terminate_plugin(metadata)
            await self.manager._unbind_plugin(metadata.name, self.module_path)
