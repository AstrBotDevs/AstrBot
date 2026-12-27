import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from astrbot_plugin.agents import FileInput, ImageInput, PlainInput
from astrbot_plugin.errors import InvalidRequest, NotFound, RateLimited

from astrbot.core.agent.runtime import Principal, PrincipalType
from astrbot.core.astr_agent_runtime.runtime import AstrAgentRuntime
from astrbot.core.conversation_mgr import ConversationManager
from astrbot.core.platform.astr_message_event import current_message_event
from astrbot.core.provider.entities import LLMResponse, ProviderMeta, ProviderType
from astrbot.core.provider.provider import Provider
from astrbot.core.provider.register import llm_tools
from astrbot.core.star.sdk_bridge.services import agent_session
from astrbot.core.star.sdk_bridge.services.assets import AssetStore
from astrbot.core.star.sdk_bridge.services.tools import ToolRegisterService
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
        tools=None,
    )
    payload = {"input_message": [PlainInput("hello")]}
    payload["run_id"] = await service.handle("run_turn", payload)
    assert agent._run_turn.await_args.kwargs["send_to_user"] is False
    with pytest.raises(InvalidRequest):
        await service.handle("follow_up", {**payload, "send_to_user": "invalid"})
    assert await service.handle("follow_up", payload) == child.id
    assert parent.follow_up.await_args.kwargs["send_to_user"] is None
    with pytest.raises(NotFound):
        await service.handle("result", payload)
    with pytest.raises(RateLimited):
        await service.handle("run_turn", payload)


@pytest.fixture
def native_runtime(mock_context, mock_provider, temp_db):
    """Exercise the real Core session and journal with an offline chat provider."""
    mock_context.get_config()["provider_settings"]["streaming_response"] = False
    mock_context.conversation_manager = ConversationManager(temp_db)
    runtime = AstrAgentRuntime(mock_context)
    mock_context.agent.register_runtime("astrbot", runtime)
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
    return runtime


@pytest.mark.asyncio
@pytest.mark.parametrize("persistent", [False, True])
async def test_bridge_agent_end_to_end(
    tmp_path, mock_context, mock_provider, temp_db, persistent, native_runtime
):
    mock_provider.text_chat.side_effect = [
        LLMResponse(
            role="assistant",
            completion_text="",
            tools_call_name=["get_weather"],
            tools_call_args=[{"event": "outdoor"}],
            tools_call_ids=["call-1"],
        ),
        LLMResponse(role="assistant", completion_text="final answer"),
        LLMResponse(role="assistant", completion_text="second answer"),
    ]
    root = tmp_path / "agent_bridge_e2e"
    write_sdk_plugin(
        root,
        f"PERSISTENT = {persistent!r}\n"
        + """
from astrbot_plugin import MessageEvent, Star, on
from astrbot_plugin.agents import PlainInput
from astrbot_plugin.tools import ToolCallContext

class TestPlugin(Star):
    @on.command("research")
    async def research(self, event: MessageEvent):
        async def get_weather(call: ToolCallContext, event: str) -> str:
            assert call.umo is None and call.event is None
            return f"sunny for {event}"

        agent = await self.context.agent.create(
            provider_id="test-provider" if PERSISTENT else None, system_prompt="Weather only",
            tools=[get_weather], persistent=PERSISTENT,
        )
        async with agent:
            run = await agent.run_turn(input_message=[PlainInput("weather?")])
            result = await run.result()
            assert result.text == "final answer", result.error
            session = await run.get_session()
            assert agent.conversation_id == (session.id if PERSISTENT else None)
            following = await run.follow_up(input_message=[PlainInput("and tomorrow?")])
            assert (await following.result()).text == "second answer"
            assert (await following.get_session()).id == session.id
            events = [event.type async for event in run.events()]
            assert events[-1] == "turn.finished" and "output.ready" not in events
        yield event.plain_result(session.id)
""",
        capabilities=[{"id": "agent.run"}],
    )
    bridge = SDKTestPlugin(root, mock_context)
    try:
        await bridge.start()
        event = core_event("research")
        event.role = "admin"
        await bridge.invoke("research", event)
        cid = event.get_result().chain[0].text
        first, second, third = mock_provider.text_chat.await_args_list
        assert first.kwargs["func_tool"].names() == ["get_weather"]
        if persistent:
            mock_context.provider_manager.get_using_provider_async.assert_not_awaited()
        else:
            mock_context.provider_manager.get_using_provider_async.assert_awaited_once_with(
                provider_type=ProviderType.CHAT_COMPLETION, umo=event.unified_msg_origin
            )
        assert "Weather only" in str(first.kwargs)
        assert "sunny for outdoor" in str(second.kwargs["contexts"])
        assert "final answer" in str(third.kwargs["contexts"])
        assert llm_tools.get_func("get_weather") is None
        assert await temp_db.get_main_conversation_owner(cid) is None
        assert not mock_context.conversation_manager.session_conversations
        store = temp_db.conversation_store
        assert await store.read(cid) is None
        snapshot = await store.read(cid, plugin_id=bridge.plugin_id)
        if not persistent:
            assert snapshot is None
            assert await store.get_metadata(cid, plugin_id=bridge.plugin_id) is None
            return
        assert snapshot.prompt.head == "Weather only"
        assert snapshot.conversation.plugin_id == bridge.plugin_id
        assert snapshot.conversation.umo is snapshot.conversation.platform_id is None
        assert "second answer" in str(snapshot.entries)
        assert [item["message"]["role"] for item in snapshot.entries] == [
            "user",
            "assistant",
            "tool",
            "assistant",
            "user",
            "assistant",
        ]
        journal = await store.events(cid, plugin_id=bridge.plugin_id)
        assert journal[0].payload == {"plugin_id": bridge.plugin_id}
        triggers = [e.payload["trigger"] for e in journal if e.type == "turn.started"]
        assert triggers == [{"kind": "plugin", "source_id": bridge.plugin_id}] * 2
        with pytest.raises(ValueError, match="Agent conversation"):
            await native_runtime.open_session(session_id=cid)
        assert await store.read(cid, plugin_id="other/plugin") is None
        assert not await store.events(cid, plugin_id="other/plugin")
        with pytest.raises(ValueError, match="not accessible"):
            await mock_context.conversation_manager.create_event_writer(
                cid, plugin_id="other/plugin", snapshot=snapshot
            )
        with pytest.raises(ValueError, match="not found"):
            await store.append(cid, [], plugin_id="other/plugin")
        with pytest.raises(ValueError):
            await store.delete(umo=None)
        assert await store.get_metadata(cid, plugin_id=bridge.plugin_id) is not None
    finally:
        await bridge.stop()


@pytest.mark.asyncio
async def test_independent_turn_streaming_follows_parent(
    tmp_path, mock_context, mock_provider, native_runtime
):
    """Follow-ups use their parent's mode even after another turn changes it."""

    async def stream(**kwargs):
        yield LLMResponse(role="assistant", reasoning_content="why", is_chunk=True)
        for text in ("hel", "lo"):
            yield LLMResponse(role="assistant", completion_text=text, is_chunk=True)
        yield LLMResponse(
            role="assistant", completion_text="hello", reasoning_content="why"
        )

    mock_provider.supports_streaming_request.return_value = True
    mock_provider.text_chat_stream = stream
    root = tmp_path / "agent_stream"
    write_sdk_plugin(
        root,
        """
from astrbot_plugin import Star, on
from astrbot_plugin.agents import PlainInput

class TestPlugin(Star):
    @on.command("ask")
    async def ask(self, event):
        prompt = [PlainInput("hi")]
        async with await self.context.agent.create() as agent:
            live = await agent.run_turn(input_message=prompt)
            quiet = await agent.run_turn(input_message=prompt, streaming=False)
            for parent, streaming in ((live, True), (quiet, False)):
                child = await parent.follow_up(input_message=prompt)
                for run in (parent, child):
                    events = [e async for e in run.events()]
                    text = "".join(e.payload.text for e in events if e.type == "text.delta")
                    reasoning = "".join(e.payload.text for e in events if e.type == "reasoning.delta")
                    assert (text, reasoning) == (("hello", "why") if streaming else ("", ""))
                    assert events[-1].type == "turn.finished"
                    assert (await run.result()).text == "hello"
        yield event.plain_result("ok")
""",
        capabilities=[{"id": "agent.run"}],
    )
    bridge = SDKTestPlugin(root, mock_context)
    try:
        await bridge.start()
        event = core_event("ask")
        await bridge.invoke("ask", event)
        assert event.get_result().chain[0].text == "ok"
    finally:
        await bridge.stop()


@pytest.mark.asyncio
async def test_failed_journal_blocks_queued_turn(
    mock_context, mock_provider, native_runtime, monkeypatch
):
    """A queued turn must not inherit state lost in a failed commit."""
    service = agent_session.AgentSessionService(
        mock_context,
        None,
        {},
        Principal(PrincipalType.PLUGIN, "owner/plugin"),
        ToolRegisterService("owner.plugin", lambda _: None),
    )
    mock_provider.text_chat.return_value = LLMResponse(
        role="assistant", completion_text="unsaved"
    )
    monkeypatch.setattr(
        "astrbot.core.agent.conversation_events.ConversationEventWriter.finish_turn",
        AsyncMock(side_effect=OSError("journal unavailable")),
    )
    try:
        created = await service.handle("create", {"persistent": True})
        payload = {"agent_id": created["agent_id"], "input_message": [PlainInput("hi")]}
        first = await service.handle("run_created_turn", payload)
        second = await service.handle("run_created_turn", payload)
        assert (await service.handle("result", {"run_id": first})).status == "failed"
        queued = await service.handle("result", {"run_id": second})
        assert queued.status == "failed" and "history" in str(queued.error)
        mock_provider.text_chat.assert_awaited_once()
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_disconnecting_releases_independent_turn_and_borrowed_file(
    tmp_path, mock_context, mock_provider, native_runtime
):
    """A queued input must survive RPC exit, but not outlive its connection."""
    principal = Principal(PrincipalType.PLUGIN, "owner/plugin")
    store = AssetStore(tmp_path, principal.id)
    tool_service = ToolRegisterService("owner.plugin", lambda _: None)
    service = agent_session.AgentSessionService(
        mock_context, store, {}, principal, tool_service
    )
    asset = store.put(b"report", filename="report.txt", media_type="text/plain")
    pending = asyncio.get_running_loop().create_future()

    async def respond(**kwargs):
        pending.set_result((current_message_event.get(), kwargs))
        await asyncio.Event().wait()

    mock_provider.text_chat.side_effect = respond
    async with asyncio.timeout(10):
        created = await service.handle("create", {})
        with store.call_scope():
            run_id = await service.handle(
                "run_created_turn",
                {
                    "agent_id": created["agent_id"],
                    "input_message": [
                        FileInput(asset, "report.txt"),
                        ImageInput(asset),
                    ],
                },
            )
        store.release(asset.id)
        try:
            event, request = await pending
            assert event is None
            assert "[file] report.txt" in str(request["contexts"])
            session = service._runs[run_id].run.session
            assert session.active_turn.input.permissions.principal == principal
            assert not session.active_turn.input.permissions.is_admin
            borrowed = Path(session.active_turn.input.content[-1].path)
            assert borrowed.read_bytes() == b"report"
            # The asset is already released. Rejected steering must not resolve it.
            assert (
                await service.handle(
                    "steer", {"run_id": run_id, "input_message": [ImageInput(asset)]}
                )
                is None
            )
            with pytest.raises(InvalidRequest):
                await service.handle(
                    "follow_up",
                    {
                        "run_id": run_id,
                        "send_to_user": True,
                        "input_message": [PlainInput("more")],
                    },
                )
        finally:
            await service.close()
        assert not borrowed.exists() and session.closed
        with pytest.raises(NotFound):
            await service.handle("result", {"run_id": run_id})
