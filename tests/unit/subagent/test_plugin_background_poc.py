"""Integration coverage for the plugin-facing native background task API."""

import asyncio
from unittest.mock import AsyncMock

import pytest

from astrbot.api.star import Star
from astrbot.core.agent.runtime import AgentPermissions
from astrbot.core.astr_agent_runtime.subagents.store import DeliveryStage
from astrbot.core.platform.astr_message_event import AstrMessageEvent, event_context
from astrbot.core.provider.entities import LLMResponse


class ExampleTaskPlugin(Star):
    async def submit(self, text):
        return await self.context.agent.spawn_subagent(text=text)

    async def tasks(self):
        return await self.context.agent.list_subagents()

    async def cancel(self, agent_id):
        return await self.context.agent.cancel_subagent(agent_id)


def message(env):
    return AstrMessageEvent(
        "poc", env.event.message_obj, env.event.platform_meta, env.event.session_id
    )


@pytest.mark.asyncio
async def test_plugin_controls_two_native_workers_without_main_model(
    environment, monkeypatch
):
    env = environment
    ev = message(env)
    ev.role = "admin"
    ev.set_extra("_api_key_allow_admin_role", False)
    env.config["max_concurrent_agents"] = 2
    plugin = ExampleTaskPlugin(env.context)
    main = AsyncMock(side_effect=AssertionError("No main model turn"))
    monkeypatch.setattr(env.context.agent, "run_turn", main)
    releases = asyncio.Event()
    started = asyncio.Queue()

    async def respond(**kwargs):
        await started.put(kwargs)
        await releases.wait()
        return LLMResponse(role="assistant", completion_text="worker output")

    env.provider.text_chat.side_effect = respond
    owner = env.service._callers[env.scope]
    with event_context(ev):
        first = await plugin.submit("First independent task")
        second = await plugin.submit("Second independent task")
        third = await plugin.submit("Wait for one free worker slot")
        calls = [await asyncio.wait_for(started.get(), 3) for _ in range(2)]
        for request in calls:
            assert request.get("func_tool") is None or not request["func_tool"].tools
        states = {x["agent_id"]: x["state"] for x in await plugin.tasks()}
        assert states == {
            first["agent_id"]: "running",
            second["agent_id"]: "running",
            third["agent_id"]: "pending",
        }
        assert await plugin.cancel(third["agent_id"])
        assert await plugin.cancel(first["agent_id"])
        assert AgentPermissions.from_event(ev).role.value == "member"
        record = env.store.get(second["agent_id"], env.scope)
        assert record.turns[0].permissions.role.value == "member"
        assert not record.turns[0].send_to_user
        releases.set()

        async def completed():
            while True:
                state = await env.context.agent.get_subagent_result(second["agent_id"])
                if state["state"] == "completed":
                    return
                await asyncio.sleep(0.01)

        await asyncio.wait_for(completed(), 3)
        result = await env.context.agent.get_subagent_result(second["agent_id"])
        assert result["state"] == "completed"
        assert result["result"] == "worker output"
        cancelled = await env.context.agent.get_subagent_result(first["agent_id"])
        assert cancelled["state"] == "cancelled"
    main.assert_not_awaited()
    assert env.provider.text_chat.await_count == 2
    assert env.service._callers[env.scope] is owner
    assert env.context.get_event_queue().empty()
    assert not env.service.delivery._notifications
    assert record.turns[0].delivery == DeliveryStage.PENDING

    # Another incoming event in the same conversation can fetch the same result.
    with event_context(message(env)):
        again = await env.context.agent.get_subagent_result(second["agent_id"])
        assert again["result"] == "worker output"

    with pytest.raises(ValueError, match="live incoming"):
        await plugin.tasks()


@pytest.mark.asyncio
async def test_requires_live_caller_enabled_native_profile_and_same_conversation(
    environment,
):
    env = environment
    plugin = ExampleTaskPlugin(env.context)
    with pytest.raises(ValueError, match="live incoming"):
        await plugin.submit("Not from a current event")
    with event_context(message(env)):
        env.config["enabled"] = False
        with pytest.raises(ValueError, match="disabled"):
            await plugin.submit("Subagents switched off")
        env.config["enabled"] = True
        agent_id = (await plugin.submit("Only in original conversation"))["agent_id"]
        env.context.conversation_manager.get_curr_conversation_id.return_value = "other"
        from copy import copy

        other = copy(env.conversation)
        other.cid = "other"
        mgr = env.context.conversation_manager
        mgr.get_conversation.side_effect = lambda umo, cid: {
            "other": other,
            "original": env.conversation,
        }.get(cid)
        assert await plugin.tasks() == []
        with pytest.raises(ValueError):
            await plugin.cancel(agent_id)
        with pytest.raises(ValueError):
            await env.context.agent.get_subagent_result(agent_id)
        assert len(env.store.agents) == 1


@pytest.mark.asyncio
async def test_rejects_a_conversation_switch_during_admission(environment):
    env = environment
    env.context.conversation_manager.get_curr_conversation_id.side_effect = [
        "original",
        "different",
    ]
    with event_context(message(env)):
        with pytest.raises(ValueError, match="active main conversation changed"):
            await env.context.agent.spawn_subagent(text="Do not start this task")
    assert not env.store.agents
    env.provider.text_chat.assert_not_awaited()
