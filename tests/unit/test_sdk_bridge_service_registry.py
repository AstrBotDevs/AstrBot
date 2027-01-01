import asyncio
from dataclasses import replace
from typing import Protocol
from unittest.mock import AsyncMock, Mock

import pytest
from astrbot_plugin.capabilities import CapabilitySet
from astrbot_plugin.errors import CapabilityDenied, InvalidRequest
from astrbot_plugin.protocol import PROTOCOL_VERSION
from astrbot_plugin.runtime.client import PluginHandshake

from astrbot.core.star.plugin_service import PluginServiceRegistry
from astrbot.core.star.sdk_bridge.host import PluginHost
from astrbot.core.star.sdk_bridge.services.plugin_service import ServiceCallService
from astrbot.core.star.service_contract import service_contract
from astrbot.core.star.star import StarMetadata
from astrbot.core.utils.plugin_scope import plugin_scope


@pytest.fixture
def registration():
    owner = StarMetadata(author="Example", name="provider")
    registry = PluginServiceRegistry()
    host = PluginHost(
        plugin_id=owner.plugin_id,
        module_path="sdk_bridge.provider",
        context=Mock(service=registry),
        grants=CapabilitySet.from_ids("service.provide", "service.call"),
        client=Mock(),
        assets=Mock(),
        logger=Mock(),
        reload_plugin=AsyncMock(),
    )
    handshake = PluginHandshake(
        protocol_version=PROTOCOL_VERSION,
        sdk_version="0.0.1a1",
        plugin_id=owner.plugin_id,
        name=owner.name,
        version="1",
        schema_version=2,
        handlers=(),
        capabilities=("service.provide", "service.call"),
        services=(("echo", ["read", "write"]),),
    )
    return ServiceCallService(host), owner, handshake, registry


@pytest.mark.asyncio
async def test_duplicate_runner_service_preserves_native_provider(registration):
    bridge, owner, handshake, registry = registration

    @service_contract("echo")
    class Echo(Protocol):
        async def read(self): ...

    with plugin_scope(owner.plugin_id), registry._lifecycle(owner):
        registry.provide((Echo, Mock(read=AsyncMock(return_value="native"))))
    native = await registry.require(owner.plugin_id, "echo", timeout=0)
    with pytest.raises(RuntimeError, match="already registered"):
        bridge.publish(
            owner, replace(handshake, services=(("new", ["read"]), *handshake.services))
        )
    assert not registry.probe(owner.plugin_id, "new")
    assert await native.read() == "native"
    registry._remove(owner)


def test_invalid_runner_batch_rolls_back_services_and_components(registration):
    bridge, owner, handshake, registry = registration
    malformed = replace(
        handshake,
        components=(
            [{"field": "__dict__", "plugin_id": owner.plugin_id, "service_id": "echo"}],
        ),
    )
    with pytest.raises(InvalidRequest):
        bridge.publish(owner, malformed)
    assert not registry.probe(owner.plugin_id, "echo")
    assert owner.services == []


def test_service_registration_requires_matching_owner_and_grant(registration):
    bridge, owner, handshake, registry = registration
    with pytest.raises(InvalidRequest, match="owner"):
        bridge.publish(StarMetadata(author="other", name="provider"), handshake)
    bridge.host.grants = CapabilitySet.from_ids("service.call")
    with pytest.raises(CapabilityDenied, match="service.provide"):
        bridge.publish(owner, handshake)
    assert not registry.probe(owner.plugin_id, "echo")


@pytest.mark.asyncio
async def test_runner_component_fields_do_not_overwrite_host_callbacks(registration):
    bridge, owner, handshake, registry = registration
    updates = asyncio.Queue()

    async def notify(*, component, handles):
        updates.put_nowait((component, handles))

    bridge.host.client().invoke_service = notify
    bridge.host.client().is_running = True
    fields = ["client", "index", "on_services_ready", "on_services_lost"]
    requirements = [
        {"field": field, "plugin_id": owner.plugin_id, "service_id": "echo"}
        for field in fields
    ]
    try:
        bridge.publish(owner, replace(handshake, components=(requirements,)))
        index, handles = await asyncio.wait_for(updates.get(), 1)
        assert index == 0
        assert list(handles) == fields
        assert all(item["methods"] == ["read", "write"] for item in handles.values())
    finally:
        registry._remove(owner)
        await registry._drain_components()
    assert updates.get_nowait() == (0, None)
