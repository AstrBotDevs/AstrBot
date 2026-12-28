from types import ModuleType
from unittest.mock import AsyncMock, MagicMock

import pytest

from astrbot.core.star import command_management as management
from astrbot.core.star import star_manager
from astrbot.core.star.filter.command import CommandFilter
from astrbot.core.star.filter.permission import (
    COMMAND_PERMISSION_TYPES,
    PermissionType,
    PermissionTypeFilter,
)
from astrbot.core.star.runtime import in_process
from astrbot.core.star.star import StarMetadata
from astrbot.core.star.star_handler import (
    EventType,
    StarHandlerMetadata,
    StarHandlerRegistry,
)
from astrbot.core.utils.pip_installer import PipInstaller


@pytest.mark.parametrize("permission", COMMAND_PERMISSION_TYPES)
@pytest.mark.parametrize("group", [False, True])
@pytest.mark.parametrize("admin", [False, True])
@pytest.mark.parametrize("isolated", [False, True])
def test_permission_matrix(permission, group, admin, isolated):
    event = MagicMock()
    event.get_group_id.return_value = "group" if group else ""
    event.is_admin.return_value = admin
    event.get_extra.side_effect = {"_session_isolated": isolated}.get
    expected = (
        admin
        or permission == "member"
        or (permission == "group_admin" and not group)
        or (permission == "shared_group_admin" and (not group or isolated))
    )
    assert (
        PermissionTypeFilter(COMMAND_PERMISSION_TYPES[permission]).filter(event, {})
        == expected
    )


def test_shared_group_permission_requires_actual_isolation():
    event = MagicMock()
    event.get_group_id.return_value = "group"
    event.is_admin.return_value = False
    event.get_extra.side_effect = {}.get
    permission = PermissionTypeFilter(PermissionType.SHARED_GROUP_ADMIN)
    assert not permission.filter(event, {"platform_settings": {"unique_session": True}})


@pytest.fixture
def command(monkeypatch):
    async def probe(self, event):
        pass

    module = "data.plugins.permission_probe.main"
    handler = StarHandlerMetadata(
        event_type=EventType.AdapterMessageEvent,
        handler_full_name=f"{module}_probe",
        handler_name="probe",
        handler_module_path=module,
        handler=probe,
        event_filters=[PermissionTypeFilter(PermissionType.SHARED_GROUP_ADMIN)],
    )
    handler.event_filters.append(CommandFilter("probe", handler_md=handler))
    registry = StarHandlerRegistry()
    registry.append(handler)
    metadata = StarMetadata(name="permission_probe", module_path=module)
    for target in (management, star_manager, in_process):
        monkeypatch.setattr(target, "star_handlers_registry", registry)
        monkeypatch.setattr(target, "star_map", {module: metadata})
    saved = {}
    monkeypatch.setattr(
        management.sp,
        "global_get",
        AsyncMock(side_effect=lambda key, default=None: saved.get(key, default)),
    )
    monkeypatch.setattr(
        management.sp,
        "global_put",
        AsyncMock(side_effect=lambda key, value: saved.__setitem__(key, value)),
    )
    return handler, metadata, saved


@pytest.mark.asyncio
@pytest.mark.parametrize("permission", COMMAND_PERMISSION_TYPES)
@pytest.mark.parametrize("existing_filter", [False, True])
async def test_update_permission_persists_and_serializes(
    command, permission, existing_filter
):
    handler, _, saved = command
    if not existing_filter:
        handler.event_filters.pop(0)
    descriptor = await management.update_command_permission(
        handler.handler_full_name, permission
    )
    assert descriptor.permission == permission
    assert saved["alter_cmd"]["permission_probe"]["probe"]["permission"] == permission
    filters = [f for f in handler.event_filters if isinstance(f, PermissionTypeFilter)]
    assert len(filters) == 1
    assert filters[0].permission_type == COMMAND_PERMISSION_TYPES[permission]
    assert descriptor.effective_command == "probe"


@pytest.mark.asyncio
@pytest.mark.parametrize("permission", ["everyone", "invalid", ""])
async def test_invalid_permission_does_not_change_state(command, permission):
    handler, _, saved = command
    with pytest.raises(ValueError, match="Permission must"):
        await management.update_command_permission(
            handler.handler_full_name, permission
        )
    assert saved == {}
    assert management._determine_permission(handler) == "shared_group_admin"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "config",
    [
        {},
        {"alias": "renamed"},
        {"permission": "invalid"},
        {"permission": "member"},
        {"permission": "admin"},
        {"permission": "group_admin"},
        {"permission": "shared_group_admin"},
    ],
)
@pytest.mark.parametrize("existing_filter", [False, True])
async def test_plugin_load_restores_only_explicit_permission(
    command, monkeypatch, tmp_path, config, existing_filter
):
    handler, metadata, saved = command
    if not existing_filter:
        handler.event_filters.pop(0)
    saved["alter_cmd"] = {"permission_probe": {"probe": config}}
    manager = star_manager.PluginManager(MagicMock(), {}, PipInstaller(""))
    manager.plugin_store_path = str(tmp_path)
    manager.plugin_config_path = str(tmp_path / "config")
    (tmp_path / "permission_probe").mkdir()
    (tmp_path / "permission_probe" / "main.py").touch()
    monkeypatch.setattr(
        manager,
        "_import_plugin_with_dependency_recovery",
        AsyncMock(return_value=ModuleType(metadata.module_path)),
    )
    monkeypatch.setattr(manager, "_load_plugin_metadata", lambda **kwargs: None)
    monkeypatch.setattr(manager, "_rebuild_failed_plugin_info", lambda: None)
    monkeypatch.setattr(star_manager, "sync_command_configs", AsyncMock())
    success, error = await manager.load(
        specified_module_path=metadata.module_path, ignore_version_check=True
    )
    assert success, error
    expected = config.get("permission")
    if expected not in COMMAND_PERMISSION_TYPES:
        expected = "shared_group_admin" if existing_filter else "everyone"
    assert management._determine_permission(handler) == expected
    assert metadata.star_handler_full_names == [handler.handler_full_name]


@pytest.mark.asyncio
async def test_explicit_permission_replaces_member_only_scope_on_edit_and_reload(
    command,
):
    handler, metadata, saved = command
    command_filter = handler.event_filters[-1]
    handler.event_filters.clear()
    handler.add_message_filters(roles=frozenset({"member"}), command=command_filter)
    declared = handler.event_filters.copy()
    assert management._determine_permission(handler) == "member"
    assert not declared[0].filter(MagicMock(role="admin"), {})

    await management.update_command_permission(handler.handler_full_name, "admin")
    for reload in (False, True):
        if reload:
            handler.event_filters = declared.copy()
            star_manager.PluginManager._apply_command_permissions(
                metadata, saved["alter_cmd"]
            )
        assert len(handler.event_filters) == 2
        assert handler.event_filters[-1] is command_filter
        assert management._determine_permission(handler) == "admin"
        assert handler.event_filters[0].filter(MagicMock(is_admin=lambda: True), {})
        assert not handler.event_filters[0].filter(
            MagicMock(is_admin=lambda: False), {}
        )
