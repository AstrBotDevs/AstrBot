"""Exercise both plugin runtimes under a single PluginManager."""

import asyncio
import json
import logging
import shutil
import sys
from contextlib import AsyncExitStack, asynccontextmanager
from pathlib import Path
from types import ModuleType
from unittest.mock import AsyncMock, patch

import pytest
import pytest_asyncio
import websockets
import yaml
from astrbot_plugin import __version__ as sdk_version
from astrbot_plugin.protocol import (
    RequestFrame,
    ResponseFrame,
    decode_frame,
    encode_frame,
)
from astrbot_plugin.runtime import PluginServer, WebSocketTransport, read_metadata
from packaging.specifiers import SpecifierSet

from astrbot.core.pipeline.context import PipelineContext
from astrbot.core.pipeline.process_stage.method.star_request import StarRequestSubStage
from astrbot.core.pipeline.waking_check.stage import WakingCheckStage
from astrbot.core.platform.message_type import MessageType
from astrbot.core.provider.register import llm_tools
from astrbot.core.star.plugin_data import delete_plugin_data, prepare_plugin_data
from astrbot.core.star.plugin_installation import (
    PendingPluginInstall,
    PluginInstallError,
)
from astrbot.core.star.star import PluginRuntimeKind, star_map, star_registry
from astrbot.core.star.star_handler import star_handlers_registry
from astrbot.core.star.star_manager import PluginDependencyError, PluginManager
from astrbot.core.star.star_tools import StarTools
from astrbot.core.utils.pip_installer import PipInstaller
from tests.test_plugin_manager import resource_preferences as resource_preferences
from tests.unit.sdk_runtime import core_event, write_sdk_plugin
from tests.unit.test_sdk_bridge_ws import spawn_ws_runner


@pytest_asyncio.fixture
async def manager(temp_data_dir, monkeypatch, mock_context, resource_preferences):
    """Isolate the shared Core registries while running real plugin instances."""
    root = temp_data_dir / "plugins"
    data = ModuleType("data")
    data.__path__ = [str(root.parent)]
    data.plugins = ModuleType("data.plugins")
    data.plugins.__path__ = [str(root)]
    monkeypatch.setitem(sys.modules, "data", data)
    monkeypatch.setitem(sys.modules, "data.plugins", data.plugins)
    monkeypatch.setattr(StarTools, "_context", None)
    monkeypatch.setattr(logging.root, "handlers", [])
    monkeypatch.setattr(llm_tools, "func_list", [])
    monkeypatch.setattr(star_handlers_registry, "_handlers", [])
    monkeypatch.setattr(star_handlers_registry, "star_handlers_map", {})
    monkeypatch.setattr(
        "astrbot.core.star.star_manager.sync_command_configs",
        AsyncMock(return_value={}),
    )
    monkeypatch.setenv("ASTRBOT_ROOT", str(temp_data_dir.parent))
    pm = PluginManager(mock_context, {}, PipInstaller(""))
    pm.plugin_store_path = str(root)
    pm.plugin_config_path = str(temp_data_dir / "config")
    pm.reserved_plugin_path = str(temp_data_dir / "builtin")
    original = star_registry[:]
    star_registry.clear()
    with patch.dict(star_map, clear=True):
        try:
            yield pm
        finally:
            try:
                for metadata in reversed(star_registry[:]):
                    await pm._terminate_plugin(metadata)
                    await pm._unbind_plugin(metadata.name, metadata.module_path)
                assert not pm._runtimes
                assert not star_registry and not star_map and not star_handlers_registry
            finally:
                star_registry[:] = original


@pytest.mark.asyncio
async def test_mixed_plugin_runtime_lifecycle(manager: PluginManager):
    """Reload and disable each plugin without disturbing its peer's bindings."""
    root = Path(manager.plugin_store_path)
    directory = root / "native_consumer"
    directory.mkdir()
    (directory / "metadata.yaml").write_text(
        "name: consumer\nauthor: Local\nversion: 1.0.0\ndesc: Native consumer\n"
        "dependencies:\n  astrbot/plugin_sdk_provider: '>=1,<2'\n",
        encoding="utf-8",
    )
    (directory / "main.py").write_text(
        """from pathlib import Path
from astrbot.api.event import filter
from astrbot.api.star import Star

class Main(Star):
    async def initialize(self):
        root = Path(__file__).parent / "skills"
        root.mkdir(exist_ok=True)
        (root / "SKILL.md").write_text("Native", encoding="utf-8")

    @filter.command("native")
    async def native(self, event):
        yield event.plain_result("native")
""",
        encoding="utf-8",
    )
    write_sdk_plugin(
        root / "sdk_provider",
        """from astrbot_plugin import Star, on

class TestPlugin(Star):
    @on.command("ping")
    async def ping(self, event):
        yield event.plain_result("pong")
""",
        capabilities=[{"id": "message.receive"}],
    )
    nested = directory / "skills" / "reports"
    nested.mkdir(parents=True)
    (nested / "skill.md").write_text("Reports", encoding="utf-8")
    sdk = "sdk_bridge.sdk_provider"
    native = "data.plugins.native_consumer.main"
    handlers = star_handlers_registry.get_handlers_by_module_name
    assert await manager.load() == (True, None)
    assert [plugin.module_path for plugin in star_registry] == [sdk, native]
    assert all(plugin.initialized for plugin in star_registry)
    provider, consumer = star_registry
    assert provider.runtime_kind is PluginRuntimeKind.SDK
    assert consumer.runtime_kind is PluginRuntimeKind.IN_PROCESS
    assert consumer.skills == {
        "native_consumer": directory / "skills",
        "reports": nested,
    }
    assert provider.skills is None
    runner = manager.get_runtime_status(provider)["runner"]
    assert runner["transport"] == "stdio"
    assert runner["sdk_version"] == sdk_version
    assert SpecifierSet(runner["supported_sdk_versions"]).contains(
        sdk_version, prereleases=True
    )
    assert manager.get_runtime_status(consumer)["state"] == "ready"
    assert await manager.load() == (True, None)
    assert star_registry == [provider, consumer]
    assert len(handlers(sdk)) == len(handlers(native)) == 1
    with pytest.raises(PluginDependencyError, match="local/consumer"):
        await manager.turn_off_plugin(provider.name)

    assert await manager.reload(provider.name) == (True, None)
    assert not provider.initialized and star_map[sdk].initialized
    assert manager.get_runtime_status(provider)["state"] == "stopped"
    assert star_map[native] is consumer and consumer.initialized
    (ping,) = handlers(sdk)
    await manager.turn_off_plugin(consumer.name)
    assert not consumer.activated and not consumer.initialized
    event = core_event("ping")
    async for _ in ping.handler(event):
        pass
    assert event.get_result().chain[0].text == "pong"

    await manager.turn_off_plugin(provider.name)
    await manager._unbind_plugin(provider.name, sdk)
    assert await manager.load(sdk) == (True, None)
    assert not star_map[sdk].activated and not handlers(sdk)
    assert manager.get_runtime_status(star_map[sdk])["state"] == "stopped"
    await manager.turn_on_plugin(provider.name)
    assert not star_map[native].activated
    (restarted_ping,) = handlers(sdk)
    assert restarted_ping is not ping
    await manager.turn_on_plugin(consumer.name)
    (nested / "skill.md").unlink()
    assert await manager.reload(consumer.name) == (True, None)
    assert star_map[native].skills == {"native_consumer": directory / "skills"}
    assert star_map[native].initialized and len(handlers(native)) == 1
    assert handlers(sdk) == [restarted_ping]

    await manager._terminate_plugin(star_map[native])
    await manager._unbind_plugin(consumer.name, native)
    assert not handlers(native) and native not in sys.modules
    assert handlers(sdk) == [restarted_ping] and star_map[sdk].initialized


@pytest.mark.asyncio
async def test_background_start_limits_local_runners_and_cancels_pending_work(
    manager: PluginManager, monkeypatch
):
    """An offline Runner must neither stall boot nor consume a local startup slot."""
    from astrbot.core.star.sdk_bridge.ws_listener import ExternalRunnerListener

    root = Path(manager.plugin_store_path)
    for i in range(5):
        write_sdk_plugin(
            root / f"local_{i}",
            "from astrbot_plugin import Star\nclass TestPlugin(Star): pass\n",
            # Keep all five on the dedicated environment preparation path.
            capabilities=[{"id": "plugin.reload"}],
        )
    (Path(manager.plugin_config_path) / "sdk_bridge_external.json").write_text(
        json.dumps(
            {
                "listen": "127.0.0.1:0",
                "plugins": [
                    {"name": "remote", "plugin_id": "test/remote", "token": "remote"}
                ],
            }
        ),
        "utf-8",
    )
    waiting = asyncio.Event()
    start = ExternalRunnerListener.start
    started = asyncio.Queue()
    active = set()

    async def wait_for_connection(listener):
        await start(listener)
        waiting.set()

    async def prepare_env(directory, logger):
        active.add(directory.name)
        started.put_nowait(directory.name)
        try:
            await asyncio.Event().wait()
        finally:
            active.remove(directory.name)

    monkeypatch.setattr(ExternalRunnerListener, "start", wait_for_connection)
    monkeypatch.setattr(
        "astrbot.core.star.sdk_bridge.runners.ensure_plugin_venv", prepare_env
    )
    async with asyncio.timeout(10):
        try:
            assert await manager.reload(background=True) == (True, None)
            await waiting.wait()
            remote = star_map["sdk_bridge.remote"]
            assert manager.get_runtime_status(remote)["state"] == "waiting_connection"
            first = [await started.get() for _ in range(4)]
            assert active == set(first)
            plugin = star_map[f"sdk_bridge.{first[0]}"]
            assert manager.get_runtime_status(plugin)["state"] == "starting"
            await manager.turn_off_plugin(plugin.name)
            assert await started.get() not in first
            assert first[0] not in active
            assert not plugin.activated and not plugin.initialized
            assert manager.get_runtime_status(plugin)["state"] == "stopped"
        finally:
            await manager.cancel_pending_starts()
    assert not active and not manager._runner_pool.listeners
    assert not manager.failed_plugin_dict


@pytest.mark.asyncio
async def test_background_start_defers_native_consumer_until_sdk_is_ready(
    manager: PluginManager, monkeypatch, temp_db, resource_preferences
):
    """Preserve commands and dependent startup across a provider replacement."""
    from astrbot.core.star import command_management
    from astrbot.core.star.sdk_bridge.venv import ensure_plugin_venv

    await temp_db.initialize()
    monkeypatch.setattr(command_management, "db_helper", temp_db)
    monkeypatch.setattr(
        "astrbot.core.star.star_manager.sync_command_configs",
        command_management.sync_command_configs,
    )
    await temp_db.upsert_command_config(
        "sdk_bridge.slow_ping", "plugin_slow", "sdk_bridge.slow", "ping", enabled=False
    )
    root = Path(manager.plugin_store_path)
    write_sdk_plugin(
        root / "slow",
        """from astrbot_plugin import Star, on
class TestPlugin(Star):
    @on.command("ping")
    async def ping(self, event):
        yield "pong"
""",
        capabilities=[{"id": "message.receive"}],
    )
    native = root / "dependent"
    native.mkdir()
    (native / "metadata.yaml").write_text(
        "name: dependent\nauthor: Local\nversion: 1.0.0\ndesc: Native consumer\n"
        "dependencies:\n  astrbot/plugin_slow: '>=1,<2'\n",
        "utf-8",
    )
    (native / "main.py").write_text(
        """from astrbot.api.star import Star
from astrbot.api.event import filter

class Main(Star):
    @filter.on_astrbot_loaded()
    async def loaded(self):
        provider = self.context.get_registered_star("plugin_slow")
        await self.context.storage.set("ready", provider.initialized)
        self.context.get_event_queue().put_nowait(provider.initialized)
""",
        "utf-8",
    )
    release = asyncio.Event()
    preparing = asyncio.Event()

    async def prepare_env(directory, logger):
        preparing.set()
        await release.wait()
        return await ensure_plugin_venv(directory, logger)

    monkeypatch.setattr(
        "astrbot.core.star.sdk_bridge.runners.ensure_plugin_venv", prepare_env
    )
    handlers = star_handlers_registry.get_handlers_by_module_name
    async with asyncio.timeout(15):
        try:
            assert await manager.reload(background=True) == (True, None)
            consumer = star_map["data.plugins.dependent.main"]
            assert manager.get_runtime_status(consumer)["state"] == "waiting_dependency"
            assert not handlers("sdk_bridge.slow")
            assert manager.context.get_event_queue().empty()
            await preparing.wait()
            manager.core_started = True
            assert await manager.reload("plugin_slow") == (True, None)
            release.set()
            assert await manager.context.get_event_queue().get() is True
            assert (
                await resource_preferences.get_async(
                    "plugin", consumer.plugin_id, "ready"
                )
                is True
            )
            (ping,) = handlers("sdk_bridge.slow")
            assert not ping.enabled
            assert consumer.initialized
            assert not manager.failed_plugin_dict
        finally:
            await manager.cancel_pending_starts()


@pytest.mark.asyncio
async def test_handler_parity_through_pipeline(manager: PluginManager):
    """Run equivalent native and SDK decorators through matching and invocation."""
    root = Path(manager.plugin_store_path)
    native = root / "native_filters"
    native.mkdir()
    (native / "metadata.yaml").write_text(
        "name: native_filters\nauthor: Local\nversion: 1.0.0\ndesc: Native filters\n",
        encoding="utf-8",
    )
    (native / "main.py").write_text(
        """from astrbot.api.event import filter
from astrbot.api.star import Star

platforms = filter.PlatformAdapterType.WEBCHAT | filter.PlatformAdapterType.TELEGRAM

class Main(Star):
    @filter.command_group("team")
    async def team(self, event): pass

    @team.group("jobs")
    async def jobs(self, event): pass

    @filter.permission_type(filter.PermissionType.ADMIN)
    @filter.event_message_type(filter.EventMessageType.PRIVATE_MESSAGE)
    @filter.platform_adapter_type(platforms)
    @jobs.command("add", alias={"plus"})
    async def add(self, event, left: int, right: int = 2):
        yield event.plain_result(str(left + right))

    @filter.permission_type(filter.PermissionType.ADMIN)
    @filter.event_message_type(filter.EventMessageType.PRIVATE_MESSAGE)
    @filter.platform_adapter_type(platforms)
    @filter.regex("^status$")
    async def status(self, event):
        yield event.plain_result("ready")
""",
        encoding="utf-8",
    )
    write_sdk_plugin(
        root / "sdk_filters",
        """from astrbot_plugin import Star, on
from astrbot_plugin.events import MessageType, SenderRole

scope = dict(message_types=(MessageType.PRIVATE,), platforms=("webchat", "telegram"),
             roles=(SenderRole.ADMIN,))

class TestPlugin(Star):
    @on.command("team jobs add", aliases=("team jobs plus",), **scope)
    async def add(self, event, left: int, right: int = 2):
        assert event.command.path == "team jobs add"
        assert event.command.arguments == {"left": left, "right": right}
        yield event.plain_result(str(left + right))

    @on.message(regex="^status$", **scope)
    async def status(self, event):
        assert event.command is None
        yield event.plain_result("ready")

    @on.command("next")
    async def next_number(self, number: int = 4):
        yield str(number + 1)
""",
        capabilities=[{"id": "message.receive"}],
    )
    assert await manager.load() == (True, None)
    config = manager.context.get_config()
    config["wake_prefix"] = ["/"]
    config["admins_id"] = []
    config["platform_settings"]["no_permission_reply"] = False
    manager.context.astrbot_config_mgr.get_conf.return_value = config
    ctx = PipelineContext(config, manager, "test")
    wake, invoke = WakingCheckStage(), StarRequestSubStage()
    await wake.initialize(ctx)
    await invoke.initialize(ctx)

    async def dispatch(
        text, platform="webchat", role="admin", kind=MessageType.FRIEND_MESSAGE
    ):
        event = core_event(text)
        event.platform_meta.name = platform
        event.role = role
        event.message_obj.type = event.session.message_type = kind
        await wake.process(event)
        event.send.assert_not_called()
        if event.is_stopped():
            return []
        return [event.get_result().chain[0].text async for _ in invoke.process(event)]

    # Give each plugin the same inputs, so a permission denial cannot mask the other.
    for plugin in ("native_filters", "plugin_sdk_filters"):
        config["plugin_set"] = [plugin]
        assert await dispatch("/team jobs add 4") == ["6"], plugin
        assert await dispatch("/team jobs plus 4 5", "telegram") == ["9"], plugin
        assert await dispatch("/jobs add 4") == [], plugin
        assert await dispatch("/status") == ["ready"], plugin
        assert await dispatch("/status-report") == [], plugin
        for text in ("/team jobs add 4", "/status"):
            assert await dispatch(text, "discord") == [], plugin
            assert await dispatch(text, role="member") == [], plugin
            assert await dispatch(text, kind=MessageType.GROUP_MESSAGE) == [], plugin
        # Excluded events must never reach parameter validation or send usage errors.
        assert await dispatch("/team jobs add", "discord") == [], plugin
        owner = next(p for p in star_registry if p.name == plugin)
        calls = manager.get_runtime_status(owner)["calls"]
        assert calls["total"] == 3
        assert calls["failed"] == calls["active"] == 0

    config["plugin_set"] = ["plugin_sdk_filters"]
    assert await dispatch("/next") == ["5"]
    event = core_event("/next")
    await wake.process(event)
    ongoing = invoke.process(event)
    await anext(ongoing)
    sdk = next(p for p in star_registry if p.name == "plugin_sdk_filters")
    active = manager.get_runtime_status(sdk)["calls"]
    assert active["active"] == len(active["oldest"]) == 1
    await ongoing.aclose()
    closed = manager.get_runtime_status(sdk)["calls"]
    assert closed["active"] == 0 and closed["cancelled"] == 1
    assert closed["total"] == active["total"]


@pytest.mark.asyncio
@pytest.mark.parametrize("delete_data", [False, True])
async def test_shared_runner_uninstall_owns_only_its_files(
    manager, temp_data_dir, delete_data
):
    """The second installation name matches the first plugin's legacy data key."""
    members = [("alice", "weather"), ("bob", "alice_weather")]
    for author, name in members:
        root = Path(manager.plugin_store_path) / name
        write_sdk_plugin(
            root,
            """from astrbot_plugin import Star, lifecycle

class TestPlugin(Star):
    @lifecycle.startup
    async def start(self):
        ctx = self.context
        asset = await ctx.assets.upload(ctx.plugin.id.encode())
        (ctx.data_dir / "asset").write_text(asset.id)
""",
        )
        manifest = root / "metadata.yaml"
        metadata = yaml.safe_load(manifest.read_text("utf-8"))
        metadata.update(author=author, name=name)
        manifest.write_text(yaml.safe_dump(metadata), "utf-8")

    assert await manager.load() == (True, None)
    first, second = (manager._runtimes[f"sdk_bridge.{name}"] for _, name in members)
    assert first.session.supervisor is second.session.supervisor
    files = {}
    for author, name in members:
        marker = temp_data_dir / "plugin_data" / name / "asset"
        assets = temp_data_dir / "sdk_assets" / author / name
        blob = assets / f"{marker.read_text()}.bin"
        assert blob.read_bytes() == f"{author}/{name}".encode()
        descriptor = blob.with_suffix(".json")
        assert json.loads(descriptor.read_text())["owner"] == f"{author}/{name}"
        files[name] = (marker, blob, descriptor)

    await manager.uninstall_plugin("alice_weather", delete_data=delete_data)
    assert all(path.is_file() for path in files["weather"])
    assert all(path.exists() != delete_data for path in files["alice_weather"])
    assert await first.host.client().ping()


def test_legacy_data_requires_proven_ownership_and_a_missing_destination(
    temp_data_dir, monkeypatch
):
    monkeypatch.setenv("ASTRBOT_ROOT", str(temp_data_dir.parent))
    root = temp_data_dir / "plugins" / "weather"
    data = temp_data_dir / "plugin_data"
    legacy = data / "alice_weather"
    legacy.mkdir(parents=True)
    (legacy / "file").write_text("old")
    current = prepare_plugin_data(root, "alice/weather")
    assert current == data / "weather" and not list(current.iterdir())
    # A colliding installation must not read or delete somebody else's old data.
    collision = root.with_name("alice_weather")
    with pytest.raises(ValueError, match="ownership"):
        prepare_plugin_data(collision, "bob/alice_weather")
    delete_plugin_data(collision, "bob/alice_weather", sdk=True)
    (temp_data_dir / "sdk_assets" / legacy.name).mkdir(parents=True)
    delete_plugin_data(collision, "bob/alice_weather", sdk=False)
    (data / ".owners" / legacy.name).write_text("alice/weather")
    (current / "file").write_text("new")
    prepare_plugin_data(root, "alice/weather")
    assert (current / "file").read_text() == "new"
    assert (legacy / "file").read_text() == "old"
    delete_plugin_data(root, "alice/weather", sdk=True)
    assert not current.exists()
    prepare_plugin_data(root, "alice/weather")
    assert not legacy.exists() and (current / "file").read_text() == "old"


@pytest.fixture
def remote_plugin(manager, tmp_path):
    root = tmp_path / "Remote"
    write_sdk_plugin(
        root,
        "from astrbot_plugin import Star\nclass TestPlugin(Star): pass\n",
        capabilities=[{"id": "message.receive"}],
    )
    config = Path(manager.plugin_config_path) / "sdk_bridge_external.json"
    original = {
        "listen": "127.0.0.1:0",
        "plugins": [{"name": "old", "plugin_id": "test/existing", "token": "private"}],
    }
    config.write_text(json.dumps(original), encoding="utf-8")
    return root, config, original


@asynccontextmanager
async def _remote_review(manager, manifest, mode="reverse"):
    """Exchange just the pre-initialization frame absent from the pinned SDK."""
    async with asyncio.timeout(10), AsyncExitStack() as stack:
        if mode == "reverse":
            pairing = await manager.begin_remote_plugin(mode)
            assert await manager.remote_plugin_status(pairing["ticket"]) == {}
            token = pairing["token"]
            socket = await stack.enter_async_context(
                websockets.connect(
                    f"ws://{pairing['listen']}",
                    additional_headers={"Authorization": f"Bearer {token}"},
                    proxy=None,
                )
            )
        else:
            peers = asyncio.Queue()

            async def accept(socket):
                peers.put_nowait(socket)
                await socket.wait_closed()

            server = await stack.enter_async_context(
                websockets.serve(accept, "127.0.0.1", 0)
            )
            url = f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}"
            token = "forward-secret"
            pairing = await manager.begin_remote_plugin(mode, url, token)
            assert set(pairing) == {"ticket"}
            socket = await peers.get()
            assert socket.request.headers["Authorization"] == f"Bearer {token}"
        stack.push_async_callback(manager.cancel_pending_starts)
        ticket = pairing["ticket"]
        request = decode_frame(await socket.recv())
        assert isinstance(request, RequestFrame)
        assert request.method == "describe" and not request.params
        await socket.send(encode_frame(ResponseFrame(request.id, manifest)))
        await asyncio.wait([manager._remote_plugins[ticket].task])
        status = await manager.remote_plugin_status(ticket)
        assert token not in json.dumps(status) and "private" not in json.dumps(status)
        yield socket, ticket, status["permission_review"]


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["forward", "reverse"])
async def test_register_remote_plugin(manager, remote_plugin, mode):
    """Initialize only the reviewed peer and preserve unrelated installations."""
    root, config, original = remote_plugin
    manifest = dict(read_metadata(root))
    manifest["capabilities"]["optional"] = [{"id": "plugin.reload"}]
    manifest.update(token="untrusted", config_schema_path="private.json")
    async with _remote_review(manager, manifest, mode) as (socket, ticket, review):
        assert not star_registry and json.loads(config.read_text()) == original
        assert review["name"] == "plugin_Remote"
        grants = {entry["id"]: entry["granted"] for entry in review["capabilities"]}
        assert grants["message.receive"] and grants["storage.kv"]
        assert not grants["plugin.reload"]
        runner = PluginServer(
            root, transport=WebSocketTransport(socket), data_dir=root / "data"
        )
        async with asyncio.TaskGroup() as group:
            group.create_task(runner.serve())
            await manager.decide_remote_plugin(ticket, True)
            (plugin,) = star_registry
            assert plugin.initialized and plugin.name == "plugin_remote"
            slot = json.loads(config.read_text())["plugins"][-1]
            assert slot["plugin_id"] == "astrbot/plugin_remote"
            assert slot["capabilities"] == ["message.receive"]
            assert ("url" in slot) == (mode == "forward")
            assert slot["token"] != "untrusted" and "config_schema_path" not in slot
            await manager.uninstall_plugin(plugin.name)
        assert json.loads(config.read_text()) == original
        assert not manager._runner_pool.listeners


@pytest.mark.asyncio
@pytest.mark.parametrize("disconnect", [True, False])
async def test_remote_review_abandoned(manager, remote_plugin, disconnect):
    """A cancelled or disconnected review must not initialize or keep its token."""
    root, config, original = remote_plugin
    async with _remote_review(manager, read_metadata(root)) as (socket, ticket, _):
        if disconnect:
            await socket.close()
            with pytest.raises(PluginInstallError, match="disconnected"):
                await manager.decide_remote_plugin(ticket, True)
        else:
            await manager.decide_remote_plugin(ticket, False)
        assert not [frame async for frame in socket]
        with pytest.raises(PluginInstallError, match="expired"):
            await manager.decide_remote_plugin(ticket, True)
        assert not manager._runner_pool.listeners
        assert not star_registry and json.loads(config.read_text()) == original


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("name", "permission", "error"),
    [
        ("plugin_remote", "plugin.reload", "required"),
        ("existing", "message.receive", "already installed"),
        ("saved", "message.receive", "existing configuration"),
        ("../escape", "message.receive", "metadata"),
    ],
)
async def test_remote_registration_rejects_unsafe_declarations(
    manager, remote_plugin, name, permission, error
):
    """Never forward an old installation's credentials or grant special access."""
    root, config, original = remote_plugin
    (config.parent / "saved_config.json").write_text(
        '{"secret":true}', encoding="utf-8"
    )
    manifest = dict(
        read_metadata(root), name=name, capabilities={"required": [{"id": permission}]}
    )
    with pytest.raises(PluginInstallError, match=error):
        async with _remote_review(manager, manifest) as (_, ticket, _):
            await manager.decide_remote_plugin(ticket, True)
    assert not star_registry and json.loads(config.read_text()) == original
    assert not manager._runner_pool.listeners


@pytest.mark.asyncio
async def test_remote_registration_rolls_back_failed_load(manager, remote_plugin):
    """A failed initialize must revoke both the staged config and the live socket."""
    root, config, original = remote_plugin
    (root / "main.py").write_text(
        "raise RuntimeError('failed import')\n", encoding="utf-8"
    )
    async with _remote_review(manager, read_metadata(root)) as (socket, ticket, _):
        runner = PluginServer(
            root, transport=WebSocketTransport(socket), data_dir=root / "data"
        )
        async with asyncio.TaskGroup() as group:
            group.create_task(runner.serve())
            with pytest.raises(PluginInstallError):
                await manager.decide_remote_plugin(ticket, True)
        assert json.loads(config.read_text()) == original
        assert not star_registry and not star_map and not manager.failed_plugin_dict
        assert not manager._runner_pool.listeners and not manager._runner_pool.prepared


@pytest.mark.asyncio
async def test_external_runtimes_share_listener_until_last_stop(
    manager, tmp_path, monkeypatch
):
    """Verify ownership of a shared listener with two real remote Runners."""
    from astrbot.core.star.sdk_bridge.ws_listener import ExternalRunnerListener

    monkeypatch.chdir(tmp_path)
    config = Path(manager.plugin_config_path) / "sdk_bridge_external.json"
    slots = []
    for name in ("first", "second"):
        write_sdk_plugin(
            tmp_path / name,
            """from astrbot_plugin import Star, lifecycle

class TestPlugin(Star):
    @lifecycle.startup
    async def start(self):
        (self.context.data_dir / "remote").touch()
""",
        )
        slots.append(
            {"name": name, "plugin_id": f"astrbot/plugin_{name}", "token": name}
        )
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text(
        json.dumps({"listen": "127.0.0.1:0", "plugins": slots}), encoding="utf-8"
    )
    processes = []
    start = ExternalRunnerListener.start

    async def dial(listener):
        # Dial only after the slot is registered, using the actual ephemeral port.
        await start(listener)
        name = slots[len(processes)]["name"]
        processes.append(
            await spawn_ws_runner(
                tmp_path / name, f"ws://127.0.0.1:{listener.port}", name
            )
        )

    monkeypatch.setattr(ExternalRunnerListener, "start", dial)
    try:
        # A failed external installation can be retried without a local directory.
        manager.failed_plugin_dict["first"] = {"error": "disconnected"}
        assert await asyncio.wait_for(manager.reload_failed_plugin("first"), 15) == (
            True,
            None,
        )
        assert "first" not in manager.failed_plugin_dict
        assert await asyncio.wait_for(manager.load(), timeout=15) == (True, None)
        # External slots return immediately. Both real connections must become ready.
        async with asyncio.timeout(15):
            assert all(await asyncio.gather(*manager._pending_starts.values()))
        assert len(processes) == 2
        first, second = star_registry
        assert first.runtime_kind is second.runtime_kind is PluginRuntimeKind.SDK
        assert manager.get_runtime_status(first)["runner"]["transport"] == "websocket"
        await manager.uninstall_plugin(first.name, delete_data=True)
        assert json.loads(config.read_text())["plugins"] == slots[1:]
        assert (tmp_path / "data/sdk-plugins/astrbot_plugin_first/remote").is_file()
        assert len(manager._runner_pool.listeners) == 1
        assert second.initialized
        assert await manager._runtimes[second.module_path].host.client().ping()
        await manager.turn_off_plugin(second.name)
        assert not manager._runner_pool.listeners
    finally:
        for process in processes:
            if process.returncode is None:
                process.terminate()
            await process.wait()


@pytest.mark.asyncio
async def test_in_process_preview_waits_for_confirmation(
    manager: PluginManager, tmp_path
):
    """Preview an upload without installing dependencies or importing plugin code."""
    source = tmp_path / "native_preview"
    source.mkdir()
    (source / "metadata.yaml").write_text(
        "name: native_preview\nauthor: Local\nversion: 1.0.0\ndesc: Native preview\n",
        "utf-8",
    )
    marker = tmp_path / "imported"
    (source / "main.py").write_text(
        f"from pathlib import Path\nPath({str(marker)!r}).touch()\n"
        "from astrbot.api.star import Star\nclass Main(Star): pass\n",
        "utf-8",
    )
    archive = shutil.make_archive(
        str(tmp_path / "release"), "zip", tmp_path, source.name
    )
    with patch.object(manager, "_ensure_plugin_requirements") as requirements:
        pending = await manager.install_plugin_from_file(archive, preview=True)
        requirements.assert_not_called()
    assert isinstance(pending, PendingPluginInstall)
    with pending.directory:
        assert pending.review["runtime_kind"] == "in_process"
        assert pending.review["capabilities"] == []
        assert not (Path(manager.plugin_store_path) / source.name).exists()
        assert not marker.exists()
        await manager.confirm_plugin_install(pending)
    assert marker.exists() and star_registry[0].initialized


@pytest.mark.asyncio
@pytest.mark.parametrize("upgrade", ["zip", "broken_schema", "manual"])
async def test_disabled_native_upgrade_stays_disabled_until_enabled(
    manager, resource_preferences, tmp_path, upgrade
):
    """Switching runtimes must not run a disabled plugin, even after reload."""
    root = Path(manager.plugin_store_path) / "plugin_test"
    root.mkdir()
    (root / "metadata.yaml").write_text(
        "name: plugin_test\nauthor: AstrBot\nversion: 1.0.0\ndesc: Native\n", "utf-8"
    )
    (root / "main.py").write_text(
        """from astrbot.api.star import Star, StarTools
class Main(Star):
    async def initialize(self):
        (StarTools.get_data_dir() / "saved").write_text("native")
""",
        "utf-8",
    )
    assert await manager.load() == (True, None)
    await manager.turn_off_plugin("plugin_test")
    marker = tmp_path / "started"
    source = tmp_path / "test"
    write_sdk_plugin(
        source,
        f"""from pathlib import Path
from astrbot_plugin import Star, lifecycle

class TestPlugin(Star):
    @lifecycle.startup
    async def start(self):
        assert (self.context.data_dir / "saved").read_text() == "native"
        Path({str(marker)!r}).touch()
""",
    )
    manifest = source / "metadata.yaml"
    manifest.write_text(manifest.read_text("utf-8").replace("1.0.0", "2.0.0"), "utf-8")
    if upgrade == "manual":
        # CLI updates and direct replacements bypass the manager's installer.
        shutil.rmtree(root)
        source.rename(root)
        assert await manager.reload() == (True, None)
    else:
        if upgrade == "broken_schema":
            (source / "_conf_schema.json").write_text("{", "utf-8")
        archive = shutil.make_archive(
            str(tmp_path / "release"), "zip", tmp_path, source.name
        )
        pending = await manager.install_plugin_from_file(archive, preview=True)
        with pending.directory:
            if upgrade == "broken_schema":
                with pytest.raises(PluginInstallError, match="已恢复原版本"):
                    await manager.confirm_plugin_install(pending)
                original = "data.plugins.plugin_test.main"
                assert await resource_preferences.global_get("inactivated_plugins") == [
                    original
                ]
                assert not star_map[original].activated and not marker.exists()
                return
            await manager.confirm_plugin_install(pending)
    path = "sdk_bridge.plugin_test"
    assert not marker.exists()
    assert await resource_preferences.global_get("inactivated_plugins") == [path]
    assert await manager.reload() == (True, None)
    current = star_map[path]
    assert (
        current.version == "2.0.0" and not current.activated and not current.initialized
    )
    assert path not in manager._runtimes and not marker.exists()
    await manager.turn_on_plugin(current.name)
    assert marker.exists() and star_map[path].initialized
    assert await resource_preferences.global_get("inactivated_plugins") == []


@pytest.mark.asyncio
async def test_disabled_installation_tracks_entry_changes_and_owner(
    manager, resource_preferences, tmp_path
):
    """Upgrade an old path-only switch without disabling another author's plugin."""
    root = Path(manager.plugin_store_path) / "weather"
    root.mkdir()
    manifest = root / "metadata.yaml"
    manifest.write_text(
        "name: weather\nauthor: Alice\nversion: 1.0.0\ndesc: Test\n", "utf-8"
    )
    marker = tmp_path / "imported"
    (root / "main.py").write_text(
        f"from pathlib import Path\nPath({str(marker)!r}).touch()\n"
        "from astrbot.api.star import Star\nclass Main(Star): pass\n",
        "utf-8",
    )
    await resource_preferences.global_put(
        "inactivated_plugins", ["data.plugins.weather.weather"]
    )
    assert await manager.load() == (True, None)
    assert not marker.exists()
    assert await resource_preferences.global_get("inactivated_plugins") == [
        "data.plugins.weather.main"
    ]
    manifest.write_text(manifest.read_text("utf-8").replace("1.0.0", "2.0.0"), "utf-8")
    assert await manager.reload("weather") == (True, None)
    assert star_registry[0].version == "2.0.0" and not marker.exists()

    manifest.write_text(manifest.read_text("utf-8").replace("Alice", "Bob"), "utf-8")
    assert await manager.reload() == (True, None)
    assert star_registry[0].plugin_id == "bob/weather" and star_registry[0].initialized
    assert marker.exists()


@pytest.mark.asyncio
@pytest.mark.parametrize("late_failure", [False, True])
async def test_native_update_isolated_from_broken_external_config(
    manager, tmp_path, monkeypatch, late_failure
):
    """Disk, registrations and live runtime must agree after commit or rollback."""
    root = Path(manager.plugin_store_path) / "native"
    root.mkdir()
    manifest = "name: native\nauthor: AstrBot\nversion: 1.0.0\ndesc: Native\n"
    (root / "metadata.yaml").write_text(manifest, "utf-8")
    (root / "main.py").write_text(
        "from astrbot.api.star import Star\nclass Main(Star): pass\n", "utf-8"
    )
    assert await manager.load() == (True, None)
    (Path(manager.plugin_config_path) / "sdk_bridge_external.json").write_text(
        "{", "utf-8"
    )
    source = tmp_path / "native"
    source.mkdir()
    (source / "metadata.yaml").write_text(manifest.replace("1.0.0", "2.0.0"), "utf-8")
    stopped = tmp_path / "stopped"
    (source / "main.py").write_text(
        "from pathlib import Path\nfrom astrbot.api.star import Star\n"
        f"class Main(Star):\n    async def terminate(self):\n        Path({str(stopped)!r}).touch()\n",
        "utf-8",
    )
    archive = shutil.make_archive(
        str(tmp_path / "upgrade"), "zip", tmp_path, source.name
    )
    path = "data.plugins.native.main"
    if late_failure:
        load = manager.load

        async def fail_after_start(**kwargs):
            result = await load(**kwargs)
            if star_map[path].version == "2.0.0":
                return False, "late load failure"
            return result

        monkeypatch.setattr(manager, "load", fail_after_start)
        with pytest.raises(Exception, match="late load failure"):
            await manager.install_plugin_from_file(archive)
        assert stopped.exists()
    else:
        await manager.install_plugin_from_file(archive)
        assert await manager.reload("native") == (True, None)
        assert not (await manager.load())[0]
    (current,) = star_registry
    assert star_map[path] is current is manager._runtimes[path].metadata
    assert current.initialized and current.version == (
        "1.0.0" if late_failure else "2.0.0"
    )
    assert current.version in (root / "metadata.yaml").read_text("utf-8")


@pytest.mark.asyncio
async def test_sdk_upload_approval_and_upgrade(manager: PluginManager, tmp_path):
    """Approve the archive once, then upgrade with the same permissions."""
    source = tmp_path / "approved"
    marker = tmp_path / "imported"
    write_sdk_plugin(
        source,
        f"from pathlib import Path\nPath({str(marker)!r}).touch()\n"
        "from astrbot_plugin import Star\nclass TestPlugin(Star): pass\n",
        capabilities=[{"id": "message.receive"}, {"id": "plugin.reload"}],
    )
    archive = shutil.make_archive(
        str(tmp_path / "release"), "zip", tmp_path, source.name
    )
    pending = await manager.install_plugin_from_file(archive)
    assert isinstance(pending, PendingPluginInstall)
    with pending.directory:
        assert not star_registry and not marker.exists()
        assert not (Path(manager.plugin_store_path) / "plugin_approved").exists()
        await manager.confirm_plugin_install(pending)
    assert marker.exists()
    (original,) = star_registry
    assert original.initialized and original.version == "1.0.0"
    host = manager._runtimes[original.module_path].host
    assert host.grants["plugin.reload"].scope["targets"] == ()

    manifest = source / "metadata.yaml"
    manifest.write_text(manifest.read_text("utf-8").replace("1.0.0", "2.0.0"), "utf-8")
    archive = shutil.make_archive(
        str(tmp_path / "release"), "zip", tmp_path, source.name
    )
    pending = await manager.install_plugin_from_file(archive, preview=True)
    assert isinstance(pending, PendingPluginInstall)
    with pending.directory:
        assert pending.review["runtime_kind"] == "sdk"
        assert pending.review["previous_version"] == "1.0.0"
        assert original.initialized and star_registry == [original]
    archive = shutil.make_archive(
        str(tmp_path / "release"), "zip", tmp_path, source.name
    )
    result = await manager.install_plugin_from_file(archive)
    assert result["name"] == original.name
    (current,) = star_registry
    assert current.initialized and current.version == "2.0.0"


@pytest.mark.asyncio
async def test_sdk_new_permission_and_failed_start_restore_old_runner(
    manager: PluginManager, tmp_path
):
    """Keep the old Runner live until approval, then recover after a startup failure."""
    installed = Path(manager.plugin_store_path) / "recover"
    write_sdk_plugin(
        installed, "from astrbot_plugin import Star\nclass TestPlugin(Star): pass\n"
    )
    assert await manager.load() == (True, None)
    (original,) = star_registry
    config = Path(manager.plugin_config_path) / "recover_config.json"
    config.write_text('{"saved": true}', "utf-8")
    staged = tmp_path / "recover"
    write_sdk_plugin(
        staged,
        f"from pathlib import Path\nPath({str(config)!r}).write_text('{{}}')\n"
        "raise RuntimeError('failed startup')\n",
        capabilities=[{"id": "message.send"}],
    )
    archive = shutil.make_archive(
        str(tmp_path / "release"), "zip", tmp_path, staged.name
    )
    pending = await manager.install_plugin_from_file(archive)
    assert isinstance(pending, PendingPluginInstall)
    with pending.directory:
        assert [p["id"] for p in pending.review["capabilities"] if p["added"]] == [
            "message.send"
        ]
        assert original.initialized and json.loads(config.read_text("utf-8")) == {
            "saved": True
        }
        with pytest.raises(PluginInstallError, match="已恢复原版本"):
            await manager.confirm_plugin_install(pending)
    (restored,) = star_registry
    assert restored is not original and restored.initialized
    assert json.loads(config.read_text("utf-8")) == {"saved": True}
    assert not manager.failed_plugin_dict


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["reload", "crash", "retry"])
async def test_automatic_sdk_runner_grouping(
    manager, temp_data_dir, monkeypatch, action
):
    """Exercise independent dispatch, member reload and recovery in real processes."""
    from astrbot.core.star.sdk_bridge.supervisor import SupervisorTiming

    monkeypatch.setattr(
        "astrbot.core.star.sdk_bridge.venv.get_astrbot_data_path",
        lambda: str(temp_data_dir),
    )
    names = ["alpha", "beta", "other"]
    for name in names:
        capabilities = [{"id": "message.receive"}]
        if name == "alpha":
            capabilities.append({"id": "skill.provide"})
        elif name == "other":
            capabilities.append({"id": "plugin.reload"})
        write_sdk_plugin(
            Path(manager.plugin_store_path) / name,
            f"""import asyncio
import os
from pathlib import Path
from astrbot_plugin import Star, lifecycle, on

fail_once = Path(__file__).with_name("fail_once")
if fail_once.exists():
    fail_once.unlink()
    raise ValueError("transient initialization failure")

class TestPlugin(Star):
    @lifecycle.startup
    async def start(self):
        while Path(__file__).with_name("wait").exists():
            await asyncio.sleep(0.02)

    @lifecycle.shutdown
    async def shutdown(self, event):
        await self.context.storage.get("shutdown")
        Path(__file__).with_name("stopped").touch()

    @on.command("{name}")
    async def who(self, event):
        yield f"{name}:{{os.getpid()}}"
""",
            capabilities=capabilities,
        )

    async def pid(name):
        event = core_event(name)
        handler = star_handlers_registry.star_handlers_map[f"sdk_bridge.{name}_who"]
        async for _ in handler.handler(event):
            pass
        member, process = event.get_result().chain[0].text.split(":")
        assert member == name
        return int(process)

    async with asyncio.timeout(45):
        assert await manager.load(background=True) == (True, None)
        assert all(await asyncio.gather(*manager._pending_starts.values()))
        first, second, other = await asyncio.gather(*(pid(n) for n in names))
        assert first == second != other
        a, b = [manager._runtimes[f"sdk_bridge.{n}"] for n in names[:2]]
        shared = a.session.supervisor
        assert shared is b.session.supervisor
        assert shared is not manager._runtimes["sdk_bridge.other"].session.supervisor
        assert a.host.client() is not b.host.client()
        original = shared.runner.worker
        if action != "reload":
            if action == "retry":
                (a.root / "fail_once").touch()
                (b.root / "wait").touch()
            restarted = asyncio.Queue()
            shared.timing = SupervisorTiming(base_backoff=0.05)
            for runtime in (a, b):

                async def publish(handshake, member=runtime):
                    await member._publish_connection(handshake)
                    restarted.put_nowait(member)

                runtime.session.on_connected = publish
            for count in (1, 2) if action == "crash" else (1,):
                await shared.runner.abort()
                if action == "retry":
                    # A failed member must recover before its slow peer is ready.
                    assert await restarted.get() is a
                    (b.root / "wait").unlink()
                    assert await restarted.get() is b
                else:
                    assert {await restarted.get(), await restarted.get()} == {a, b}
                assert all(r.session.restart_count == count for r in (a, b))
                left, right = await asyncio.gather(pid("alpha"), pid("beta"))
                assert (left == right) == (action == "crash" and count == 1)
                assert first not in (left, right)
                if count == 1 and action == "crash":
                    assert a.session.supervisor is b.session.supervisor is shared
            assert a.session.supervisor is not b.session.supervisor
            assert (b.session.supervisor is shared) == (action == "retry")
        else:
            assert await manager.reload("plugin_alpha") == (True, None)
            assert (a.root / "stopped").exists()
            assert await pid("alpha") != first
            assert await pid("beta") == second
            await manager.turn_off_plugin("plugin_beta")
        await asyncio.wait_for(original.wait_exited(), timeout=5)
        assert await pid("other") == other
