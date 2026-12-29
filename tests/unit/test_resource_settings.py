import json
from types import SimpleNamespace

import pytest
from mcp.types import Tool

from astrbot.core import resource_settings
from astrbot.core.agent.mcp_client import MCPClient, MCPTool
from astrbot.core.db.sqlite import SQLiteDatabase
from astrbot.core.resource_settings import ResourceRef, resolve_tools, tool_ref
from astrbot.core.utils.shared_preferences import SharedPreferences


@pytest.mark.asyncio
async def test_migration_copies_rules_before_retiring_the_old_storage(
    tmp_path, monkeypatch
):
    database = SQLiteDatabase(str(tmp_path / "data_v4.db"))
    await database.initialize()
    preferences = SharedPreferences(database, json_storage_path=tmp_path / "old.json")
    monkeypatch.setattr(resource_settings, "sp", preferences)
    disabled_plugins = ["data.plugins.notes.main"]
    legacy_tools = {
        "inactivated_llm_tools": ["search"],
        "tool_permissions": {"_default": {"search": "admin"}},
    }
    legacy_skills = {"research": {"active": False}}
    skills = tmp_path / "skills.json"
    old_switches = json.dumps({"skills": legacy_skills})
    try:
        await preferences.global_put("inactivated_plugins", disabled_plugins)
        for key, value in legacy_tools.items():
            await preferences.global_put(key, value)
        skills.write_text(old_switches)

        await resource_settings.migrate_legacy_settings(skills)
        for key, value in legacy_tools.items():
            assert await preferences.global_get(key) is None
            assert await resource_settings.legacy_setting(key, None) == value
        assert await preferences.global_get("inactivated_plugins") == disabled_plugins
        assert not skills.exists()

        skills.write_text(old_switches)
        await resource_settings.migrate_legacy_settings(skills)
        assert not skills.exists()

        replacement = json.dumps({"skills": {"research": {"active": True}}})
        skills.write_text(replacement)
        await resource_settings.migrate_legacy_settings(skills)
        assert skills.read_text() == replacement
        migrated_skills = await resource_settings.legacy_setting(
            resource_settings.LEGACY_SKILLS_KEY, {}
        )
        assert migrated_skills == legacy_skills
    finally:
        await preferences.close()
        await database.engine.dispose()


def test_grouped_selection_pins_the_source_even_with_a_legacy_name():
    first = SimpleNamespace(
        name="search",
        active=True,
        resource_ref=ResourceRef("tool", "plugin", "alice/notes", "search"),
    )
    second = SimpleNamespace(
        name="search",
        active=True,
        resource_ref=ResourceRef("tool", "plugin", "bob/notes", "search"),
    )
    groups = [
        "search",
        {
            "kind": "tool",
            "source": "plugin",
            "source_id": "alice/notes",
            "items": ["search"],
        },
    ]
    assert first.resource_ref.key == "plugin/alice%2Fnotes/tools/search"
    assert resolve_tools(["search"], [first, second]) == [second]
    assert resolve_tools(groups, [first, second]) == [first]
    assert resolve_tools(groups[1:], [second]) == []


def test_mcp_selection_and_settings_key_use_the_server_and_raw_tool_names():
    tool = MCPTool(
        Tool(name="issues.list", inputSchema={"type": "object"}),
        MCPClient(),
        "modelscope/github",
    )
    ref = tool_ref(tool)
    assert ref.source_id == "modelscope/github"
    assert ref.key == "mcp_servers/modelscope%2Fgithub/tools/issues.list"
    selection = [
        {
            "kind": "tool",
            "source": "mcp",
            "source_id": "modelscope/github",
            "items": ["issues.list"],
        },
    ]
    assert resolve_tools(selection, [tool]) == [tool]


def test_source_wide_tool_selection_follows_available_members():
    def registered(name, source_id, *, active=True):
        return SimpleNamespace(
            name=name,
            active=active,
            resource_ref=ResourceRef("tool", "mcp", source_id, name),
        )

    first = registered("first", "github")
    added = registered("added", "github")
    disabled = registered("disabled", "github", active=False)
    other = registered("other", "other-server")
    group = {"kind": "tool", "source": "mcp", "source_id": "github", "items": None}

    assert resolve_tools([group], [first, disabled, other]) == [first]
    assert resolve_tools([group], [first, added, disabled, other]) == [first, added]
    assert resolve_tools([{**group, "items": []}], [first, added]) == []


def test_filter_builtin_tools_for_persona_keeps_builtins_by_default():
    from astrbot.core.resource_settings import filter_builtin_tools_for_persona

    builtin_send = SimpleNamespace(
        name="send_message_to_user",
        active=True,
        resource_ref=ResourceRef("tool", "astrbot", None, "send_message_to_user"),
    )
    plugin_tool = SimpleNamespace(
        name="weather",
        active=True,
        resource_ref=ResourceRef("tool", "plugin", "weather-plugin", "weather"),
    )

    assert filter_builtin_tools_for_persona(None, [builtin_send, plugin_tool]) == [
        builtin_send,
        plugin_tool,
    ]
    assert filter_builtin_tools_for_persona([], [builtin_send, plugin_tool]) == [
        builtin_send,
        plugin_tool,
    ]
    assert filter_builtin_tools_for_persona(
        [
            {
                "kind": "tool",
                "source": "plugin",
                "source_id": "weather-plugin",
                "items": ["weather"],
            }
        ],
        [builtin_send, plugin_tool],
    ) == [builtin_send, plugin_tool]


def test_filter_builtin_tools_for_persona_honors_explicit_astrbot_selection():
    from astrbot.core.resource_settings import filter_builtin_tools_for_persona

    builtin_send = SimpleNamespace(
        name="send_message_to_user",
        active=True,
        resource_ref=ResourceRef("tool", "astrbot", None, "send_message_to_user"),
    )
    builtin_history = SimpleNamespace(
        name="get_group_message_history",
        active=True,
        resource_ref=ResourceRef("tool", "astrbot", None, "get_group_message_history"),
    )
    plugin_tool = SimpleNamespace(
        name="weather",
        active=True,
        resource_ref=ResourceRef("tool", "plugin", "weather-plugin", "weather"),
    )

    selection = [
        {
            "kind": "tool",
            "source": "astrbot",
            "items": ["get_group_message_history"],
        }
    ]
    assert filter_builtin_tools_for_persona(
        selection, [builtin_send, builtin_history, plugin_tool]
    ) == [builtin_history, plugin_tool]


def test_invalid_builtin_group_does_not_enable_every_tool():
    from astrbot.core.astr_agent_runtime.tools.message_tools import (
        SendMessageToUserTool,
    )
    from astrbot.core.resource_settings import filter_builtin_tools_for_persona

    send = SendMessageToUserTool()
    group = {"kind": "tool", "source": "astrbot"}
    assert filter_builtin_tools_for_persona([group], [send]) == []
    assert filter_builtin_tools_for_persona([{**group, "items": None}], [send]) == [
        send
    ]
    assert filter_builtin_tools_for_persona(
        [group, {**group, "items": [send.name]}], [send]
    ) == [send]


def test_filter_builtin_tools_for_persona_allows_disabling_all_builtins():
    from astrbot.core.resource_settings import filter_builtin_tools_for_persona

    builtin_send = SimpleNamespace(
        name="send_message_to_user",
        active=True,
        resource_ref=ResourceRef("tool", "astrbot", None, "send_message_to_user"),
    )
    plugin_tool = SimpleNamespace(
        name="weather",
        active=True,
        resource_ref=ResourceRef("tool", "plugin", "weather-plugin", "weather"),
    )

    selection = [{"kind": "tool", "source": "astrbot", "items": []}]
    assert filter_builtin_tools_for_persona(selection, [builtin_send, plugin_tool]) == [
        plugin_tool
    ]
