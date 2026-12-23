from __future__ import annotations

from functools import partial
from pathlib import Path
from unittest.mock import MagicMock, Mock

import pytest
from astrbot_plugin.runtime.client import PluginClient

from astrbot.core.message.interactive_ui import ViewError, ViewSpec, resolve_view_spec
from astrbot.core.platform.sources.webchat.message_parts_helper import resolve_view
from astrbot.core.skills.skill_manager import SkillManager
from astrbot.core.star.star import PluginRuntimeKind, StarMetadata, star_map
from astrbot.dashboard.services.plugin_page_service import PluginPageService
from tests.test_plugin_manager import resource_preferences as resource_preferences
from tests.unit.sdk_runtime import SDKTestPlugin, write_sdk_plugin


def test_chat_views_require_a_live_sdk_plugin(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = "sdk_bridge.chat_card"
    spec = ViewSpec(name="card", target="chat_message")
    plugin = StarMetadata(
        module_path=module,
        runtime_kind=PluginRuntimeKind.SDK,
        views=[spec],
    )
    monkeypatch.setitem(star_map, module, plugin)

    with pytest.raises(ViewError, match="unavailable"):
        resolve_view_spec(module, "card")
    plugin.initialized = True
    assert resolve_view_spec(module, "card") == (plugin, spec)
    assert resolve_view(module, "card") == (plugin, spec, None)
    with pytest.raises(ViewError, match="unavailable"):
        resolve_view(module, "missing")


@pytest.mark.asyncio
async def test_local_sdk_views_and_skills_use_installed_files(
    temp_data_dir, monkeypatch, resource_preferences
):
    monkeypatch.setattr("astrbot.core.skills.skill_manager.sp", resource_preferences)
    monkeypatch.setenv("ASTRBOT_ROOT", str(temp_data_dir.parent))
    plugin_root = temp_data_dir / "plugins" / "views_bridge_test"
    write_sdk_plugin(
        plugin_root,
        "from astrbot_plugin import Star\nclass TestPlugin(Star): pass\n",
        capabilities=[{"id": "skill.provide"}],
    )
    skill = plugin_root / "skills" / "report" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("Local reports", "utf-8")
    transfer = Mock()
    monkeypatch.setattr(PluginClient, "invoke_skill", transfer)
    monkeypatch.setattr(PluginClient, "invoke_views", transfer)
    with (plugin_root / "metadata.yaml").open("a", encoding="utf-8") as manifest:
        manifest.write(
            "pages:\n"
            "  - {name: demo, title: Demo Page}\n"
            "  - {name: missing}\n"
            "  - {name: card, target: chat_message, version: 2}\n"
        )
    demo = plugin_root / "pages" / "demo"
    demo.mkdir(parents=True)
    (demo / "index.html").write_text(
        '<html><body><img src="./logo.png"></body></html>',
        "utf-8",
    )
    (demo / "logo.png").write_bytes(b"png-bytes")
    for name in ("card", "extra"):
        page = demo.parent / name
        page.mkdir()
        (page / "index.html").write_text(name, "utf-8")
    (demo.parent / "missing").mkdir()
    bridge = SDKTestPlugin(plugin_root, MagicMock())
    try:
        await bridge.start()
        metadata = star_map[bridge.module_path]
        assert metadata.skills == {"report": skill.parent}
        bridge.context.get_all_stars.return_value = [metadata]
        service = PluginPageService(bridge.manager)
        pages = await service.discover_plugin_pages(metadata)
        assert (
            pages
            == metadata.views
            == [
                ViewSpec(name="card", target="chat_message", version=2),
                ViewSpec(name="demo", title="Demo Page"),
                ViewSpec(name="extra"),
            ]
        )
        assert resolve_view(bridge.module_path, "card", 2) == (metadata, pages[0], None)
        assert [
            page["title"] for page in await service.serialize_plugin_pages(metadata)
        ] == ["Demo Page", "extra"]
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
        (demo / "logo.png").write_bytes(b"edited")
        assert (await serve(asset_path="logo.png")).content == b"edited"

        report = next(s for s in SkillManager().list_skills() if s.name == "report")
        assert Path(report.path) == skill
        assert report.plugin_id == metadata.plugin_id
        transfer.assert_not_called()
        assert not (
            temp_data_dir / "sdk_assets" / metadata.plugin_id / ".resources"
        ).exists()
    finally:
        await bridge.stop()
