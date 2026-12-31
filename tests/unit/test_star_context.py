from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from astrbot.core.agent.tool import FunctionTool, ToolSet
from astrbot.core.astr_agent_runtime.tools.computer_tools.python import LocalPythonTool
from astrbot.core.astr_agent_runtime.tools.computer_tools.shell import (
    LocalExecuteShellTool,
    ShellSessionTool,
)
from astrbot.core.astr_agent_runtime.tools.computer_tools.util import (
    LOCAL_NETWORK_POLICY_NOTICE,
)
from astrbot.core.provider.func_tool_manager import FunctionToolManager
from astrbot.core.provider.provider import Provider
from astrbot.core.star.context import Context
from astrbot.core.star.star import StarMetadata, star_registry


@pytest.mark.asyncio
async def test_tool_loop_agent_keeps_system_prompt_free_of_network_policy(monkeypatch):
    monkeypatch.setattr(
        "astrbot.core.astr_agent_runtime.tools.computer_tools.util.get_process_sandbox_status",
        lambda: {"status": "detected"},
    )

    async def finished_steps(_max_steps):
        for response in ():
            yield response

    runner = MagicMock()
    runner.reset = AsyncMock()
    runner.step_until_done = finished_steps
    monkeypatch.setattr(
        "astrbot.core.star.context.ToolLoopAgentRunner", lambda: runner
    )
    context = SimpleNamespace(
        provider_manager=SimpleNamespace(
            get_provider_by_id=AsyncMock(return_value=MagicMock(spec=Provider))
        ),
        get_config=MagicMock(side_effect=AssertionError("Caller policy must not be used")),
    )
    agent_config = SimpleNamespace(
        get_config=MagicMock(return_value={
            "provider_settings": {
                "image_compress_options": {"max_size": 640},
                "computer_use_runtime": "local",
                "computer_use_local_permissions": {
                    "member": {
                        "allow_execution": True,
                        "allow_network": False,
                        "filesystem_scope": "workspace",
                    }
                },
            }
        }),
    )
    tools = ToolSet([LocalExecuteShellTool(), LocalPythonTool(), ShellSessionTool()])
    await Context.tool_loop_agent(
        context,
        event=SimpleNamespace(role="admin", unified_msg_origin="caller-test"),
        chat_provider_id="test",
        tools=tools,
        system_prompt="Agent instructions.",
        agent_context=SimpleNamespace(
            context=agent_config,
            event=SimpleNamespace(role="member", unified_msg_origin="agent-test"),
        ),
    )

    agent_config.get_config.assert_called_once_with(umo="agent-test")
    assert runner.reset.await_args.kwargs["tool_image_max_size"] == 640
    request = runner.reset.await_args.kwargs["request"]
    assert request.system_prompt == "Agent instructions."
    assert LOCAL_NETWORK_POLICY_NOTICE not in request.system_prompt


@pytest.fixture(autouse=True)
def restore_star_registry():
    original_registry = list(star_registry)
    star_registry.clear()
    try:
        yield
    finally:
        star_registry[:] = original_registry


def make_context() -> Context:
    context = Context.__new__(Context)
    context.provider_manager = SimpleNamespace(llm_tools=FunctionToolManager())
    return context


def make_tool(name: str, module_path: str) -> FunctionTool:
    tool = FunctionTool(
        name=name,
        description="test tool",
        parameters={"type": "object", "properties": {}},
    )
    tool.__module__ = module_path
    return tool


def test_add_llm_tools_resolves_subdirectory_plugin_without_name_prefix():
    star_registry.append(
        StarMetadata(
            name="Custom Plugin",
            root_dir_name="custom_plugin",
            module_path="data.plugins.custom_plugin.main",
        )
    )
    context = make_context()
    tool = make_tool("search", "custom_plugin.tools.search")

    context.add_llm_tools(tool)

    assert tool.handler_module_path == "data.plugins.custom_plugin.main"


def test_add_llm_tools_uses_registered_non_main_plugin_entrypoint():
    star_registry.append(
        StarMetadata(
            name="Custom Plugin",
            module_path="data.plugins.custom_plugin.custom_plugin",
        )
    )
    context = make_context()
    tool = make_tool("search", "custom_plugin.tools.search")

    context.add_llm_tools(tool)

    assert tool.handler_module_path == "data.plugins.custom_plugin.custom_plugin"


def test_add_llm_tools_resolves_prefixed_subdirectory_tool_from_registry():
    star_registry.append(
        StarMetadata(
            name="Custom Plugin",
            root_dir_name="custom_plugin",
            module_path="data.plugins.custom_plugin.custom_plugin",
        )
    )
    context = make_context()
    tool = make_tool("search", "data.plugins.custom_plugin.tools.search")

    context.add_llm_tools(tool)

    assert tool.handler_module_path == "data.plugins.custom_plugin.custom_plugin"


def test_add_llm_tools_does_not_treat_unknown_module_as_plugin():
    star_registry.append(
        StarMetadata(
            name="Custom Plugin",
            root_dir_name="custom_plugin",
            module_path="data.plugins.custom_plugin.main",
        )
    )
    context = make_context()
    tool = make_tool("search", "external_package.tools.search")

    context.add_llm_tools(tool)

    assert tool.handler_module_path == "external_package.tools.search"


def test_add_llm_tools_handles_empty_tool_module_path():
    context = make_context()
    tool = make_tool("search", "")

    context.add_llm_tools(tool)

    assert tool.handler_module_path == ""
