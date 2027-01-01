from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from tests.unit.sdk_runtime import SDKTestPlugin, core_event, write_sdk_plugin


@pytest.mark.asyncio
async def test_bridge_plugins_render_end_to_end(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "astrbot.core.star.runtime.sdk._asset_root", lambda: tmp_path / "assets"
    )
    context = MagicMock()
    image = tmp_path / "render.png"
    image.write_bytes(b"png-data")
    context.html_renderer.render_t2i = AsyncMock(return_value=str(image))
    root = tmp_path / "plugins_render_bridge_e2e"
    write_sdk_plugin(
        root,
        """
from astrbot_plugin import MessageEvent, Star, on
from astrbot_plugin.context import PluginRuntimeKind
from astrbot_plugin.message_components import Image

class TestPlugin(Star):
    @on.command("draw")
    async def draw(self, event: MessageEvent):
        me = await self.context.plugins.get("astrbot/" + self.context.plugin.name)
        plugins = await self.context.plugins.list()
        listed = next(p for p in plugins if p.id == me.id)
        for info in (me, listed, self.context.plugin):
            assert info.runtime_kind is PluginRuntimeKind.SDK
        asset = await self.context.t2i.text("hello render")
        yield event.chain_result(Image(source=asset))
""",
        capabilities=[{"id": "plugin.inspect"}, {"id": "render.image"}],
    )
    bridge = SDKTestPlugin(root, context)
    try:
        await bridge.start()
        event = core_event("draw")
        await bridge.invoke("draw", event)
        assert Path(event.get_result().chain[0].path).read_bytes() == image.read_bytes()
    finally:
        await bridge.stop()
