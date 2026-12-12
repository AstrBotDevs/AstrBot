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
from astrbot.core.provider.entities import LLMResponse
from astrbot.core.provider.func_tool_manager import FunctionToolManager
from astrbot.core.provider.provider import Provider
from astrbot.core.star.context import Context
from astrbot.core.star.star import StarMetadata, star_registry


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "tool_class", [LocalExecuteShellTool, LocalPythonTool, ShellSessionTool]
)
@pytest.mark.parametrize("isolation_status", ["detected", "unavailable"])
@pytest.mark.parametrize(
    ("runtime", "allow_network", "tool_state", "existing_notice", "expected_count"),
    [
        ("local", False, "active", False, 1),
        ("local", False, "active", True, 1),
        ("local", True, "active", False, 0),
        ("local", False, "missing", False, 0),
        ("local", False, "inactive", False, 0),
        ("sandbox", False, "active", False, 0),
        ("none", False, "active", False, 0),
    ],
)
async def test_tool_loop_agent_adds_network_policy_to_system_prompt(
    monkeypatch,
    runtime,
    allow_network,
    tool_state,
    existing_notice,
    expected_count,
    tool_class,
    isolation_status,
):
    monkeypatch.setattr(
        "astrbot.core.astr_agent_runtime.tools.computer_tools.util.get_process_sandbox_status",
        lambda: {"status": isolation_status},
    )

    async def finished_steps(_max_steps):
        for response in ():
            yield response

    runner = MagicMock()
    runner.reset = AsyncMock()
    runner.step_until_done = finished_steps
    monkeypatch.setattr("astrbot.core.star.context.ToolLoopAgentRunner", lambda: runner)
    context = SimpleNamespace(
        provider_manager=SimpleNamespace(
            get_provider_by_id=AsyncMock(return_value=MagicMock(spec=Provider))
        ),
        get_config=MagicMock(
            side_effect=AssertionError("Caller policy must not be used")
        ),
    )
    agent_config = SimpleNamespace(
        get_config=MagicMock(
            return_value={
                "provider_settings": {
                    "computer_use_runtime": runtime,
                    "computer_use_local_permissions": {
                        "member": {
                            "allow_execution": True,
                            "allow_network": allow_network,
                            "filesystem_scope": "workspace",
                        }
                    },
                }
            }
        ),
    )
    event = SimpleNamespace(role="admin", unified_msg_origin="caller-test")
    agent_event = SimpleNamespace(role="member", unified_msg_origin="agent-test")
    tools = ToolSet()
    if tool_state != "missing":
        tools.add_tool(tool_class(active=tool_state == "active"))
    system_prompt = "Agent instructions."
    if existing_notice:
        system_prompt += f"\n{LOCAL_NETWORK_POLICY_NOTICE}"

    await Context.tool_loop_agent(
        context,
        event=event,
        chat_provider_id="test",
        tools=tools,
        system_prompt=system_prompt,
        agent_context=SimpleNamespace(context=agent_config, event=agent_event),
    )

    request = runner.reset.await_args.kwargs["request"]
    assert request.system_prompt.startswith("Agent instructions.")
    if isolation_status != "detected" and not existing_notice:
        expected_count = 0
    assert request.system_prompt.count(LOCAL_NETWORK_POLICY_NOTICE) == expected_count
    assert (
        "The Agent Computer Use runtime is the local environment"
        not in request.system_prompt
    )
    assert (
        "These restrictions require Local process isolation"
        not in request.system_prompt
    )
    context.get_config.assert_not_called()
    if tool_state == "active":
        agent_config.get_config.assert_called_with(umo="agent-test")
    else:
        agent_config.get_config.assert_not_called()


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


class StubProvider(Provider):
    def get_current_key(self) -> str:
        return ""

    def set_key(self, key: str) -> None:
        return None

    async def get_models(self) -> list[str]:
        return []

    async def text_chat(self, **kwargs):
        return LLMResponse(role="assistant", completion_text="done")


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


@pytest.mark.asyncio
async def test_llm_generate_applies_request_policy_scope():
    captured = []

    class PolicyProvider(StubProvider):
        async def text_chat(self, **kwargs):
            from astrbot.core.provider.sources.request_retry import (
                provider_oauth_web_search,
                provider_retry_rate_limits,
            )

            captured.append(
                (
                    provider_oauth_web_search.get(),
                    provider_retry_rate_limits.get(),
                    kwargs["oauth_web_search"],
                    kwargs["retry_rate_limits"],
                )
            )
            return LLMResponse(role="assistant", completion_text="done")

    context = Context.__new__(Context)
    context.provider_manager = SimpleNamespace(
        get_provider_by_id=AsyncMock(return_value=PolicyProvider({}, {})),
    )

    response = await context.llm_generate(
        chat_provider_id="provider-1",
        prompt="test",
        oauth_web_search="disabled",
        retry_rate_limits=False,
    )

    assert response.completion_text == "done"
    assert captured == [("disabled", False, "disabled", False)]


@pytest.mark.asyncio
async def test_tool_loop_agent_places_request_policies_on_provider_request(
    monkeypatch: pytest.MonkeyPatch,
):
    provider = StubProvider({}, {})
    reset_calls = []

    class FakeRunner:
        async def reset(self, **kwargs) -> None:
            reset_calls.append(kwargs)

        async def step_until_done(self, max_steps):
            if False:
                yield None

        def get_final_llm_resp(self) -> LLMResponse:
            return LLMResponse(role="assistant", completion_text="done")

    monkeypatch.setattr("astrbot.core.star.context.ToolLoopAgentRunner", FakeRunner)
    context = Context.__new__(Context)
    context.provider_manager = SimpleNamespace(
        get_provider_by_id=AsyncMock(return_value=provider),
    )

    await context.tool_loop_agent(
        event=SimpleNamespace(unified_msg_origin="test:policy"),
        chat_provider_id="provider-1",
        prompt="test",
        agent_context=SimpleNamespace(),
        oauth_web_search="disabled",
        retry_rate_limits=False,
        fallback_on_rate_limit=False,
    )

    request = reset_calls[0]["request"]
    assert request.oauth_web_search == "disabled"
    assert request.retry_rate_limits is False
    assert request.fallback_on_rate_limit is False
    assert "oauth_web_search" not in reset_calls[0]
    assert "retry_rate_limits" not in reset_calls[0]
    assert "fallback_on_rate_limit" not in reset_calls[0]
