import pytest

from astrbot.core.provider.entities import LLMResponse, ProviderMeta, ProviderType
from tests.unit.sdk_runtime import SDKTestPlugin, core_event, write_sdk_plugin


@pytest.mark.asyncio
async def test_bridge_agent_end_to_end(tmp_path, mock_context, mock_provider):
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
from astrbot_sdk import MessageEvent, Star, on
from astrbot_sdk.llm import AgentRequest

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
