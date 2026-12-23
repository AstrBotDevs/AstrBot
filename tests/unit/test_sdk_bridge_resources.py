"""Exercise external SDK resources through Core and a real WebSocket Runner."""

from __future__ import annotations

import asyncio
import json
from functools import partial
from pathlib import Path
from unittest.mock import Mock, create_autospec

import pytest
from astrbot_plugin.errors import InvalidRequest
from astrbot_plugin.resources import scan_skills
from astrbot_plugin.runtime.client import PluginClient

from astrbot.core.skills.skill_manager import SkillManager
from astrbot.core.star.sdk_bridge.resources import ResourceCache, resource_directory
from astrbot.core.star.sdk_bridge.ws_listener import ExternalRunnerListener
from astrbot.core.star.star import star_map
from astrbot.dashboard.services.plugin_page_service import PluginPageService
from tests.test_plugin_manager import resource_preferences as resource_preferences
from tests.unit.sdk_runtime import write_sdk_plugin
from tests.unit.test_plugin_runtimes import manager as manager
from tests.unit.test_sdk_bridge_supervisor import wait_for_client
from tests.unit.test_sdk_bridge_ws import spawn_ws_runner


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("declared", "granted"),
    [
        pytest.param(True, False, id="missing-host-grant"),
        pytest.param(False, True, id="undeclared-skill"),
        pytest.param(True, True, id="sync-and-reconnect"),
    ],
)
async def test_external_skill_and_view_resources(
    manager,
    tmp_path,
    temp_data_dir,
    monkeypatch,
    resource_preferences,
    declared,
    granted,
):
    """Sync authorized skills before publication and fetch views on demand."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("astrbot.core.skills.skill_manager.sp", resource_preferences)
    root = tmp_path / "remote"
    write_sdk_plugin(
        root,
        "from astrbot_plugin import Star\nclass TestPlugin(Star): pass\n",
        capabilities=[{"id": "skill.provide"}] if declared else [],
    )
    skill = root / "skills" / "report"
    stable = root / "skills" / "stable"
    page = root / "pages" / "demo"
    for folder in (skill / "references", skill / "scripts", stable, page):
        folder.mkdir(parents=True)
    (stable / "SKILL.md").write_text("Stable", "utf-8")
    (skill / "SKILL.md").write_text("---\ndescription: Reports\n---\n", "utf-8")
    reference = skill / "references" / "format.md"
    reference.write_text("CSV", "utf-8")
    script = skill / "scripts" / "run.py"
    script.write_bytes(b"print(1)")
    (page / "index.html").write_text('<img src="./logo.png">', "utf-8")
    logo = page / "logo.png"
    logo.write_bytes(b"png-bytes")
    (page / "alias.png").write_bytes(logo.read_bytes())
    with (root / "metadata.yaml").open("a", encoding="utf-8") as manifest:
        manifest.write("views: [{name: demo, icon: pages/demo/logo.png}]\n")

    slot = {
        "name": "remote",
        "views": [{"name": "demo", "icon": "pages/demo/logo.png"}],
        "plugin_id": "astrbot/plugin_remote",
        "token": "token",
        "capabilities": ["skill.provide"] if granted else [],
    }
    (Path(manager.plugin_config_path) / "sdk_bridge_external.json").write_text(
        json.dumps({"listen": "127.0.0.1:0", "plugins": [slot]}), "utf-8"
    )
    # Count transfers while forwarding every request to the actual peer.
    skills = create_autospec(
        PluginClient.invoke_skill, side_effect=PluginClient.invoke_skill
    )
    views = create_autospec(
        PluginClient.invoke_views, side_effect=PluginClient.invoke_views
    )
    monkeypatch.setattr(PluginClient, "invoke_skill", skills)
    monkeypatch.setattr(PluginClient, "invoke_views", views)
    bound = asyncio.get_running_loop().create_future()
    start = ExternalRunnerListener.start

    async def bind(listener):
        await start(listener)
        bound.set_result(f"ws://127.0.0.1:{listener.port}")

    monkeypatch.setattr(ExternalRunnerListener, "start", bind)
    process = None
    try:
        assert await manager.load() == (True, None)
        path = "sdk_bridge.remote"
        startup = manager._pending_starts[path]
        url = await asyncio.wait_for(bound, 10)
        process = await spawn_ws_runner(root, url, slot["token"])
        started = await asyncio.wait_for(startup, 15)
        inventory = SkillManager()
        assert started == (not declared or granted)
        if not started:
            assert "skill.provide" in manager.failed_plugin_dict["remote"]["error"]
        if not (declared and granted):
            skills.assert_not_called()
            assert not inventory.list_skills()
            return

        plugin = star_map[path]
        assert plugin.initialized
        assert not (Path(manager.plugin_store_path) / "remote").exists()

        report = next(
            s for s in inventory.list_skills(active_only=True) if s.name == "report"
        )
        assert report.plugin_id == slot["plugin_id"] and report.readonly
        assert report.description == "Reports"
        assets = temp_data_dir / "sdk_assets"
        cache = resource_directory(assets, slot["name"], plugin.plugin_id)
        assert cache.parent == assets / "astrbot" / "plugin_remote" / ".resources"
        cached = Path(report.path).parent
        assert cached.is_relative_to(cache)
        assert (cached / "references" / "format.md").read_bytes() == b"CSV"
        assert (cached / "scripts" / "run.py").read_bytes() == b"print(1)"
        assert skills.call_count == 4
        assert [call.args[1] for call in views.call_args_list] == ["manifest"]

        service = PluginPageService(manager)
        serve = partial(
            service.serve_page_content,
            plugin_name=plugin.name,
            view_name="demo",
            asset_token="",
            username="admin",
            locale="zh-CN",
            theme=None,
        )
        views.reset_mock()
        html = await serve(asset_path="")
        assert "logo.png" in html.content and "/api/plugin/page/" in html.content
        # Two paths with the same digest share even the first in-flight read.
        asset, alias = await asyncio.gather(
            serve(asset_path="logo.png"), serve(asset_path="alias.png")
        )
        assert asset.content == b"png-bytes" and asset.content_type == "image/png"
        other = await serve(asset_path="", asset_token="second-viewer", theme="dark")
        assert "second-viewer" in other.content and "second-viewer" not in html.content
        assert await serve(asset_path="") == html
        assert await serve(asset_path="logo.png") == asset == alias
        icons = PluginPageService(manager, config={"dashboard": {"jwt_secret": "x" * 32}})
        (view,) = await icons.serialize_plugin_pages(plugin)
        token = view["icon_url"].rsplit("/", 1)[1]
        icon, _ = await icons.get_plugin_page_icon(plugin.name, "demo", token)
        assert icon == asset.content
        assert views.call_count == 2

        # Preserve file lengths so only the digests identify changed content.
        session = manager._runtimes[path].session
        first = session.require_client()
        process.terminate()
        await asyncio.wait_for(process.wait(), 10)
        skills.reset_mock()
        views.reset_mock()
        # The previous layout used the same installation digest at the top level.
        legacy = assets / ".resources" / cache.name
        neighbor = resource_directory(assets, "other", plugin.plugin_id)
        for directory in (legacy, legacy.parent / neighbor.name, neighbor):
            directory.mkdir(parents=True)
        reference.unlink()
        script.write_bytes(b"print(2)")
        logo.write_bytes(b"png-fresh")
        process = await spawn_ws_runner(root, url, slot["token"])
        await wait_for_client(session, old_client=first)
        # The handshake can complete before its resources finish syncing.
        if session.connecting:
            await asyncio.wait_for(session.connecting, 10)
        assert plugin.initialized
        refreshed = plugin.skills["report"]
        assert not legacy.exists()
        assert not cached.exists()
        assert not (refreshed / "references" / "format.md").exists()
        assert (refreshed / "scripts" / "run.py").read_bytes() == b"print(2)"
        assert {call.args[1] for call in skills.call_args_list} == {"report"}
        assert await serve(asset_path="") == html
        assert await serve(asset_path="alias.png") == asset
        assert [call.args[1] for call in views.call_args_list] == ["manifest"]
        assert (await serve(asset_path="logo.png")).content == b"png-fresh"
        assert views.call_count == 2

        legacy.mkdir()
        await manager.uninstall_plugin(plugin.name)
        assert not inventory.list_skills()
        assert not cache.exists() and not legacy.exists()
        assert neighbor.is_dir() and (legacy.parent / neighbor.name).is_dir()
        assert script.is_file() and logo.is_file()
    finally:
        await manager.cancel_pending_starts()
        if process is not None and process.returncode is None:
            process.terminate()
            await process.wait()


@pytest.mark.asyncio
async def test_failed_skill_update_preserves_last_verified_bundle(tmp_path):
    """Never publish a partial update or unverified instructions."""
    source = tmp_path / "runner"
    cache = ResourceCache(tmp_path / "assets", "slot", "author/example")

    async def read(name, path):
        yield {"chunk": (source / "skills" / name / path).read_bytes()}

    client = Mock(invoke_skill=read)
    entry = source / "skills" / "a" / "SKILL.md"
    entry.parent.mkdir(parents=True)
    entry.write_bytes(b"original")
    original = (await cache.sync_skills(client, scan_skills(source, "example")))["a"]
    entry.write_bytes(b"updated")
    second = source / "skills" / "b" / "SKILL.md"
    second.parent.mkdir()
    second.write_bytes(b"expected")
    manifest = scan_skills(source, "example")
    for content in (b"short", b"modified", b"longer than expected"):
        second.write_bytes(content)
        with pytest.raises(InvalidRequest):
            await cache.sync_skills(client, manifest)
        assert list(original.parent.iterdir()) == [original]
        assert (original / "SKILL.md").read_bytes() == b"original"
