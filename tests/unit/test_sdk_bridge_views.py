from __future__ import annotations

from functools import partial
from unittest.mock import MagicMock

import pytest

from astrbot.core.message.interactive_ui import ViewError, ViewSpec, resolve_view_spec
from astrbot.core.platform.sources.webchat.message_parts_helper import resolve_view
from astrbot.core.star.star import StarMetadata, star_map
from astrbot.dashboard.services.plugin_page_service import PluginPageService
from tests.unit.sdk_runtime import SDKTestPlugin, write_sdk_plugin


def test_runner_view_resolution_uses_the_manifest(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = "sdk_bridge.chat_card"
    spec = ViewSpec(name="card", target="chat_message")
    plugin = StarMetadata(
        module_path=module,
        views=[spec, ViewSpec(name="missing", target="chat_message")],
        runner_view_names=frozenset({"card"}),
    )
    monkeypatch.setitem(star_map, module, plugin)

    assert resolve_view_spec(module, "card") == (plugin, spec)
    assert resolve_view(module, "card") == (plugin, spec, None)
    with pytest.raises(ViewError, match="unavailable"):
        resolve_view(module, "missing")


@pytest.mark.asyncio
async def test_bridge_views_served_via_pipeline(tmp_path):
    plugin_root = tmp_path / "views_bridge_test"
    write_sdk_plugin(
        plugin_root, "from astrbot_sdk import Plugin\nclass TestPlugin(Plugin): pass\n"
    )
    with (plugin_root / "metadata.yaml").open("a", encoding="utf-8") as manifest:
        manifest.write("pages: [{name: demo, title: Demo Page}]\n")
    demo = plugin_root / "pages" / "demo"
    demo.mkdir(parents=True)
    (demo / "index.html").write_text(
        '<html><body><img src="./logo.png"></body></html>',
        "utf-8",
    )
    (demo / "logo.png").write_bytes(b"png-bytes")
    bridge = SDKTestPlugin(plugin_root, MagicMock())
    try:
        await bridge.start()
        metadata = star_map[bridge.module_path]
        bridge.context.get_all_stars.return_value = [metadata]
        service = PluginPageService(bridge.manager)
        pages = await service.discover_plugin_pages(metadata)
        assert [page.name for page in pages] == ["demo"]
        serve = partial(
            service.serve_page_content,
            plugin_name=metadata.name,
            view_name="demo",
            asset_token="",
            username="admin",
            locale="zh-CN",
            theme=None,
        )
        html = await serve(asset_path="")
        assert "logo.png" in html.content and "/api/plugin/page/" in html.content
        asset = await serve(asset_path="logo.png")
        assert asset.content == b"png-bytes"
        assert asset.content_type == "image/png"
    finally:
        await bridge.stop()
