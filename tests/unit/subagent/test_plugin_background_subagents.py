"""Integration coverage for the plugin-facing native background task API."""

import asyncio
import json
from contextvars import ContextVar
from copy import copy
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from astrbot.api.star import Star
from astrbot.core.agent.runtime import AgentPermissions
from astrbot.core.agent.tool import FunctionTool, ToolSet
from astrbot.core.astr_agent_runtime import hooks
from astrbot.core.astr_agent_runtime.main_agent import persona as persona_build
from astrbot.core.astr_agent_runtime.subagents import service as subagent_service
from astrbot.core.astr_agent_runtime.subagents.context import in_subagent_execution
from astrbot.core.astr_agent_runtime.subagents.store import DeliveryStage
from astrbot.core.message.message_event_result import MessageChain
from astrbot.core.platform.astr_message_event import (
    AstrMessageEvent,
    current_message_event,
    event_context,
)
from astrbot.core.provider.entities import LLMResponse
from astrbot.core.skills.skill_manager import SkillInfo
from astrbot.core.star.star_handler import EventType
from astrbot.core.utils.active_event_registry import active_event_registry


class ExampleTaskPlugin(Star):
    async def submit(self, text):
        return await self.context.agent.spawn_subagent(text=text)

    async def tasks(self):
        return await self.context.agent.list_subagents()

    async def cancel(self, agent_id):
        return await self.context.agent.cancel_subagent(agent_id)


def message(env, sender_id="alice"):
    message_obj = copy(env.event.message_obj)
    message_obj.sender = copy(message_obj.sender)
    message_obj.sender.user_id = sender_id
    return AstrMessageEvent(
        "poc", message_obj, env.event.platform_meta, env.event.session_id
    )


@pytest.mark.asyncio
async def test_plugin_submission_requires_non_subagent_execution(environment):
    env = environment
    with event_context(message(env)):
        token = in_subagent_execution.set(True)
        try:
            with pytest.raises(PermissionError, match="cannot create background"):
                await env.context.agent.spawn_subagent(text="A background task")
            assert not env.store.agents
            env.provider.text_chat.assert_not_awaited()
        finally:
            in_subagent_execution.reset(token)

        task = await env.context.agent.spawn_subagent(text="A background task")
        assert env.store.get(task["agent_id"], env.scope)
        assert not in_subagent_execution.get()


@pytest.mark.asyncio
async def test_native_worker_marks_its_execution_without_changing_parent(environment):
    env = environment
    trace = ContextVar("test_trace", default=None)
    seen = []

    async def respond(**_):
        seen.append((in_subagent_execution.get(), trace.get()))
        return LLMResponse(role="assistant", completion_text="Done")

    env.provider.text_chat.side_effect = respond
    selected = await env.save_agent("worker")
    token = trace.set("main trace")
    try:
        task = await env.service.spawn(
            env.root,
            [{"type": "plain", "text": "Initial"}],
            config_id=selected.config_id,
        )
        result = await env.service.wait(env.root, [task["agent_id"]], 2000, "all")
        assert result["agents"][0]["state"] == "completed"
        assert seen == [(True, "main trace")]
        assert not in_subagent_execution.get()
        assert trace.get() == "main trace"
    finally:
        trace.reset(token)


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
        for _ in range(2):
            await asyncio.wait_for(started.get(), 3)
        listed = await plugin.tasks()
        assert isinstance(listed, list)
        states = {x["agent_id"]: x["state"] for x in listed}
        assert states == {
            first["agent_id"]: "running",
            second["agent_id"]: "running",
            third["agent_id"]: "pending",
        }
        records = [
            env.store.get(task["agent_id"], env.scope)
            for task in (first, second, third)
        ]
        keys = [("subagent", item.conversation_id) for item in records]
        handles = [env.native._sessions[key] for key in keys]
        second_worker = env.service._workers[second["agent_id"]]
        cancelled_pending = await plugin.cancel(third["agent_id"])
        cancelled_running = await plugin.cancel(first["agent_id"])
        assert keys[0] not in env.native._sessions
        assert keys[2] not in env.native._sessions
        assert handles[0].closed and handles[2].closed
        assert cancelled_pending["cancel_requested"] is True
        assert cancelled_running["cancel_requested"] is True
        assert not ev.is_stopped()
        assert ev.get_extra("agent_stop_requested") is None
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
        await asyncio.wait_for(second_worker, 3)
        assert keys[1] not in env.native._sessions
        assert handles[1].closed
        await env.native.release_delegated_session(
            env.scope.umo, record.conversation_id
        )
        result = await env.context.agent.get_subagent_result(second["agent_id"])
        assert any(
            item["agent_id"] == second["agent_id"] for item in await plugin.tasks()
        )
        persisted = await env.db.get_preference(
            "subagent_session", env.scope.umo, second["agent_id"]
        )
        assert persisted.value["turns"][0]["result"] == "worker output"
        assert result["state"] == "completed"
        assert result["result"] == "worker output"
        cancelled = await env.context.agent.get_subagent_result(first["agent_id"])
        assert cancelled["state"] == "cancelled"
    public_fields = {
        "agent_id",
        "name",
        "runtime",
        "sender",
        "turn_id",
        "state",
        "task",
        "created_at",
        "started_at",
        "finished_at",
        "completed_steps",
        "updated_at",
    }
    assert set(first) == public_fields
    assert all(set(item) == public_fields for item in listed)
    assert set(result) == public_fields | {"result", "error"}
    assert set(cancelled_pending) == public_fields | {
        "result",
        "error",
        "cancel_requested",
    }
    internal_fields = {"conversation_id", "owner_conversation_id", "session", "receipt"}
    for snapshot in (first, *listed, result, cancelled_pending, cancelled_running):
        assert internal_fields.isdisjoint(snapshot)
    for payload in (first, listed, result, cancelled_pending, cancelled_running):
        assert "[subagent-result:" not in json.dumps(payload)
    assert record.describe(result=True)["receipt"].startswith("[subagent-result:")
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
@pytest.mark.parametrize(
    "environment", ["test:FriendMessage:alice", "test:GroupMessage:room"], indirect=True
)
@pytest.mark.parametrize("stop_before_submit", [False, True])
async def test_plugin_worker_isolates_inbound_event_and_delivery(
    environment, monkeypatch, stop_before_submit
):
    env = environment
    inbound = message(env)
    inbound.message_obj.group_id = "room" if not inbound.is_private_chat() else ""
    inbound.message_obj.sender.nickname = "Alice"
    inbound.role = "admin"
    inbound.plugins_name = ["fixture"]
    inbound.set_extra("_trace_persona_id", "fixture-persona")
    inbound.set_extra("foreground_only", object())
    env.context.persona_manager.get_persona_v3_by_id.return_value = {
        "prompt": "Inherited persona instructions",
        "tools": [],
        "skills": [],
    }
    env.provider.text_chat.return_value = LLMResponse(
        role="assistant", completion_text="worker result", reasoning_content="reasoning"
    )
    send = AsyncMock(return_value=True)
    monkeypatch.setattr(env.context, "send_message", send)
    observed = []
    stream_consumed = False

    async def stream():
        nonlocal stream_consumed
        stream_consumed = True
        yield MessageChain().message("Unexpected stream delivery")

    async def observe(event, hook_type, *_args, **_kwargs):
        if hook_type == EventType.OnLLMResponseEvent:
            observed.append((event, current_message_event.get()))
            await event.send(MessageChain().message("Unexpected direct delivery"))
            await event.send_streaming(stream(), use_fallback=True)

    monkeypatch.setattr(hooks, "call_event_hook", observe)

    with event_context(inbound):
        if stop_before_submit:
            inbound.stop_event()
        task = await ExampleTaskPlugin(env.context).submit("Independent worker")
        if not stop_before_submit:
            inbound.stop_event()
        result = await env.service.wait(env.root, [task["agent_id"]], 2000, "all")
        assert result["agents"][0]["state"] == "completed"
        assert result["agents"][0]["result"] == "worker result"
        assert current_message_event.get() is inbound

    [(background, current)] = observed
    assert background is not inbound
    assert current is None
    assert background.unified_msg_origin == inbound.unified_msg_origin
    assert background.session_id == inbound.session_id
    assert background.platform_meta == inbound.platform_meta
    assert background.get_sender_id() == "alice"
    assert background.get_sender_name() == "Alice"
    assert background.get_group_id() == inbound.get_group_id()
    assert background.is_admin()
    assert background.plugins_name == ["fixture"]
    assert background.get_extra("foreground_only") is None
    assert background.get_extra("_llm_reasoning_content") == "reasoning"
    assert inbound.get_extra("_llm_reasoning_content") is None
    assert "Inherited persona instructions" in str(
        env.provider.text_chat.call_args.kwargs["contexts"]
    )
    assert not stream_consumed
    send.assert_not_awaited()
    assert env.context.get_event_queue().empty()


@pytest.mark.asyncio
async def test_service_close_interrupts_plugin_worker_without_stopping_inbound(
    environment,
):
    env = environment
    inbound = message(env)
    started = asyncio.Event()
    stopped = asyncio.Event()

    async def respond(**_):
        started.set()
        try:
            await asyncio.Future()
        finally:
            stopped.set()

    env.provider.text_chat.side_effect = respond
    with event_context(inbound):
        task = await ExampleTaskPlugin(env.context).submit("Interrupt on shutdown")
        await asyncio.wait_for(started.wait(), 3)
        running = env.store.get(task["agent_id"], env.scope)
        key = ("subagent", running.conversation_id)
        handle = env.native._sessions[key]
        await asyncio.wait_for(env.service.close(), 3)
        assert key not in env.native._sessions
        assert handle.closed
        await env.native.release_delegated_session(
            env.scope.umo, running.conversation_id
        )
        assert stopped.is_set()
        assert not inbound.is_stopped()
        assert inbound.get_extra("agent_stop_requested") is None
    record = env.store.get(task["agent_id"], env.scope)
    assert record.turns[0].state.value == "interrupted"


@pytest.mark.asyncio
async def test_plugin_cancel_before_driver_entry_releases_session(environment):
    env = environment
    inbound = message(env)
    with event_context(inbound):
        task = await ExampleTaskPlugin(env.context).submit("Cancel before execution")
        agent_id = task["agent_id"]
        record = env.store.get(agent_id, env.scope)
        key = ("subagent", record.conversation_id)
        handle = env.native._sessions[key]

        cancelled = await env.service.cancel(replace(env.root, event=inbound), agent_id)
        assert cancelled["state"] == "cancelled"
        await env.native.release_delegated_session(
            env.scope.umo, record.conversation_id
        )
        assert key not in env.native._sessions
        assert handle.closed
        result = await env.context.agent.get_subagent_result(agent_id)
        assert result["state"] == "cancelled"
    env.provider.text_chat.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["stop", "conversation"])
async def test_plugin_registration_rolls_back_when_admission_changes(
    environment, monkeypatch, change
):
    env = environment
    inbound = message(env)
    conversation_store = env.db.conversation_store
    create = conversation_store.create
    registered = asyncio.Event()
    resume = asyncio.Event()
    child_ids = []

    async def pause_after_create(**kwargs):
        await create(**kwargs)
        child_ids.append(kwargs["cid"])
        registered.set()
        await resume.wait()

    monkeypatch.setattr(conversation_store, "create", pause_after_create)
    with event_context(inbound):
        submission = asyncio.create_task(
            ExampleTaskPlugin(env.context).submit("Stop before scheduling")
        )
        try:
            await asyncio.wait_for(registered.wait(), 3)
            if change == "stop":
                assert active_event_registry.request_agent_stop_all(
                    inbound.unified_msg_origin
                )
                error = "session was stopped"
            else:
                manager = env.context.conversation_manager
                manager.get_curr_conversation_id.return_value = "other"
                error = "active main conversation changed"
        finally:
            resume.set()
        with pytest.raises(ValueError, match=error):
            await asyncio.wait_for(submission, 3)
        assert not inbound.is_stopped()

    [child_id] = child_ids
    assert not env.store.agents
    assert not await env.db.get_preferences(scope="subagent_session")
    assert await conversation_store.get_metadata(child_id) is None
    assert ("subagent", child_id) not in env.native._sessions
    env.provider.text_chat.assert_not_awaited()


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


@pytest.mark.asyncio
async def test_plugin_worker_does_not_inherit_persona_capabilities(
    environment, monkeypatch
):
    env = environment
    tool = FunctionTool(
        name="fixture_tool", description="Test tool", parameters={"type": "object"}
    )
    env.manager.func_list.append(tool)
    env.root.delegable_tools = ToolSet([tool])
    skill = SkillInfo("fixture_skill", "Test skill", "fixture/SKILL.md", True)
    monkeypatch.setattr(
        persona_build,
        "SkillManager",
        lambda: SimpleNamespace(list_skills=lambda **_: [skill]),
    )
    profile = env.context.get_config()
    profile["agent"]["config"]["persona"] = {"persona_id": "fixture"}
    env.context.get_config = lambda **_: profile
    env.context.persona_manager.get_persona_v3_by_id.return_value = {
        "prompt": "Fixture persona instructions",
        "tools": [tool.name],
        "skills": [skill.name],
    }

    native = await env.native.spawn_agent(
        env.root, [{"type": "plain", "text": "Native task"}]
    )
    result = await env.service.wait(env.root, [native["agent_id"]], 2000, "all")
    assert result["agents"][0]["state"] == "completed"
    request = env.provider.text_chat.call_args.kwargs
    assert request["func_tool"].names() == [tool.name]
    assert skill.name in str(request["contexts"])

    plugin = ExampleTaskPlugin(env.context)
    with event_context(message(env)):
        task = await plugin.submit("Plugin task")
    result = await env.service.wait(env.root, [task["agent_id"]], 2000, "all")
    assert result["agents"][0]["state"] == "completed"
    request = env.provider.text_chat.call_args.kwargs
    assert request.get("func_tool") is None or not request["func_tool"].tools
    assert "Fixture persona instructions" in str(request["contexts"])
    assert "<skills_instructions>" not in str(request["contexts"])
    assert skill.name not in str(request["contexts"])


@pytest.mark.asyncio
@pytest.mark.parametrize("environment", ["test:GroupMessage:room"], indirect=True)
async def test_only_plugin_task_initiator_can_cancel_in_shared_conversation(
    environment,
):
    env = environment
    plugin = ExampleTaskPlugin(env.context)
    release = asyncio.Event()

    async def respond(**_):
        await release.wait()

    env.provider.text_chat.side_effect = respond

    with event_context(message(env, sender_id="")):
        with pytest.raises(ValueError, match="sender ID"):
            await plugin.submit("Missing sender")

    with event_context(message(env)):
        task = await plugin.submit("Alice's task")
    agent_id = task["agent_id"]
    bob = message(env, sender_id="bob")
    bob.role = "admin"
    with event_context(bob):
        assert [task["agent_id"] for task in await plugin.tasks()] == [agent_id]
        result = await env.context.agent.get_subagent_result(agent_id)
        assert result["state"] in {"pending", "running"}
        with pytest.raises(PermissionError, match="initiator"):
            await plugin.cancel(agent_id)
    with pytest.raises(PermissionError, match="initiator"):
        await env.service.cancel(replace(env.root, event=bob), agent_id)

    with event_context(message(env)):
        result = await plugin.cancel(agent_id)
        assert result["state"] == "cancelled"


@pytest.mark.asyncio
@pytest.mark.parametrize("environment", ["test:GroupMessage:room"], indirect=True)
async def test_plugin_task_rejects_followup_without_changing_result(environment):
    env = environment
    caller = message(env)
    with event_context(caller):
        task = await env.context.agent.spawn_subagent(text="One-off task")
        agent_id = task["agent_id"]

        async def wait_for_result():
            while True:
                result = await env.context.agent.get_subagent_result(agent_id)
                if result["state"] == "completed":
                    return result
                await asyncio.sleep(0.01)

        original = await asyncio.wait_for(wait_for_result(), 3)
    record = env.store.get(agent_id, env.scope)
    original_turns = len(record.turns)
    original_next_turn = record.next_turn_id
    original_owner = copy(record.owner)
    assert original_turns == 1
    assert original["result"] == "Done"

    other_member = replace(env.root, event=message(env, sender_id="bob"))
    with pytest.raises(ValueError, match="do not accept follow-up input"):
        await env.service.send(
            other_member, agent_id, [{"type": "plain", "text": "Follow up"}]
        )

    assert len(record.turns) == original_turns
    assert record.next_turn_id == original_next_turn
    assert record.owner == original_owner
    with event_context(caller):
        result = await env.context.agent.get_subagent_result(agent_id)
    assert result["result"] == original["result"]
    assert result["state"] == original["state"]
    assert env.provider.text_chat.await_count == 1
    assert env.context.get_event_queue().empty()
    assert not env.service.delivery._notifications


@pytest.mark.asyncio
async def test_plugin_pending_limit_rejects_concurrent_overflow_and_reuses_slots(
    environment, monkeypatch
):
    env = environment
    monkeypatch.setattr(subagent_service, "_MAX_PENDING_PLUGIN_TASKS", 2)
    env.config["max_concurrent_agents"] = 1
    started = asyncio.Event()
    release = asyncio.Event()

    async def respond(**_):
        started.set()
        await release.wait()

    env.provider.text_chat.side_effect = respond
    plugin = ExampleTaskPlugin(env.context)
    with event_context(message(env)):
        running = await plugin.submit("Hold the worker slot")
        await asyncio.wait_for(started.wait(), 3)
        submitted = await asyncio.gather(
            *(plugin.submit(f"Queued task {i}") for i in range(3)),
            return_exceptions=True,
        )
        queued = [task for task in submitted if isinstance(task, dict)]
        rejected = [error for error in submitted if isinstance(error, Exception)]
        assert len(queued) == 2
        assert len(rejected) == 1
        assert isinstance(rejected[0], RuntimeError)
        assert str(rejected[0]).startswith("queue_full:")
        assert len(await plugin.tasks()) == 3
        assert len(await env.db.get_preferences(scope="subagent_session")) == 3
        assert all(task["state"] == "pending" for task in queued)
        assert (await plugin.cancel(queued[0]["agent_id"]))["state"] == "cancelled"
        assert (await plugin.submit("Use the freed slot"))["state"] == "pending"
        assert (await plugin.cancel(running["agent_id"]))["state"] == "cancelled"
    assert not env.service._plugin_admission_locks
