from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from astrbot_plugin.agents import PlainInput
from astrbot_plugin.errors import InvalidRequest, NotFound, RateLimited

from astrbot.core.agent.runtime import Principal, PrincipalType
from astrbot.core.provider.entities import LLMResponse, ProviderMeta, ProviderType
from astrbot.core.provider.provider import Provider
from astrbot.core.star.sdk_bridge.services import agent_session
from tests.unit.sdk_runtime import SDKTestPlugin, core_event, write_sdk_plugin


@pytest.mark.asyncio
async def test_follow_up_can_replace_its_completed_parent_at_capacity(monkeypatch):
    monkeypatch.setattr(agent_session, "_MAX_RUNS", 1)
    child = SimpleNamespace(id="child", done=False)
    parent = SimpleNamespace(
        id="parent", done=True, follow_up=AsyncMock(return_value=child)
    )
    agent = SimpleNamespace(_run_turn=AsyncMock(return_value=parent))
    service = agent_session.AgentSessionService(
        SimpleNamespace(agent=agent),
        None,
        {},
        Principal(PrincipalType.PLUGIN, "test/agent"),
    )
    payload = {"input_message": [PlainInput("hello")]}
    payload["run_id"] = await service.handle("run_turn", payload)
    with pytest.raises(InvalidRequest):
        await service.handle("follow_up", {**payload, "send_to_user": "invalid"})
    assert await service.handle("follow_up", payload) == child.id
    with pytest.raises(NotFound):
        await service.handle("result", payload)
    with pytest.raises(RateLimited):
        await service.handle("run_turn", payload)


@pytest.mark.asyncio
async def test_bridge_agent_end_to_end(tmp_path, mock_context, mock_provider):
    mock_provider.mock_add_spec(Provider)
    mock_context.provider_manager.get_provider_by_id = AsyncMock(
        return_value=mock_provider
    )
    mock_provider.meta.return_value = ProviderMeta(
        id="test-provider",
        model="fake",
        type="fake",
        provider_type=ProviderType.CHAT_COMPLETION,
    )
    mock_provider.text_chat.side_effect = [
        LLMResponse(
            role="assistant",
            completion_text="",
            tools_call_name=["get_weather"],
            tools_call_args=[{"city": "sh"}],
            tools_call_ids=["call-1"],
        ),
        LLMResponse(role="assistant", completion_text="final answer"),
    ]
    root = tmp_path / "agent_bridge_e2e"
    write_sdk_plugin(
        root,
        """
from astrbot_plugin import MessageEvent, Star, on
from astrbot_plugin.llm import AgentRequest

class TestPlugin(Star):
    @on.tool(name="get_weather", description="Get weather for a city")
    async def get_weather(self, city: str) -> str:
        return f"sunny in {city}"

    @on.command("research")
    async def research(self, event: MessageEvent):
        response = await self.context.llm.run_agent(
            AgentRequest(input="weather?", tools=("get_weather",)),
        )
        yield event.plain_result(response.text)
""",
        capabilities=[
            {"id": "llm.generate"},
            {"id": "llm.agent"},
            {"id": "llm.tool.register"},
        ],
    )
    bridge = SDKTestPlugin(root, mock_context)
    try:
        await bridge.start()
        event = core_event("research")
        await bridge.invoke("research", event)
        assert event.get_result().chain[0].text == "final answer"
        first, second = mock_provider.text_chat.await_args_list
        assert first.kwargs["func_tool"].names() == ["get_weather"]
        assert "sunny in sh" in str(second.kwargs["contexts"])
    finally:
        await bridge.stop()
