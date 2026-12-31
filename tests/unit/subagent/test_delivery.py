import asyncio
import json
from dataclasses import replace
from time import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from astrbot.core.agent.runtime import AgentSessionRef, InputReceipt, TurnResult
from astrbot.core.agent_chat import ActiveChat
from astrbot.core.astr_agent_runtime import AstrAgentRuntime
from astrbot.core.astr_agent_runtime.main_agent import subagent
from astrbot.core.astr_agent_runtime.subagents import service as service_module
from astrbot.core.astr_agent_runtime.subagents.service import (
    RESTART_INTERRUPTED_ERROR,
    SubAgentService,
)
from astrbot.core.astr_agent_runtime.subagents.store import (
    AgentRecord,
    AgentState,
    DeliveryStage,
    SubAgentStore,
    TaskRecord,
)
from astrbot.core.provider.entities import ProviderRequest
from astrbot.core.utils.active_event_registry import active_event_registry


@pytest.mark.asyncio
@pytest.mark.parametrize("parent_runtime", ["astrbot", "memory"])
async def test_result_steers_only_the_direct_parent_and_commits_after_receipt(
    environment,
    parent_runtime,
):
    env = environment
    parent = await env.context.agent.open_chat_session(env.scope.umo, parent_runtime)
    parent_ref = AgentSessionRef(parent_runtime, parent.id)
    env.root.agent_session = parent_ref
    receipt = InputReceipt()
    submitted = asyncio.Event()

    def steer(input, *, key):
        assert env.context.agent.chat_for(parent.active_turn).event is env.event
        assert input.sender_id == env.event.get_sender_id()
        submitted.set()
        assert input.content[0].type == "plain"
        assert "[Subagent results]" in input.content[0].text
        return receipt

    async def settled():
        parent.active_turn = None
        return TurnResult()

    parent.active_turn = SimpleNamespace(
        steer=MagicMock(side_effect=steer),
        result=settled,
        id="parent",
    )
    env.context.agent._active_chats["parent"] = ActiveChat(parent.active_turn, env.event, True)
    env.context.conversation_manager.get_curr_conversation_id.return_value = "other"
    other = await env.context.agent.open_chat_session(env.scope.umo, "astrbot")
    other.active_turn = SimpleNamespace(
        steer=MagicMock(side_effect=AssertionError("Wrong parent")),
        id="other",
    )
    agent = await env.service.spawn(
        env.root, [{"type": "plain", "text": "Finished"}], runtime="memory"
    )
    # A child must finish independently of its parent acknowledging delivery.
    await asyncio.wait_for(env.service._workers[agent["agent_id"]], 5)
    await asyncio.wait_for(submitted.wait(), 1)
    assert agent["agent_id"] not in env.service._workers
    record = env.store.get(agent["agent_id"], env.scope)
    assert record.parent == parent_ref
    assert record.current.delivery == "pending"
    assert env.context.get_event_queue().empty()
    assert not env.wrapper.messages
    receipt.resolve(True)
    await asyncio.gather(*list(env.service.delivery._notifications.values()))
    assert record.current.delivery == "committed"
    other.active_turn.steer.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("accepted", [False, True])
async def test_unconsumed_steering_queues_results_for_the_same_parent(
    environment, accepted
):
    env = environment
    parent = await env.context.agent.open_chat_session(
        env.scope.umo, "astrbot", session_id=env.scope.conversation_id
    )
    receipt = InputReceipt()
    attempted, release = asyncio.Event(), asyncio.Event()

    def steer(input, *, key):
        attempted.set()
        return receipt if accepted else None

    async def settled():
        await release.wait()
        parent.active_turn = None
        return TurnResult()

    parent.active_turn = SimpleNamespace(
        steer=steer, result=settled, id="parent"
    )
    env.context.agent._active_chats["parent"] = ActiveChat(parent.active_turn, env.event, True)
    agent = await env.service.spawn(
        env.root, [{"type": "plain", "text": "Result body"}], runtime="memory"
    )
    # A child must finish independently of its parent acknowledging delivery.
    await asyncio.wait_for(env.service._workers[agent["agent_id"]], 5)
    await asyncio.wait_for(attempted.wait(), 1)
    assert agent["agent_id"] not in env.service._workers
    assert env.context.get_event_queue().empty()
    env.context.conversation_manager.get_curr_conversation_id.return_value = (
        "another-conversation"
    )
    receipt.resolve(False)
    release.set()
    await asyncio.gather(*list(env.service.delivery._notifications.values()))
    event = env.context.get_event_queue().get_nowait()
    assert event.agent_session == AgentSessionRef("astrbot", env.scope.conversation_id)
    assert "Result body" in event.message_str
    assert event.get_sender_id() == env.event.get_sender_id()
    assert event.unified_msg_origin == env.scope.umo
    assert env.store.get(agent["agent_id"], env.scope).current.delivery == "pending"


async def _restart_service(env) -> SubAgentService:
    """Rebind the chat and delegation services to the same fresh native runtime.

    Args:
        env: Fixture retaining the database and the host runtime registry.

    Returns:
        A restarted delegation service with the persisted records reloaded.
    """
    restarted = SubAgentService(SubAgentStore(env.db), env.runtimes, env.agent_configs)
    env.context.agent.subagents = restarted
    native = AstrAgentRuntime(env.context)
    env.runtimes["astrbot"] = native
    env.root._subagents = restarted
    await restarted.start(env.context)
    return restarted


@pytest.mark.asyncio
@pytest.mark.parametrize("saved", [False, True])
@pytest.mark.parametrize("with_parent", [False, True])
async def test_restart_reconciles_result_receipts_from_parent_history(
    environment, saved, with_parent
):
    env = environment
    agent = await env.service.spawn(
        env.root, [{"type": "plain", "text": "Finished"}], runtime="memory"
    )
    results = await env.service.wait(env.root, [agent["agent_id"]], 2000, "all")
    if saved:
        env.conversation.history = json.dumps(results)
    await env.service.close()
    if not with_parent:
        row = await env.db.get_preference(
            "subagent_session", env.scope.umo, agent["agent_id"]
        )
        data = dict(row.value)
        data.pop("parent")
        data["scope"]["sender_id"] = data["owner"].pop("sender_id")
        await env.db.insert_preference_or_update(
            "subagent_session", env.scope.umo, agent["agent_id"], data
        )
    while not env.context.get_event_queue().empty():
        env.context.get_event_queue().get_nowait()
    restarted = await _restart_service(env)
    await asyncio.gather(*list(restarted.delivery._notifications.values()))
    assert env.context.get_event_queue().empty() == saved
    restored = restarted.store.get(agent["agent_id"], env.scope)
    assert restored.parent == AgentSessionRef("astrbot", env.scope.conversation_id)
    assert restored.runtime == "memory"
    assert restored.current.delivery == ("committed" if saved else "pending")
    assert restored.owner["sender_id"] == env.event.get_sender_id()
    if not saved:
        event = env.context.get_event_queue().get_nowait()
        assert event.get_sender_id() == env.event.get_sender_id()
    await restarted.close()


@pytest.mark.asyncio
async def test_shutdown_and_restart_do_not_replay_unfinished_prompts(environment):
    env = environment
    env.memory.release = asyncio.Event()
    agent = await env.service.spawn(
        env.root, [{"type": "plain", "text": "Running"}], runtime="memory"
    )
    conversation_id, _ = await asyncio.wait_for(env.memory.started.get(), 1)
    await env.service.send(
        env.root, agent["agent_id"], [{"type": "plain", "text": "Queued"}]
    )
    await env.service.close()
    restarted = await _restart_service(env)
    record = restarted.store.get(agent["agent_id"], env.scope)
    assert all(turn.state == AgentState.INTERRUPTED for turn in record.turns)
    assert len(env.memory.sessions[conversation_id]) == 1
    assert not restarted._workers
    env.memory.release.set()
    await restarted.send(
        env.root, record.agent_id, [{"type": "plain", "text": "Resume"}]
    )
    result = await restarted.wait(env.root, [record.agent_id], 2000, "all")
    assert result["agents"][0]["result"] == "Resume"
    assert record.conversation_id == conversation_id
    assert [batch[0]["text"] for batch in env.memory.sessions[conversation_id]] == [
        "Running",
        "Resume",
    ]
    await restarted.close()


def _turn(
    tid: int,
    text: str,
    state: AgentState,
    started_at: float | None = None,
    finished_at: float | None = None,
    completed_steps: int = 0,
    delivery: DeliveryStage = DeliveryStage.COMMITTED,
    **kw,
) -> TaskRecord:
    return TaskRecord(
        tid,
        [{"type": "plain", "text": text}],
        state=state,
        created_at=kw.pop("created_at", 1000.0),
        started_at=started_at,
        finished_at=finished_at,
        completed_steps=completed_steps,
        delivery=delivery,
        **kw,
    )


def _agent(env, aid: str, *turns: TaskRecord, created_at: float = 999.0) -> AgentRecord:
    owner = {
        "sender_id": env.event.get_sender_id(),
        "sender_name": env.event.message_obj.sender.nickname,
        "group_id": None,
        "plugins_name": None,
        "was_admin": False,
    }
    return AgentRecord(
        aid,
        env.scope,
        "memory",
        f"{aid}-worker",
        f"remote-{aid}",
        {"config": {}},
        owner,
        AgentSessionRef("astrbot", env.scope.conversation_id),
        list(turns),
        len(turns) + 1,
        created_at,
    )


@pytest.mark.asyncio
async def test_startup_settles_crash_orphans_preserves_terminals_and_reloads_consistently(
    environment, monkeypatch
):
    env, seed = environment, SubAgentStore(environment.db)
    pend = _agent(
        env,
        "orphan-pending",
        _turn(1, "Wait", AgentState.PENDING, delivery=DeliveryStage.PENDING),
    )
    mixed = _agent(
        env,
        "orphan-mixed",
        _turn(1, "Done", AgentState.COMPLETED, 1006.0, 1010.0, 2, result="done"),
        _turn(2, "Run", AgentState.RUNNING, 1020.0, None, 3, DeliveryStage.PENDING),
        _turn(3, "Queue", AgentState.PENDING, delivery=DeliveryStage.PENDING),
        created_at=1004.0,
    )
    terms = [
        _agent(
            env,
            f"term-{st.value}",
            _turn(1, st.value, st, ts - 4, ts, error=e, created_at=ts - 5),
        )
        for st, e, ts in [
            (AgentState.FAILED, "boom", 1030.0),
            (AgentState.CANCELLED, "Cancelled", 1040.0),
        ]
    ]
    for r in [pend, mixed, *terms]:
        await seed.save(r)
    svc = SubAgentService(SubAgentStore(env.db), {"memory": env.memory})
    save_spy = AsyncMock(wraps=svc.store.save)
    monkeypatch.setattr(svc.store, "save", save_spy)
    before = time()
    try:
        await svc.start(env.context)
        sp, sm = (
            svc.store.get("orphan-pending", env.scope),
            svc.store.get("orphan-mixed", env.scope),
        )
        assert replace(sp, turns=pend.turns) == pend and sm.turns[0] == mixed.turns[0]
        for turn, orig in [
            (sp.turns[0], pend.turns[0]),
            (sm.turns[1], mixed.turns[1]),
            (sm.turns[2], mixed.turns[2]),
        ]:
            assert turn.finished_at is not None and turn.finished_at >= before
            assert turn == replace(
                orig,
                state=AgentState.INTERRUPTED,
                error=RESTART_INTERRUPTED_ERROR,
                finished_at=turn.finished_at,
            )
        assert all(svc.store.get(t.agent_id, env.scope).turns == t.turns for t in terms)
        saved_ids = [c.args[0].agent_id for c in save_spy.await_args_list]
        assert len(saved_ids) == 2 and set(saved_ids) == {
            "orphan-pending",
            "orphan-mixed",
        }
        pt = sp.turns[0]
        item = {i["agent_id"]: i for i in svc.list(env.root)}["orphan-pending"]
        q = await svc.result(env.root, "orphan-pending")
        assert (item["state"], item["finished_at"]) == ("interrupted", pt.finished_at)
        assert (q["state"], q["error"], q["finished_at"]) == (
            "interrupted",
            RESTART_INTERRUPTED_ERROR,
            pt.finished_at,
        )
        reloaded = SubAgentStore(env.db)
        await reloaded.load()
        assert reloaded.get("orphan-pending", env.scope).turns[0] == pt
        assert reloaded.get("orphan-mixed", env.scope).turns == sm.turns
        assert all(reloaded.get(t.agent_id, env.scope).turns == t.turns for t in terms)
        assert svc._running == {}
    finally:
        await svc.close()


@pytest.mark.asyncio
async def test_repeated_start_is_idempotent_and_preserves_active_tasks(
    environment, monkeypatch
):
    env, seed = environment, SubAgentStore(environment.db)
    await seed.save(
        _agent(
            env,
            "orphan-running",
            _turn(1, "Crashed", AgentState.RUNNING, started_at=1001.0),
        )
    )
    svc, pre = SubAgentService(SubAgentStore(env.db), {"memory": env.memory}), None
    env.memory.release = asyncio.Event()
    try:
        # Part A: repeated start() after startup is a no-op and preserves active tasks.
        await svc.start(env.context)
        orphan = svc.store.get("orphan-running", env.scope).turns[0]
        ts0 = orphan.finished_at
        assert (orphan.state, orphan.error) == (
            AgentState.INTERRUPTED,
            RESTART_INTERRUPTED_ERROR,
        )
        live = await svc.spawn(
            env.root, [{"type": "plain", "text": "Run"}], runtime="memory"
        )
        await asyncio.wait_for(env.memory.started.get(), 1)
        await svc.send(env.root, live["agent_id"], [{"type": "plain", "text": "Queue"}])
        rec = svc.store.get(live["agent_id"], env.scope)
        load_spy, save_spy = (
            AsyncMock(wraps=svc.store.load),
            AsyncMock(wraps=svc.store.save),
        )
        monkeypatch.setattr(svc.store, "load", load_spy)
        monkeypatch.setattr(svc.store, "save", save_spy)
        await svc.start(env.context)
        load_spy.assert_not_awaited()
        save_spy.assert_not_awaited()
        assert (orphan.finished_at, orphan.error) == (ts0, RESTART_INTERRUPTED_ERROR)
        assert svc.store.get(live["agent_id"], env.scope) is rec
        assert [t.state for t in rec.turns] == [AgentState.RUNNING, AgentState.PENDING]
        env.memory.release.set()
        await asyncio.wait_for(svc._workers[live["agent_id"]], 2)
        assert [t.state for t in rec.turns] == [AgentState.COMPLETED] * 2
        assert [t.result for t in rec.turns] == ["Run", "Queue"] and svc._running == {}

        # Part B: live tasks and pending _cleanup_tasks are protected while orphans settle.
        crec = _agent(env, "cleanup-race", _turn(1, "Cancel", AgentState.PENDING))
        await seed.save(
            _agent(env, "orphan-pending-b", _turn(1, "Stale", AgentState.PENDING))
        )
        await seed.save(crec)
        env.memory.release = asyncio.Event()
        pre = SubAgentService(SubAgentStore(env.db), {"memory": env.memory})

        async def finish_cleanup() -> None:
            await asyncio.sleep(0)
            crec.turns[0] = replace(
                crec.turns[0],
                state=AgentState.CANCELLED,
                error="Stopped",
                finished_at=time(),
            )
            await seed.save(crec)

        ct = asyncio.create_task(finish_cleanup())
        pre._cleanup_tasks.add(ct)
        ct.add_done_callback(pre._cleanup_tasks.discard)
        plive = await pre.spawn(
            env.root, [{"type": "plain", "text": "Live"}], runtime="memory"
        )
        await asyncio.wait_for(env.memory.started.get(), 1)
        prec = pre.store.get(plive["agent_id"], env.scope)
        await pre.start(env.context)
        assert (
            pre.store.get("orphan-pending-b", env.scope).turns[0].state
            == AgentState.INTERRUPTED
        )
        assert (
            pre.store.get("cleanup-race", env.scope).turns[0].state
            == AgentState.CANCELLED
        )
        assert (
            pre.store.get(plive["agent_id"], env.scope) is prec
            and prec.turns[0].state == AgentState.RUNNING
        )
        env.memory.release.set()
        res = await pre.wait(env.root, [plive["agent_id"]], 2000, "all")
        assert (res["agents"][0]["state"], res["agents"][0]["result"]) == (
            "completed",
            "Live",
        )
        assert pre._running == {}
    finally:
        env.memory.release.set()
        await svc.close()
        if pre is not None:
            await pre.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("with_terminals", [False, True])
async def test_start_with_no_orphans_has_no_write_side_effects(
    environment, monkeypatch, with_terminals
):
    env, records = environment, []
    while not env.context.get_event_queue().empty():
        env.context.get_event_queue().get_nowait()
    if with_terminals:
        seed = SubAgentStore(env.db)
        records = [
            _agent(
                env,
                "done-a",
                _turn(
                    1,
                    "Done",
                    AgentState.COMPLETED,
                    result="ok",
                    started_at=1001.0,
                    finished_at=1002.0,
                ),
            ),
            _agent(
                env,
                "stop-a",
                _turn(
                    1,
                    "Stop",
                    AgentState.INTERRUPTED,
                    error="prior",
                    started_at=1011.0,
                    finished_at=1012.0,
                ),
            ),
        ]
        for r in records:
            await seed.save(r)
    svc = SubAgentService(SubAgentStore(env.db), {"memory": env.memory})
    save_spy = AsyncMock(wraps=svc.store.save)
    monkeypatch.setattr(svc.store, "save", save_spy)
    try:
        await svc.start(env.context)
        save_spy.assert_not_awaited()
        assert len(svc.store.agents) == len(records)
        assert all(
            svc.store.get(r.agent_id, env.scope).turns == r.turns for r in records
        )
        assert env.context.get_event_queue().empty() and svc._running == {}
    finally:
        await svc.close()


@pytest.mark.asyncio
async def test_start_logs_and_propagates_settlement_persistence_failure(
    environment, monkeypatch
):
    env = environment
    await SubAgentStore(env.db).save(
        _agent(env, "orphan-fail-save", _turn(1, "Crash", AgentState.PENDING))
    )
    svc = SubAgentService(SubAgentStore(env.db), {"memory": env.memory})
    orig_save, orig_sched, logged = svc.store.save, svc.delivery.schedule, []
    monkeypatch.setattr(
        service_module.logger,
        "exception",
        lambda m, *a, **k: logged.append(m % a if a else str(m)),
    )
    monkeypatch.setattr(svc.store, "save", AsyncMock(side_effect=OSError("Disk full")))
    try:
        with pytest.raises(OSError, match="Disk full"):
            await svc.start(env.context)
        assert any("orphan-fail-save" in line for line in logged) and not svc._started
        monkeypatch.setattr(svc.store, "save", orig_save)
        monkeypatch.setattr(
            svc.delivery, "schedule", MagicMock(side_effect=RuntimeError("sched full"))
        )
        with pytest.raises(RuntimeError, match="sched full"):
            await svc.start(env.context)
        assert not svc._started
        sched_spy = MagicMock(wraps=orig_sched)
        monkeypatch.setattr(svc.delivery, "schedule", sched_spy)
        await env.db.insert_preference_or_update(
            "subagent_session", env.scope.umo, "bad-row", {"agent_id": "bad-row"}
        )
        await svc.start(env.context)
        sched_spy.assert_called_once_with(env.scope)
        assert not svc._started
        reloaded = SubAgentStore(env.db)
        await reloaded.load()
        pt = reloaded.get("orphan-fail-save", env.scope).turns[0]
        assert pt.state == AgentState.INTERRUPTED and pt.finished_at is not None
        await SubAgentStore(env.db).save(
            _agent(
                env,
                "bad-row",
                _turn(1, "Fix", AgentState.COMPLETED, finished_at=1002.0),
            )
        )
        await svc.start(env.context)
        assert (
            svc._started
            and svc.store.get("bad-row", env.scope).turns[0].state
            == AgentState.COMPLETED
        )
    finally:
        monkeypatch.setattr(svc.store, "save", orig_save)
        monkeypatch.setattr(svc.delivery, "schedule", orig_sched)
        await svc.close()


@pytest.mark.asyncio
async def test_native_history_survives_service_and_runner_restart(environment):
    env = environment
    agent = await env.service.spawn(
        env.root, [{"type": "plain", "text": "Remember this"}]
    )
    await env.service.wait(env.root, [agent["agent_id"]], 2000, "all")
    await env.service.close()
    restarted = await _restart_service(env)
    await restarted.send(
        env.root, agent["agent_id"], [{"type": "plain", "text": "Continue"}]
    )
    result = await restarted.wait(env.root, [agent["agent_id"]], 2000, "all")
    assert result["agents"][0]["state"] == "completed"
    assert "Remember this" in str(env.provider.text_chat.call_args.kwargs["contexts"])
    assert "Continue" in str(env.provider.text_chat.call_args.kwargs["contexts"])
    await restarted.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("reason", ["deleted", "stopped"])
async def test_deleted_or_stopped_parents_are_not_woken(environment, reason):
    env = environment
    if reason == "deleted":
        env.context.conversation_manager.get_conversation.return_value = None
    else:
        active_event_registry.get_background_stop_signal(env.event).set()
    if reason == "stopped":
        with pytest.raises(ValueError, match="stopped"):
            await env.service.spawn(
                env.root, [{"type": "plain", "text": "Finished"}], runtime="memory"
            )
        return
    agent = await env.service.spawn(
        env.root, [{"type": "plain", "text": "Finished"}], runtime="memory"
    )
    await env.service._workers[agent["agent_id"]]
    await asyncio.gather(*list(env.service.delivery._notifications.values()))
    assert env.context.get_event_queue().empty()


@pytest.mark.asyncio
@pytest.mark.parametrize("read_result", [False, True])
async def test_native_parent_receives_child_result_with_pending_tool(
    environment, monkeypatch, read_result
):
    from astrbot.core.agent.run_context import ContextWrapper
    from astrbot.core.agent.runtime import AgentInput, AgentPermissions
    from astrbot.core.agent.tool import FunctionTool, ToolSet
    from astrbot.core.astr_agent_runtime.context import AstrAgentContext
    from astrbot.core.astr_agent_runtime.hooks import MainAgentHooks
    from astrbot.core.astr_agent_runtime.main_agent import (
        MainAgentBuildResult,
        builder,
        settlement,
    )
    from astrbot.core.astr_agent_runtime.runner import AgentRunner
    from astrbot.core.astr_agent_runtime.tool_executor import FunctionToolExecutor
    from astrbot.core.provider.entities import LLMResponse

    env = environment
    child_done, release, offered = asyncio.Event(), asyncio.Event(), asyncio.Event()
    child_ids = []
    parent = await env.context.agent.open_chat_session(
        env.scope.umo, "astrbot", session_id=env.scope.conversation_id
    )
    original_steer = parent.steer_turn

    def steer(turn, input):
        offered.set()
        return original_steer(turn, input)

    monkeypatch.setattr(parent, "steer_turn", steer)

    class WaitForChild(FunctionTool):
        async def call(self, context, **kwargs):
            child = await env.service.spawn(
                context.context,
                [{"type": "plain", "text": "Child answer"}],
                runtime="memory",
            )
            child_ids.append(child["agent_id"])
            if read_result:
                result = await env.service.wait(context.context, child_ids, 2000, "all")
                reply = json.dumps(result)
            else:
                await env.service._workers[child["agent_id"]]
                reply = "The tool finished"
            child_done.set()
            await release.wait()
            return reply

    async def build(*, req, **kwargs):
        req.func_tool = ToolSet(
            [WaitForChild(name="wait_for_child", description="Wait", parameters={})]
        )
        runner = AgentRunner()
        await runner.reset(
            provider=env.provider,
            request=req,
            run_context=ContextWrapper(
                context=AstrAgentContext(context=env.context, event=env.event, _subagents=env.service, agent_session=env.root.agent_session)
            ),
            tool_executor=FunctionToolExecutor(),
            agent_hooks=MainAgentHooks(req),
            streaming=False,
        )
        return MainAgentBuildResult(runner, req, env.provider)

    async def save(umo, cid, **kwargs):
        env.conversation.history = json.dumps(kwargs["history"])

    env.context.conversation_manager.update_conversation.side_effect = save
    env.provider.text_chat.side_effect = [
        LLMResponse(
            role="assistant",
            tools_call_name=["wait_for_child"],
            tools_call_ids=["one"],
            tools_call_args=[{}],
        ),
        LLMResponse(role="assistant", completion_text="Finished parent"),
    ]
    monkeypatch.setattr(builder, "build_main_agent", build)
    monkeypatch.setattr(settlement.Metric, "upload", AsyncMock())
    env.event.set_extra(
        "provider_request", ProviderRequest(prompt="Parent task", conversation=env.conversation)
    )
    turn = await env.context.agent.start_chat_turn(
        parent,
        AgentInput(
            permissions=AgentPermissions.from_event(env.event),
            sender_id=env.event.get_sender_id(),
            streaming=False,
        ),
        env.event,
        admit=AsyncMock(return_value=True),
    )
    await asyncio.wait_for(child_done.wait(), 2)
    try:
        if not read_result:
            await asyncio.wait_for(offered.wait(), 2)
            assert "Child answer" not in str(parent._runner.run_context.messages)
        assert not turn.done
    finally:
        release.set()
    assert (await asyncio.wait_for(turn.result(), 2)).text == "Finished parent"
    await asyncio.wait_for(
        asyncio.gather(*list(env.service.delivery._notifications.values())), 2
    )
    assert env.store.get(child_ids[0], env.scope).current.delivery == "committed"
    assert "Child answer" in env.conversation.history
    assert env.context.get_event_queue().empty()


@pytest.mark.asyncio
async def test_idle_result_runs_through_pipeline_once_and_commits_to_parent(
    environment, monkeypatch
):
    import copy

    from astrbot.core.agent.run_context import ContextWrapper
    from astrbot.core.astr_agent_runtime.context import AstrAgentContext
    from astrbot.core.astr_agent_runtime.hooks import MainAgentHooks
    from astrbot.core.astr_agent_runtime.main_agent import (
        MainAgentBuildResult,
        builder,
        settlement,
    )
    from astrbot.core.astr_agent_runtime.main_agent.request import prepare_request
    from astrbot.core.astr_agent_runtime.runner import AgentRunner
    from astrbot.core.astr_agent_runtime.tool_executor import FunctionToolExecutor
    from astrbot.core.config.default import DEFAULT_CONFIG
    from astrbot.core.event_bus import EventBus
    from astrbot.core.pipeline.context import PipelineContext
    from astrbot.core.pipeline.scheduler import PipelineScheduler

    env = environment
    config = copy.deepcopy(DEFAULT_CONFIG)
    config["agent"]["config"]["subagents"] = env.config
    config["provider_settings"]["streaming_response"] = False
    env.context.get_config = lambda **_: config
    env.context.astrbot_config_mgr = SimpleNamespace(
        _create_message_config=lambda _: (copy.deepcopy(config), frozenset())
    )
    env.context.send_message = AsyncMock(return_value=True)
    monkeypatch.setattr(
        env.context, "get_using_tts_provider_async", AsyncMock(return_value=None)
    )
    committed = asyncio.Event()
    save_record = env.store.save

    async def persist(record):
        await save_record(record)
        if record.current.delivery == "committed":
            committed.set()

    monkeypatch.setattr(env.store, "save", persist)

    async def save(umo, cid, **kwargs):
        env.conversation.history = json.dumps(kwargs["history"])

    async def build(*, event, config, req=None, collected_input=None, **kwargs):
        prepared = await prepare_request(
            event, env.context, config, env.provider, req, collected_input
        )
        if not await subagent.apply_subagents(
            prepared.request, env.context, event, service=env.service
        ):
            return None
        runner = AgentRunner()
        await runner.reset(
            provider=env.provider,
            request=prepared.request,
            run_context=ContextWrapper(
                context=AstrAgentContext(context=env.context, event=event, _subagents=env.service, agent_session=env.root.agent_session)
            ),
            tool_executor=FunctionToolExecutor(),
            agent_hooks=MainAgentHooks(prepared.request),
            streaming=False,
        )
        return MainAgentBuildResult(runner, prepared.request, env.provider)

    env.context.conversation_manager.update_conversation.side_effect = save
    monkeypatch.setattr(builder, "build_main_agent", build)
    monkeypatch.setattr(settlement.Metric, "upload", AsyncMock())
    scheduler = PipelineScheduler(
        PipelineContext(
            config,
            SimpleNamespace(context=env.context),
            "test",
            agent_runtimes=env.runtimes,
        )
    )
    await scheduler.initialize()
    bus = EventBus(
        env.context.get_event_queue(),
        {"test": scheduler},
        SimpleNamespace(get_conf_info=lambda _: {"id": "test"}),
    )
    dispatcher = asyncio.create_task(bus.dispatch())
    try:
        agent = await env.service.spawn(
            env.root, [{"type": "plain", "text": "Completed child"}], runtime="memory"
        )
        await env.service._workers[agent["agent_id"]]

        await asyncio.wait_for(committed.wait(), 3)
        await asyncio.gather(*list(bus._pending_tasks))
        assert env.provider.text_chat.await_count == 1
        assert (
            env.store.get(agent["agent_id"], env.scope).current.delivery == "committed"
        )
        assert "Completed child" in env.conversation.history
        env.context.send_message.assert_awaited_once()
    finally:
        dispatcher.cancel()
        for task in list(bus._pending_tasks):
            task.cancel()
        await asyncio.gather(
            dispatcher, *list(bus._pending_tasks), return_exceptions=True
        )
