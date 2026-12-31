import asyncio
import copy
import json
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from astrbot.core.agent.input import FileInput, ImageInput, PlainInput
from astrbot.core.agent.run_context import ContextWrapper
from astrbot.core.agent.runtime import (
    AgentPermissions,
    AgentRole,
    Principal,
    PrincipalType,
)
from astrbot.core.agent.tool import FunctionTool, ToolSet
from astrbot.core.astr_agent_runtime.context import AstrAgentContext
from astrbot.core.astr_agent_runtime.main_agent import subagent
from astrbot.core.astr_agent_runtime.subagents import service as service_module
from astrbot.core.astr_agent_runtime.subagents.native import open_native_child
from astrbot.core.astr_agent_runtime.subagents.service import SubAgentService
from astrbot.core.astr_agent_runtime.subagents.store import AgentState, SubAgentStore
from astrbot.core.astr_agent_runtime.tools.subagent import (
    CancelAgentTool,
    ListAgentsTool,
    SendAgentMessageTool,
    SpawnAgentTool,
    WaitAgentTool,
)
from astrbot.core.platform.astr_message_event import AstrMessageEvent, event_context


@pytest.mark.asyncio
async def test_plugin_subagents_keep_their_owner_through_delivery_and_reload(
    environment,
):
    env = environment
    contexts = []
    for plugin_id in ("test/weather", "test/other"):
        event = copy.copy(env.event)
        event.agent_principal = Principal(PrincipalType.PLUGIN, plugin_id)
        wrapper = ContextWrapper(
            context=AstrAgentContext(
                context=env.context,
                event=event,
                agent_session=env.root.agent_session,
                _subagents=env.service,
            )
        )
        await subagent.begin_main_agent(
            wrapper, conversation_id=env.conversation.cid, tools=ToolSet()
        )
        contexts.append(wrapper.context)
    owner, other = contexts
    created = await env.service.spawn(owner, [{"type": "plain", "text": "Work"}])
    agent_id = created["agent_id"]
    await env.service.wait(owner, [agent_id], 2000, "all")
    for foreign in (other, env.root):
        assert env.service.list(foreign) == []
        with pytest.raises(ValueError, match="Unknown subagent"):
            await env.service.cancel(foreign, agent_id)
    event = await asyncio.wait_for(env.context.get_event_queue().get(), 2)
    assert AgentPermissions.from_event(event) == owner.permissions
    assert event.get_sender_id() == env.event.get_sender_id()
    # Reject another plugin on both the cached and persisted session paths.
    cid = created["conversation_id"]
    for cached in (True, False):
        if not cached:
            await env.native._sessions[("subagent", cid)].close()
        with pytest.raises(ValueError, match="principal"):
            await open_native_child(
                env.service, env.service._caller(other), session_id=cid
            )
    restored = SubAgentStore(env.db)
    await restored.load()
    assert (
        restored.get(agent_id, owner.subagent_scope).current.permissions
        == owner.permissions
    )
    assert restored.list(other.subagent_scope) == []
    assert restored.list(env.scope) == []


@pytest.mark.asyncio
async def test_foreign_runner_exchanges_structured_input_without_native_loop(
    environment,
):
    env = environment
    env.context.tool_loop_agent = AsyncMock(
        side_effect=AssertionError("Native execution must not be used")
    )
    messages = [
        {"type": "plain", "text": "Research"},
        {"type": "image", "url": "https://example.com/a.png"},
    ]
    selected = await env.save_agent(
        "researcher", runtime="memory", config={"model": "external"}
    )
    env.memory.open_session = AsyncMock(wraps=env.memory.open_session)
    reply = json.loads(
        await SpawnAgentTool().call(
            env.wrapper, messages, config_id=selected.config_id, name="researcher"
        )
    )
    assert env.memory.open_session.call_args_list[0].kwargs["options"]["config"] == {
        "model": "external"
    }
    agent_id = reply["agent_id"]
    messages[0]["text"] = "Changed"
    result = await env.service.wait(env.root, [agent_id], 2000, "all")
    agent = env.store.get(agent_id, env.scope)
    assert agent.runtime == "memory"
    assert agent.conversation_id.startswith("remote-")
    assert env.memory.sessions[agent.conversation_id][0][0]["text"] == "Research"
    assert isinstance(env.memory.inputs[0].content[0], PlainInput)
    assert isinstance(env.memory.inputs[0].content[1], ImageInput)
    assert result["agents"][0]["state"] == "completed"
    assert "parent_agent_id" not in result["agents"][0]
    await SendAgentMessageTool().call(
        env.wrapper, agent_id, [{"type": "file", "path": "report.pdf"}]
    )
    await env.service.wait(env.root, [agent_id], 2000, "all")
    assert len(env.memory.sessions[agent.conversation_id]) == 2
    assert env.memory.sessions[agent.conversation_id][1] == [
        {"type": "file", "path": "report.pdf"}
    ]
    assert isinstance(env.memory.inputs[1].content[0], FileInput)
    assert all(
        "caller" not in call.kwargs["options"]
        for call in env.memory.open_session.await_args_list
    )
    listing = json.loads(await ListAgentsTool().call(env.wrapper))["agents"]
    assert listing[0]["agent_id"] == agent_id
    assert listing[0]["conversation_id"] == agent.conversation_id
    env.context.tool_loop_agent.assert_not_called()


@pytest.mark.asyncio
async def test_same_agent_inputs_are_serial_and_wait_timeout_does_not_cancel(
    environment,
):
    env = environment
    env.memory.release = asyncio.Event()
    agent = await env.service.spawn(
        env.root, [{"type": "plain", "text": "First"}], runtime="memory"
    )
    conversation_id, _ = await asyncio.wait_for(env.memory.started.get(), 1)
    await env.service.send(
        env.root, agent["agent_id"], [{"type": "plain", "text": "Second"}]
    )
    waiting = json.loads(
        await WaitAgentTool().call(env.wrapper, [agent["agent_id"]], timeout_ms=0)
    )
    assert waiting["timed_out"]
    assert waiting["agents"][0]["state"] == "running"
    assert len(env.memory.sessions[conversation_id]) == 1
    task = env.service._workers[agent["agent_id"]]
    env.memory.release.set()
    await asyncio.wait_for(task, 2)
    assert [batch[0]["text"] for batch in env.memory.sessions[conversation_id]] == [
        "First",
        "Second",
    ]
    assert len(env.store.get(agent["agent_id"], env.scope).turns) == 2


@pytest.mark.asyncio
async def test_shared_worker_releases_files_after_each_callers_last_turn(
    environment, tmp_path
):
    env = environment
    env.root.send_to_user = False
    env.memory.release = asyncio.Event()
    queued = AstrMessageEvent(
        "Queued", env.event.message_obj, env.event.platform_meta, env.event.session_id
    )
    first_file, queued_file = tmp_path / "first.txt", tmp_path / "queued.txt"
    for event, path in ((env.event, first_file), (queued, queued_file)):
        path.touch()
        event.track_temporary_local_file(str(path))

    with event_context(env.event):
        messages = [{"type": "file", "path": str(first_file)}]
        agent = await env.service.spawn(env.root, messages, runtime="memory")
        agent_id = agent["agent_id"]
        worker = env.service._workers[agent_id]
        await asyncio.wait_for(env.memory.started.get(), 1)
        with event_context(queued):
            await env.service.send(
                replace(env.root, event=queued),
                agent_id,
                [{"type": "file", "path": str(queued_file)}],
            )
        await env.service.send(env.root, agent_id, messages)

    assert env.service._workers[agent_id] is worker
    assert queued_file.exists()
    env.memory.release.set()
    env.memory.release = asyncio.Event()
    await asyncio.wait_for(env.memory.started.get(), 1)
    assert queued_file.exists() and first_file.exists()

    env.memory.release.set()
    env.memory.release = asyncio.Event()
    await asyncio.wait_for(env.memory.started.get(), 1)
    assert not queued_file.exists()
    assert first_file.exists()
    env.memory.release.set()
    await asyncio.wait_for(worker, 2)
    assert not first_file.exists()


@pytest.mark.asyncio
async def test_steered_follow_up_caller_released_only_after_absorbing_turn(
    monkeypatch,
):
    service = object.__new__(SubAgentService)
    service._deliveries = {"agent": set()}
    service._workers = {"agent": object()}
    service.store = SimpleNamespace(save=AsyncMock())
    caller = SimpleNamespace(event=object())
    service._task_callers = {("agent", 2): caller}
    turn = SimpleNamespace(turn_id=2)
    agent = SimpleNamespace(agent_id="agent", turns=[turn])
    release = Mock()
    monkeypatch.setattr(
        service_module.active_event_registry, "release_background_task", release
    )

    async def receipt():
        return True

    await service._confirm_follow_up(agent, turn, receipt())

    # Receipt confirmed consumption, but the absorbing turn still runs:
    # ownership (and its temporary files) must not be released yet.
    assert agent.turns == []
    release.assert_not_called()
    assert service._task_callers == {("agent", 2): caller}

    service._release_absorbed_callers(agent)

    release.assert_called_once_with(caller.event, service._workers["agent"])
    assert service._task_callers == {}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "changed",
    [
        {"umo": "another:FriendMessage:alice"},
        {"conversation_id": "other"},
    ],
)
async def test_agent_scope_prevents_cross_conversation_access(environment, changed):
    env = environment
    agent = await env.service.spawn(
        env.root, [{"type": "plain", "text": "Private"}], runtime="memory"
    )
    other = replace(env.root, subagent_scope=replace(env.scope, **changed))
    assert env.service.list(other) == []
    with pytest.raises(ValueError, match="Unknown subagent"):
        await env.service.send(
            other, agent["agent_id"], [{"type": "plain", "text": "Steal"}]
        )
    with pytest.raises(ValueError, match="Unknown subagent"):
        await env.service.result(other, agent["agent_id"])
    with pytest.raises(ValueError, match="Unknown subagent"):
        await env.service.cancel(other, agent["agent_id"])


@pytest.mark.asyncio
@pytest.mark.parametrize("environment", ["test:GroupMessage:room"], indirect=True)
async def test_group_members_share_agents_but_keep_each_inputs_caller(environment):
    env = environment
    env.event.role = "admin"
    env.root.permissions = AgentPermissions(AgentRole.ADMIN)
    env.root.plugin_tools = ToolSet(
        [FunctionTool(name="plugin_tool", description="Plugin", parameters={})]
    )
    env.root.plugin_skills = []
    env.memory.release = asyncio.Event()
    agent = await env.service.spawn(
        env.root, [{"type": "plain", "text": "First"}], runtime="memory"
    )
    await asyncio.wait_for(env.memory.started.get(), 1)
    wrappers = []
    for sender, role in [("bob", AgentRole.MEMBER), ("carol", AgentRole.ADMIN)]:
        event = copy.copy(env.event)
        event.message_obj = copy.deepcopy(env.event.message_obj)
        event.message_obj.sender.user_id = sender
        event.role = role.value
        wrapper = ContextWrapper(
            context=AstrAgentContext(
                context=env.context,
                event=event,
                permissions=AgentPermissions(role),
                plugin_tools=env.root.plugin_tools,
                plugin_skills=env.root.plugin_skills,
                agent_session=env.root.agent_session,
                _subagents=env.service,
            )
        )
        await subagent.begin_main_agent(
            wrapper, conversation_id=env.conversation.cid, tools=ToolSet()
        )
        assert wrapper.context.subagent_scope == env.scope
        listing = json.loads(await ListAgentsTool().call(wrapper))["agents"]
        assert [item["agent_id"] for item in listing] == [agent["agent_id"]]
        await SendAgentMessageTool().call(
            wrapper, agent["agent_id"], [{"type": "plain", "text": sender}]
        )
        wrappers.append(wrapper)

    # A later read must not replace the caller of already queued input.
    env.service.list(env.root)
    env.memory.release.set()
    await asyncio.wait_for(env.service._workers[agent["agent_id"]], 2)
    assert [
        (input.sender_id, input.permissions.role) for input in env.memory.inputs
    ] == [
        ("alice", AgentRole.ADMIN),
        ("bob", AgentRole.MEMBER),
        ("carol", AgentRole.ADMIN),
    ]
    assert all(input.tools.names() == ["plugin_tool"] for input in env.memory.inputs)
    assert all(input.skills == [] for input in env.memory.inputs)
    assert (await env.service.result(wrappers[0].context, agent["agent_id"]))[
        "result"
    ] == "carol"
    await CancelAgentTool().call(wrappers[0], agent["agent_id"])
    assert not env.service._task_callers


@pytest.mark.asyncio
@pytest.mark.parametrize("started", [False, True])
async def test_cancel_before_or_during_execution_keeps_conversation_reusable(
    environment, started
):
    env = environment
    env.memory.release = asyncio.Event()
    reply = await env.service.spawn(
        env.root, [{"type": "plain", "text": "Initial"}], runtime="memory"
    )
    if started:
        await asyncio.wait_for(env.memory.started.get(), 1)
        await env.service.send(
            env.root, reply["agent_id"], [{"type": "plain", "text": "Queued"}]
        )
    await CancelAgentTool().call(env.wrapper, reply["agent_id"])
    record = env.store.get(reply["agent_id"], env.scope)
    assert all(turn.state == AgentState.CANCELLED for turn in record.turns)
    env.memory.release.set()
    await env.service.send(
        env.root, reply["agent_id"], [{"type": "plain", "text": "Resume"}]
    )
    result = await env.service.wait(env.root, [reply["agent_id"]], 2000, "all")
    assert result["agents"][0]["result"] == "Resume"
    assert len(record.turns) == (3 if started else 2)


@pytest.mark.asyncio
async def test_queue_time_is_included_in_timeout_and_capacity_is_released(environment):
    env = environment
    env.config.update(max_concurrent_agents=1, task_timeout=1)
    env.memory.release = asyncio.Event()
    first = await env.service.spawn(
        env.root, [{"type": "plain", "text": "Busy"}], runtime="memory"
    )
    await asyncio.wait_for(env.memory.started.get(), 1)
    second = await env.service.spawn(
        env.root, [{"type": "plain", "text": "Waiting"}], runtime="memory"
    )
    result = await env.service.wait(
        env.root, [first["agent_id"], second["agent_id"]], 2500, "all"
    )
    assert not result["timed_out"]
    assert {item["state"] for item in result["agents"]} == {"timed_out"}
    assert env.service._running == {}


@pytest.mark.asyncio
async def test_failure_is_queryable_and_does_not_prevent_later_input(environment):
    env = environment
    env.memory.failure = ValueError("Remote unavailable")
    agent = await env.service.spawn(
        env.root, [{"type": "plain", "text": "Task"}], runtime="memory"
    )
    failed = await env.service.wait(env.root, [agent["agent_id"]], 2000, "all")
    assert failed["agents"][0]["error"] == "Remote unavailable"
    env.memory.failure = None
    await env.service.send(
        env.root, agent["agent_id"], [{"type": "plain", "text": "Retry"}]
    )
    result = await env.service.wait(env.root, [agent["agent_id"]], 2000, "all")
    assert result["agents"][0]["result"] == "Retry"


@pytest.mark.asyncio
async def test_rejects_nested_delegation_and_failed_initial_persistence(environment):
    env = environment
    worker = replace(env.root, is_subagent=True)
    with pytest.raises(ValueError, match="cannot create"):
        await env.service.spawn(worker, [{"type": "plain", "text": "Nested"}])
    env.db.insert_preference_or_update = AsyncMock(side_effect=OSError("Disk full"))
    with pytest.raises(OSError):
        await env.service.spawn(
            env.root, [{"type": "plain", "text": "Task"}], runtime="memory"
        )
    assert not env.store.agents
    assert not env.service._workers


@pytest.mark.asyncio
async def test_runner_cannot_reuse_an_existing_agents_conversation(environment):
    env = environment
    agent = await env.service.spawn(
        env.root, [{"type": "plain", "text": "First"}], runtime="memory"
    )
    await env.service.wait(env.root, [agent["agent_id"]], 2000, "all")
    other = await env.memory.open_session()
    env.memory.open_session = AsyncMock(
        return_value=env.memory.handles[agent["conversation_id"]]
    )
    with pytest.raises(ValueError, match="already owned"):
        await env.service.spawn(
            env.root, [{"type": "plain", "text": "Second"}], runtime="memory"
        )
    assert len(env.store.agents) == 1

    env.memory.open_session.return_value = other
    await env.service.send(
        env.root, agent["agent_id"], [{"type": "plain", "text": "Private follow-up"}]
    )
    result = await env.service.wait(env.root, [agent["agent_id"]], 2000, "all")
    assert result["agents"][0]["state"] == "failed"
    assert "different session" in result["agents"][0]["error"]
    assert not other.closed
    assert not await other.history()


@pytest.mark.asyncio
async def test_shutdown_during_session_creation_never_starts_work(environment):
    env = environment
    started, release = asyncio.Event(), asyncio.Event()

    original_open = env.memory.open_session

    async def create(**kwargs):
        started.set()
        await release.wait()
        return await original_open(**kwargs)

    env.memory.open_session = create
    opening = asyncio.create_task(
        env.service.spawn(
            env.root, [{"type": "plain", "text": "Task"}], runtime="memory"
        )
    )
    await started.wait()
    await env.service.close()
    release.set()
    with pytest.raises(ValueError, match="shutting down"):
        await opening
    assert not env.store.agents
    assert not env.service._workers
    assert all(handle._closed for handle in env.memory.handles.values())


@pytest.mark.asyncio
async def test_memory_session_keeps_follow_up_after_cancellation(
    environment,
):
    """A headless runtime can queue, cancel, and replay turns without chat delivery."""
    from astrbot.core.agent.runtime import AgentInput, AgentSessionRef, TurnStatus
    from astrbot.core.agent_service import AgentService

    memory = environment.memory
    service = AgentService(context=None, runtimes={"memory": memory})
    memory.release = asyncio.Event()
    try:
        session = await service.open_session(runtime="memory")
        first = await session.run_turn(
            AgentInput(
                permissions=AgentPermissions(), content=[PlainInput(text="First")]
            )
        )
        await asyncio.wait_for(memory.started.get(), 1)
        next_input = AgentInput(
            permissions=AgentPermissions(), content=[PlainInput(text="Second")]
        )
        assert first.steer(next_input) is None
        second = await first.follow_up(next_input)
        await first.cancel()
        assert (await first.result()).status == TurnStatus.CANCELLED
        memory.release.set()
        result = await asyncio.wait_for(second.result(), 1)
        assert result.text == "Second"

        events = [event async for event in second.events()]
        assert [event.type for event in events] == ["turn.started", "turn.finished"]
        assert events[-1].session == AgentSessionRef("memory", session.id)
        assert events[-1].payload.result == result
        assert [event async for event in second.events()] == events

        await session.close()
        reopened = await memory.open_session(session_id=session.id)
        assert [item["content"] for item in await reopened.history()] == [
            "First",
            "Second",
        ]
        with pytest.raises(ValueError, match="Unknown memory session"):
            await memory.open_session(session_id="missing")
    finally:
        await service.close()
        await memory.close()
