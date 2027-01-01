import asyncio
import base64
import contextlib
import copy
import json
import sys
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from mcp.types import CallToolResult, TextContent
from PIL import Image as PILImage

from astrbot.core.agent.tool import FunctionTool, ToolSet
from astrbot.core.astr_agent_runtime.subagents.store import AgentState
from astrbot.core.astr_agent_runtime.tools.subagent import WaitAgentTool
from astrbot.core.message.components import Image
from astrbot.core.provider.entities import LLMResponse, TokenUsage


async def _wait_all(service, context, agent_id: str) -> dict:
    while (worker := service._workers.get(agent_id)) is not None:
        await worker
    result = await service.wait(context, [agent_id], 0, "all")
    assert not result["timed_out"], f"subagent {agent_id} did not finish: {result}"
    return result


async def _wait_for_event(event: asyncio.Event, worker: asyncio.Task | None) -> None:
    if event.is_set():
        return
    if worker is None or worker.done():
        raise AssertionError("subagent worker exited before reaching checkpoint")
    event_task = asyncio.create_task(event.wait())
    done, _ = await asyncio.wait(
        {event_task, worker}, return_when=asyncio.FIRST_COMPLETED
    )
    if event_task not in done:
        event_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await event_task
        raise AssertionError("subagent worker exited before reaching checkpoint")


@pytest.mark.asyncio
async def test_background_tool_result_belongs_only_to_the_woken_turn(environment):
    """A native child must not consume the parent’s background result.

    Args:
        environment: Native runtime with a recording model and conversation store.
    """
    env = environment
    env.event.source = "background_task"
    env.event.source_id = "parent-task"
    env.event.tool_result = (
        "lookup",
        CallToolResult(content=[TextContent(type="text", text="parent-only-result")]),
    )
    child = await env.service.spawn(
        env.root, [{"type": "plain", "text": "Private input"}]
    )
    result = await _wait_all(env.service, env.root, child["agent_id"])
    assert result["agents"][0]["state"] == "completed"
    stored = await env.db.conversation_store.read(child["conversation_id"])
    contexts = env.provider.text_chat.await_args_list[0].kwargs["contexts"]
    for messages in (contexts, stored.messages):
        assert "Private input" in str(messages)
        assert "parent-only-result" not in str(messages)


@pytest.mark.asyncio
async def test_native_followup_preserves_internal_turn_boundaries_after_restore(
    environment,
):
    """Reloading delegated history must not promote an internal notice to a turn."""
    env = environment
    selected = await env.save_agent("worker")
    agent = await env.service.spawn(
        env.root, [{"type": "plain", "text": "Initial"}], config_id=selected.config_id
    )
    await _wait_all(env.service, env.root, agent["agent_id"])
    record = env.store.get(agent["agent_id"], env.scope)
    session = await env.native.open_session(
        session_id=record.conversation_id,
        options={"profile": "subagent"},
    )
    history = [
        {"role": "user", "content": "Original request"},
        {"role": "user", "content": "Internal notice", "_turn_continuation": True},
        {"role": "assistant", "content": "Done"},
    ]
    await session._commit_history(history, None)
    await session.close()

    await env.service.send(
        env.root, record.agent_id, [{"type": "plain", "text": "Continue"}]
    )
    result = await _wait_all(env.service, env.root, record.agent_id)
    assert result["agents"][0]["state"] == "completed"
    restored = await env.native.open_session(
        session_id=record.conversation_id,
        options={"profile": "subagent"},
    )
    saved = await restored.history()
    assert saved[: len(history)] == history
    assert len(saved) == len(history) + 2


@pytest.mark.asyncio
async def test_native_followup_counts_new_input_beyond_reported_usage(environment):
    env = environment
    env.provider.provider_config["max_context_tokens"] = 10_000
    env.provider.text_chat.return_value.usage = TokenUsage(input_other=8_200)
    agent = await env.service.spawn(env.root, [{"type": "plain", "text": "Initial"}])
    agent_id = agent["agent_id"]
    await _wait_all(env.service, env.root, agent_id)

    await env.service.send(env.root, agent_id, [{"type": "plain", "text": "Continue"}])
    await _wait_all(env.service, env.root, agent_id)
    contexts = env.provider.text_chat.await_args.kwargs["contexts"]
    assert "Our previous history conversation summary" in str(contexts)
    assert contexts[-1]["content"] == "Continue"


@pytest.mark.asyncio
async def test_native_subagent_journal_is_scoped_to_umo(environment):
    """Allow delegated restores within the UMO and keep them out of main listings."""
    from astrbot.core.astr_agent_runtime.subagents.native import open_native_child

    env = environment
    store = env.db.conversation_store
    main = await store.create(umo=env.scope.umo, platform_id="test")
    agent = await env.service.spawn(
        env.root, [{"type": "plain", "text": "Private input"}]
    )
    result = await _wait_all(env.service, env.root, agent["agent_id"])
    assert result["agents"][0]["state"] == "completed"
    cid = agent["conversation_id"]

    assert await env.db.get_conversation_by_id(cid) is None
    assert [e async for e in store.iter_events(cid, main_umo=env.scope.umo)] == []
    assert [
        conv.conversation_id for conv in await env.db.get_conversations(env.scope.umo)
    ] == [main.conversation_id]
    snapshot = await store.read(cid)
    assert "Private input" in str(snapshot.messages)
    assert any(section.name == "persona" for section in snapshot.prompt.sections)
    assert all(message["role"] != "system" for message in snapshot.messages)
    events = await store.events(cid)
    assert events[0].type == "conversation.created"
    assert "parent_conversation_id" not in events[0].payload
    assert "kind" not in events[0].payload
    assert any(event.type == "message.appended" for event in events)

    # The persisted binding must protect the child before workers are restored.
    env.context.conversation_manager.db = env.db
    env.context.agent.subagents = None
    with pytest.raises(ValueError, match="missing or belongs to another UMO"):
        await env.context.agent.open_chat_session(
            env.scope.umo, "astrbot", session_id=cid
        )
    env.context.agent.subagents = env.service
    session = await env.native.open_session(
        session_id=cid, options={"profile": "subagent"}
    )
    other = replace(
        env.service._caller(env.root),
        scope=replace(env.scope, umo="test:FriendMessage:bob"),
    )
    with pytest.raises(ValueError, match="another UMO"):
        await open_native_child(env.service, other, session_id=cid)
    await session.close()
    with pytest.raises(ValueError, match="another UMO"):
        await open_native_child(env.service, other, session_id=cid)
    profile = env.context.get_config()
    profile["agent"]["config"]["persona"] = {
        "system_prompt": "Updated parent instructions"
    }
    env.context.get_config = lambda **kwargs: profile
    await env.service.send(
        env.root, agent["agent_id"], [{"type": "plain", "text": "After reopening"}]
    )
    result = await _wait_all(env.service, env.root, agent["agent_id"])
    assert result["agents"][0]["state"] == "completed"
    contexts = str(env.provider.text_chat.call_args.kwargs["contexts"])
    assert "Private input" in contexts
    assert "Updated parent instructions" in contexts


@pytest.mark.asyncio
async def test_native_runtime_owns_computer_initialization_and_shutdown(
    environment, monkeypatch
):
    from astrbot.core.astr_agent_runtime import runtime as native_runtime
    from astrbot.core.astr_agent_runtime.computer import computer_client

    env = environment
    order = []
    setup = MagicMock(side_effect=lambda: order.append("setup"))
    monkeypatch.setitem(
        sys.modules,
        "astrbot.core.astr_agent_runtime.computer.process_sandbox.windows_setup",
        SimpleNamespace(initialize_windows_sandbox=setup),
    )
    monkeypatch.setattr(native_runtime, "sys", SimpleNamespace(platform="win32"))
    env.context.astrbot_config_mgr = SimpleNamespace(
        confs={"default": {"provider_settings": {"computer_use_runtime": "local"}}}
    )
    env.native._sessions[("main", "test")] = SimpleNamespace(
        close=AsyncMock(side_effect=lambda: order.append("session"))
    )
    shutdown = AsyncMock(side_effect=lambda: order.append("computer"))
    monkeypatch.setattr(computer_client, "shutdown_local_booter", shutdown)
    await env.native.initialize()
    await env.native.close()
    assert order == ["setup", "session", "computer"]


@pytest.mark.asyncio
async def test_native_explicit_images_and_files_are_ordered_and_private(
    environment, tmp_path, monkeypatch
):
    env = environment
    PILImage.new("RGB", (4, 4), "blue").save(tmp_path / "chart.png")
    env.event.message_obj.message.append(Image(file="file:///parent-only.png"))
    env.wrapper.messages.append({"role": "user", "content": "Main secret"})
    monkeypatch.setattr(
        "astrbot.core.astr_agent_runtime.tools.message_tools.is_local_runtime",
        lambda _: True,
    )
    monkeypatch.setattr(
        "astrbot.core.astr_agent_runtime.tools.message_tools.workspace_root_for_context",
        AsyncMock(return_value=tmp_path),
    )
    messages = [
        {"type": "plain", "text": "Analyze"},
        {"type": "image", "path": "chart.png"},
        {"type": "plain", "text": "Consult"},
        {"type": "file", "path": "report  final.pdf"},
    ]
    result = await env.service.spawn(env.root, messages)
    agent = env.store.get(result["agent_id"], env.scope)
    messages[0]["text"] = "Changed"
    await _wait_all(env.service, env.root, agent.agent_id)
    history = await (
        await env.native.open_session(
            session_id=agent.conversation_id,
            options={"profile": "subagent"},
        )
    ).history()
    content = next(
        message["content"] for message in history if message["role"] == "user"
    )
    assert [part["type"] for part in content] == ["text", "image_url", "text", "text"]
    assert content[0]["text"] == "Analyze"
    assert content[1]["image_url"]["url"].startswith("data:image/png;base64,")
    assert content[-1]["text"] == "[file] report  final.pdf"
    assert "parent-only" not in str(history)
    assert "Main secret" not in str(history)
    other = await env.service.spawn(
        env.root, [{"type": "plain", "text": "Independent"}]
    )
    await _wait_all(env.service, env.root, other["agent_id"])
    other_record = env.store.get(other["agent_id"], env.scope)
    assert other_record.conversation_id != agent.conversation_id
    assert "Analyze" not in str(
        await (
            await env.native.open_session(
                session_id=other_record.conversation_id,
                options={"profile": "subagent"},
            )
        ).history()
    )


@pytest.mark.asyncio
async def test_native_image_url_rejects_local_paths_and_file_uris(
    environment, tmp_path
):
    """Explicit image url inputs must not bypass workspace path authorization."""
    env = environment
    secret = tmp_path / "secret.png"
    PILImage.new("RGB", (4, 4), "red").save(secret)
    b64 = base64.b64encode(secret.read_bytes()).decode()

    for bad_url in (
        str(secret),
        secret.as_uri(),
        "file://fileserver/share/secret.png",
        "http:///etc/passwd",
        "https://bad host/image.png",
    ):
        agent = await env.service.spawn(env.root, [{"type": "image", "url": bad_url}])
        result = await _wait_all(env.service, env.root, agent["agent_id"])
        assert result["agents"][0]["state"] == "failed"
    assert env.provider.text_chat.await_count == 0

    for good_url in (f"DATA:image/png;base64,{b64}", f"BASE64://{b64}"):
        agent = await env.service.spawn(env.root, [{"type": "image", "url": good_url}])
        result = await _wait_all(env.service, env.root, agent["agent_id"])
        assert result["agents"][0]["state"] == "completed"
        prompt = env.provider.text_chat.await_args.kwargs["contexts"][-1]["content"]
        assert prompt[0]["image_url"]["url"].startswith("data:image/png;base64,")


@pytest.mark.asyncio
async def test_native_running_followup_is_text_and_does_not_create_another_prompt(
    environment,
):
    env = environment
    started, release = asyncio.Event(), asyncio.Event()

    class BlockingTool(FunctionTool):
        async def call(self, context):
            started.set()
            await release.wait()
            return "Finished tool"

    tool = BlockingTool(name="blocking", description="Block", parameters={})
    env.manager.func_list.append(tool)
    env.root.delegable_tools = ToolSet([tool])
    env.provider.text_chat.side_effect = [
        LLMResponse(
            role="assistant",
            tools_call_name=["blocking"],
            tools_call_ids=["one"],
            tools_call_args=[{}],
        ),
        LLMResponse(role="assistant", completion_text="Done"),
    ]
    agent = await env.service.spawn(env.root, [{"type": "plain", "text": "Initial"}])
    await _wait_for_event(started, env.service._workers.get(agent["agent_id"]))
    await env.service.send(
        env.root,
        agent["agent_id"],
        [{"type": "plain", "text": "Compare"}],
    )
    record = env.store.get(agent["agent_id"], env.scope)
    assert len(record.turns) == 2
    task = env.service._workers[record.agent_id]
    release.set()
    await task
    assert len(record.turns) == 1
    assert record.current.state == AgentState.COMPLETED
    assert env.provider.text_chat.await_count == 2
    history = json.dumps(
        await (
            await env.native.open_session(
                session_id=record.conversation_id,
                options={"profile": "subagent"},
            )
        ).history()
    )
    assert "Compare" in history


@pytest.mark.asyncio
async def test_native_queued_image_keeps_its_label_and_precedes_later_text(
    environment, tmp_path, monkeypatch
):
    from astrbot.core.utils.active_event_registry import active_event_registry

    env = environment
    images = []
    for color in ("blue", "red"):
        path = tmp_path / f"{color}.png"
        PILImage.new("RGB", (4, 4), color).save(path)
        images.append(
            "data:image/png;base64," + base64.b64encode(path.read_bytes()).decode()
        )
    red_path = tmp_path / "red.png"
    monkeypatch.setattr(
        "astrbot.core.astr_agent_runtime.tools.message_tools.get_astrbot_temp_path",
        lambda: str(tmp_path),
    )
    started, release = asyncio.Event(), asyncio.Event()
    calls = []

    async def respond(**kwargs):
        calls.append(kwargs)
        if len(calls) == 1:
            started.set()
            await release.wait()
        return LLMResponse(role="assistant", completion_text="Done")

    env.provider.text_chat.side_effect = respond
    agent = await env.service.spawn(env.root, [{"type": "image", "url": images[0]}])
    await _wait_for_event(started, env.service._workers.get(agent["agent_id"]))
    followup_event = copy.copy(env.event)
    followup_event._extras = {}
    followup_event._temporary_local_files = []
    followup_event.track_temporary_local_file(str(red_path))
    await env.service.send(
        replace(env.root, event=followup_event),
        agent["agent_id"],
        [
            {"type": "image", "path": str(red_path), "text": "Updated chart"},
            {"type": "plain", "text": "Compare"},
        ],
    )
    active_event_registry.cleanup_or_defer_temp_files(followup_event)
    assert red_path.exists()
    await env.service.send(
        env.root, agent["agent_id"], [{"type": "plain", "text": "Summarize"}]
    )
    task = env.service._workers[agent["agent_id"]]
    release.set()
    await task
    assert len(calls) == 3
    prompts = [m["content"] for m in calls[1]["contexts"] if m["role"] == "user"]
    assert len(prompts) == 2
    assert prompts[0][0]["image_url"]["url"] == images[0]
    assert prompts[1][0]["text"] == "Updated chart"
    assert prompts[1][1]["image_url"]["url"] == images[1]
    assert prompts[1][2]["text"] == "Compare"
    assert calls[2]["contexts"][-1]["content"] == "Summarize"
    assert not red_path.exists()
    record = env.store.get(agent["agent_id"], env.scope)
    assert len(record.turns) == 3
    assert all(turn.state == AgentState.COMPLETED for turn in record.turns)


@pytest.mark.asyncio
async def test_native_missing_followup_image_preserves_text_and_warns(
    environment, tmp_path
):
    env = environment
    agent = await env.service.spawn(env.root, [{"type": "plain", "text": "Initial"}])
    agent_id = agent["agent_id"]
    await _wait_all(env.service, env.root, agent_id)
    await env.service.send(
        env.root,
        agent_id,
        [
            {"type": "image", "path": str(tmp_path / "missing.png")},
            {"type": "plain", "text": "Compare"},
        ],
    )
    await _wait_all(env.service, env.root, agent_id)
    result = await env.service.result(env.root, agent_id)
    assert result["state"] == "completed"
    assert "1 of 1 follow-up images could not be loaded" in result["result"]
    prompt = env.provider.text_chat.call_args.kwargs["contexts"][-1]["content"]
    assert prompt[-1]["text"] == "Compare"


@pytest.mark.asyncio
async def test_native_running_agent_reports_completed_steps(environment):
    env = environment
    started = asyncio.Event()
    release = asyncio.Event()

    class BlockingTool(FunctionTool):
        async def call(self, context):
            started.set()
            await release.wait()
            return "Tool done"

    tool = BlockingTool(name="blocking", description="Block", parameters={})
    env.manager.func_list.append(tool)
    env.root.delegable_tools = ToolSet([tool])
    env.provider.text_chat.side_effect = [
        LLMResponse(
            role="assistant",
            tools_call_name=["blocking"],
            tools_call_ids=["in-flight"],
            tools_call_args=[{}],
        ),
        LLMResponse(role="assistant", completion_text="Done"),
    ]
    agent = await env.service.spawn(env.root, [{"type": "plain", "text": "Initial"}])
    try:
        await _wait_for_event(started, env.service._workers.get(agent["agent_id"]))
        for _ in range(100):
            waiting = json.loads(
                await WaitAgentTool().call(
                    env.wrapper, [agent["agent_id"]], timeout_ms=0
                )
            )
            if waiting["agents"][0]["completed_steps"]:
                break
            await asyncio.sleep(0.01)
        assert waiting["timed_out"]
        assert waiting["agents"][0]["state"] == "running"
        assert waiting["agents"][0]["completed_steps"] == 1
    finally:
        release.set()
    result = await _wait_all(env.service, env.root, agent["agent_id"])
    assert result["agents"][0]["result"] == "Done"


@pytest.mark.asyncio
async def test_native_cancel_keeps_only_complete_steps_and_resumes_without_replaying_tool(
    environment,
):
    env = environment
    started = asyncio.Event()

    class BlockingTool(FunctionTool):
        async def call(self, context):
            started.set()
            await asyncio.Event().wait()

    tool = BlockingTool(name="blocking", description="Block", parameters={})
    env.manager.func_list.append(tool)
    env.root.delegable_tools = ToolSet([tool])
    env.provider.text_chat.side_effect = [
        LLMResponse(
            role="assistant",
            tools_call_name=["blocking"],
            tools_call_ids=["in-flight"],
            tools_call_args=[{}],
        ),
        LLMResponse(role="assistant", completion_text="Resumed"),
    ]
    agent = await env.service.spawn(env.root, [{"type": "plain", "text": "Initial"}])
    await _wait_for_event(started, env.service._workers.get(agent["agent_id"]))
    await env.service.cancel(env.root, agent["agent_id"])
    record = env.store.get(agent["agent_id"], env.scope)
    assert "in-flight" not in str(
        await (
            await env.native.open_session(
                session_id=record.conversation_id,
                options={"profile": "subagent"},
            )
        ).history()
    )
    await env.service.send(
        env.root, record.agent_id, [{"type": "plain", "text": "Continue"}]
    )
    result = await _wait_all(env.service, env.root, record.agent_id)
    assert result["agents"][0]["result"] == "Resumed"
    assert "in-flight" not in str(
        env.provider.text_chat.call_args_list[-1].kwargs["contexts"]
    )


@pytest.mark.asyncio
async def test_native_tool_selection_preserves_guards_and_scope_restrictions(
    environment, monkeypatch
):
    from types import SimpleNamespace

    from astrbot.core.provider.func_tool_manager import _PermissionGuardedTool

    env = environment
    tools = [
        FunctionTool(name=name, description=name, parameters={})
        for name in ("allowed", "blocked", "inactive")
    ]
    tools[1].handler_module_path = "plugins.blocked"
    tools[2].active = False
    env.manager.func_list.extend(tools)
    env.event.plugins_name = []
    monkeypatch.setattr(
        "astrbot.core.astr_agent_runtime.subagents.native.star_map",
        {"plugins.blocked": SimpleNamespace(name="blocked", reserved=False)},
    )
    selected = await env.save_agent("expert", tools=None)
    env.root.delegable_tools = ToolSet(tools)
    from astrbot.core.astr_agent_runtime.subagents import native as delegated_session

    create_runner = AsyncMock(wraps=delegated_session.create_native_runner)
    monkeypatch.setattr(delegated_session, "create_native_runner", create_runner)
    agent = await env.service.spawn_configured(
        env.root, [{"type": "plain", "text": "Task"}], config_id=selected.config_id
    )
    await _wait_all(env.service, env.root, agent["agent_id"])
    tools = create_runner.call_args.args[2].func_tool
    assert tools.names() == ["allowed"]
    assert isinstance(tools.get_tool("allowed"), _PermissionGuardedTool)


@pytest.mark.asyncio
async def test_skills_like_delegation_keeps_parent_runtime_tool(
    environment, monkeypatch
):
    from astrbot.core.astr_agent_runtime.main_agent.config import MainAgentBuildConfig
    from astrbot.core.astr_agent_runtime.main_agent.runner import create_native_runner
    from astrbot.core.astr_agent_runtime.subagents import native as delegated_session
    from astrbot.core.astr_agent_runtime.tools.computer_tools.shell import (
        LocalExecuteShellTool,
    )
    from astrbot.core.db.po import Conversation
    from astrbot.core.provider.entities import ProviderRequest

    env = environment
    shell = LocalExecuteShellTool()
    env.root.plugin_tools = ToolSet(
        [FunctionTool(name=shell.name, description="Plugin shell", parameters={})]
    )
    request = ProviderRequest(
        func_tool=ToolSet([shell]),
        conversation=Conversation("test", env.scope.umo, env.scope.conversation_id),
    )
    runner = await create_native_runner(
        env.context,
        env.provider,
        request,
        MainAgentBuildConfig(tool_call_timeout=60, tool_schema_mode="skills_like"),
        env.root,
    )
    assert request.func_tool.get_tool(shell.name) is shell
    assert type(runner._func_tool_for_provider().get_tool(shell.name)) is FunctionTool
    await runner.agent_hooks.on_agent_begin(runner.run_context)

    create_worker_runner = AsyncMock(wraps=delegated_session.create_native_runner)
    monkeypatch.setattr(delegated_session, "create_native_runner", create_worker_runner)
    selected = await env.save_agent("expert", tools=[shell.name])
    assert runner.run_context.context is None
    root = env.service.delivery.callers[env.scope].agent_context
    agent = await env.service.spawn_configured(
        root, [{"type": "plain", "text": "Task"}], config_id=selected.config_id
    )
    await _wait_all(env.service, root, agent["agent_id"])

    worker_tools = create_worker_runner.call_args.args[2].func_tool
    assert worker_tools.get_tool(shell.name) is shell


@pytest.mark.asyncio
@pytest.mark.parametrize("selection", [None, ["hidden"]])
async def test_expert_and_parent_tools_cannot_expand_core_plugin_contributions(
    environment, selection, monkeypatch
):
    env = environment
    hidden = FunctionTool(name="hidden", description="Hidden", parameters={})
    env.manager.func_list.append(hidden)
    env.root.delegable_tools = ToolSet([hidden])
    env.root.plugin_tools = ToolSet()
    selected = await env.save_agent("expert", tools=selection)
    from astrbot.core.astr_agent_runtime.subagents import native as delegated_session

    create_runner = AsyncMock(wraps=delegated_session.create_native_runner)
    monkeypatch.setattr(delegated_session, "create_native_runner", create_runner)
    agent = await env.service.spawn_configured(
        env.root, [{"type": "plain", "text": "Task"}], config_id=selected.config_id
    )
    await _wait_all(env.service, env.root, agent["agent_id"])
    assert create_runner.call_args.args[2].func_tool is None


@pytest.mark.asyncio
async def test_expert_tool_declared_outside_parent_toolset_still_resolves(
    environment, monkeypatch
):
    env = environment
    painter = FunctionTool(name="generate_selfie", description="Selfie", parameters={})
    env.manager.func_list.append(painter)
    env.context.persona_manager.get_persona_v3_by_id.return_value = {
        "prompt": "Painter instructions",
        "tools": [painter.name],
    }
    # The parent persona does not declare this tool, but plugin_tools does.
    env.root.delegable_tools = ToolSet()
    env.root.plugin_tools = ToolSet([painter])
    selected = await env.save_agent("painter", persona_id="painter")
    from astrbot.core.astr_agent_runtime.subagents import native as delegated_session

    create_runner = AsyncMock(wraps=delegated_session.create_native_runner)
    monkeypatch.setattr(delegated_session, "create_native_runner", create_runner)
    agent = await env.service.spawn_configured(
        env.root, [{"type": "plain", "text": "Task"}], config_id=selected.config_id
    )
    await _wait_all(env.service, env.root, agent["agent_id"])
    worker_tools = create_runner.call_args.args[2].func_tool
    assert worker_tools is not None
    assert painter.name in worker_tools.names()


@pytest.mark.asyncio
async def test_expert_tool_disabled_after_parent_snapshot_is_not_exposed(
    environment, monkeypatch
):
    env = environment
    # The parent-side snapshot is still active; the same-named tool in the
    # registry is disabled now.
    snapshot = FunctionTool(name="generate_selfie", description="Selfie", parameters={})
    disabled = FunctionTool(
        name="generate_selfie", description="Selfie", parameters={}, active=False
    )
    env.manager.func_list.append(disabled)
    env.context.persona_manager.get_persona_v3_by_id.return_value = {
        "prompt": "Painter instructions",
        "tools": [snapshot.name],
    }
    env.root.delegable_tools = ToolSet()
    env.root.plugin_tools = ToolSet([snapshot])
    selected = await env.save_agent("painter", persona_id="painter")
    from astrbot.core.astr_agent_runtime.subagents import native as delegated_session

    create_runner = AsyncMock(wraps=delegated_session.create_native_runner)
    monkeypatch.setattr(delegated_session, "create_native_runner", create_runner)
    agent = await env.service.spawn_configured(
        env.root, [{"type": "plain", "text": "Task"}], config_id=selected.config_id
    )
    await _wait_all(env.service, env.root, agent["agent_id"])
    assert create_runner.call_args.args[2].func_tool is None


@pytest.mark.asyncio
async def test_expert_same_name_variant_keeps_parent_selected_tool(
    environment, monkeypatch
):
    env = environment
    parent_tool = FunctionTool(
        name="generate_image", description="Parent", parameters={}
    )
    from astrbot.core.star.star import StarMetadata, star_map

    monkeypatch.setitem(
        star_map,
        "demo_plugin.main",
        StarMetadata(name="demo_plugin", author="demo"),
    )
    variant = FunctionTool(
        name="generate_image",
        description="Registry variant",
        parameters={},
        handler_module_path="demo_plugin.main",
    )
    env.manager.func_list.extend([parent_tool, variant])
    env.context.persona_manager.get_persona_v3_by_id.return_value = {
        "prompt": "Painter instructions",
        "tools": [parent_tool.name],
    }
    # The parent resolved its own instance; the registry snapshot has a
    # same-named variant from another source.
    env.root.delegable_tools = ToolSet([parent_tool])
    env.root.plugin_tools = ToolSet([parent_tool, variant])
    selected = await env.save_agent("painter", persona_id="painter")
    from astrbot.core.astr_agent_runtime.subagents import native as delegated_session

    create_runner = AsyncMock(wraps=delegated_session.create_native_runner)
    monkeypatch.setattr(delegated_session, "create_native_runner", create_runner)
    agent = await env.service.spawn_configured(
        env.root, [{"type": "plain", "text": "Task"}], config_id=selected.config_id
    )
    await _wait_all(env.service, env.root, agent["agent_id"])
    worker_tools = create_runner.call_args.args[2].func_tool
    assert worker_tools is not None
    assert worker_tools.get_tool("generate_image") is parent_tool


@pytest.mark.asyncio
async def test_main_agent_hooks_skip_subagent_and_keep_main_agent_hooks(monkeypatch):
    """Subagent turns skip plugin hooks while clearing their own result; main-agent hooks still fire."""
    from astrbot.core.agent.run_context import ContextWrapper
    from astrbot.core.agent.runtime import AgentSessionRef
    from astrbot.core.astr_agent_runtime.context import AstrAgentContext
    from astrbot.core.astr_agent_runtime.hooks import MainAgentHooks
    from astrbot.core.astr_agent_runtime.subagents.context import SubAgentContext
    from astrbot.core.platform.astr_message_event import AstrMessageEvent
    from astrbot.core.star.context import Context
    from astrbot.core.star.star_handler import EventType

    ctx = MagicMock(spec=Context)
    tool = FunctionTool(name="t", description="", parameters={})
    req = SimpleNamespace(conversation=SimpleNamespace(cid="c1"), func_tool=None)
    mock_call = AsyncMock()
    monkeypatch.setattr(
        "astrbot.core.astr_agent_runtime.hooks.call_event_hook", mock_call
    )

    sub_event = MagicMock(spec=AstrMessageEvent)
    sub_ctx = SubAgentContext(
        context=ctx,
        event=sub_event,
        agent_session=AgentSessionRef("astrbot", "child-1"),
        is_subagent=True,
    )
    sub_run = ContextWrapper(context=sub_ctx)
    sub_hooks = MainAgentHooks(req)
    await sub_hooks.on_agent_begin(sub_run)
    await sub_hooks.on_llm_response(sub_run, SimpleNamespace(reasoning_content="think"))
    await sub_hooks.on_agent_done(sub_run, SimpleNamespace())
    await sub_hooks.on_tool_start(sub_run, tool, {})
    await sub_hooks.on_tool_end(sub_run, tool, {}, None)
    assert mock_call.await_count == 0
    sub_event.set_extra.assert_not_called()
    sub_event.clear_result.assert_called_once()

    main_event = MagicMock(spec=AstrMessageEvent)
    main_ctx = AstrAgentContext(
        context=ctx,
        event=main_event,
        agent_session=AgentSessionRef("astrbot", "main-1"),
    )
    main_run = ContextWrapper(context=main_ctx)
    main_hooks = MainAgentHooks(req)
    await main_hooks.on_agent_begin(main_run)
    await main_hooks.on_llm_response(
        main_run, SimpleNamespace(reasoning_content="think")
    )
    await main_hooks.on_agent_done(main_run, SimpleNamespace())
    await main_hooks.on_tool_start(main_run, tool, {})
    await main_hooks.on_tool_end(main_run, tool, {}, None)
    fired = [call.args[1] for call in mock_call.await_args_list]
    assert fired == [
        EventType.OnAgentBeginEvent,
        EventType.OnLLMResponseEvent,
        EventType.OnAgentDoneEvent,
        EventType.OnUsingLLMToolEvent,
        EventType.OnLLMToolRespondEvent,
    ]
    main_event.set_extra.assert_called_once_with("_llm_reasoning_content", "think")
    main_event.clear_result.assert_called_once()


@pytest.mark.asyncio
async def test_delegated_subagent_isolates_event_result_from_parent(
    environment, monkeypatch
):
    """Delegated workers get a shallow-copied event so clearing tool results cannot touch the parent."""
    from astrbot.core.astr_agent_runtime.subagents import native as delegated_session
    from astrbot.core.message.message_event_result import MessageEventResult

    env = environment
    parent_result = MessageEventResult().message("parent-result")
    env.root.event.set_result(parent_result)

    captured_events = []
    orig_create = delegated_session.create_native_runner

    async def spy_create(*args, **kwargs):
        captured_events.append(args[4].event)
        return await orig_create(*args, **kwargs)

    monkeypatch.setattr(delegated_session, "create_native_runner", spy_create)
    selected = await env.save_agent("worker")
    agent = await env.service.spawn_configured(
        env.root, [{"type": "plain", "text": "Task"}], config_id=selected.config_id
    )
    await _wait_all(env.service, env.root, agent["agent_id"])

    assert len(captured_events) == 1
    assert captured_events[0] is not env.root.event
    assert captured_events[0].get_result() is None
    assert env.root.event.get_result() is parent_result


@pytest.mark.asyncio
async def test_main_agent_hooks_falls_back_to_agent_session_when_conversation_detached(
    monkeypatch,
):
    """Detaching request.conversation in on_llm_request must not break subagent binding."""
    from astrbot.core.agent.run_context import ContextWrapper
    from astrbot.core.agent.runtime import AgentSessionRef
    from astrbot.core.astr_agent_runtime.context import AstrAgentContext
    from astrbot.core.astr_agent_runtime.hooks import MainAgentHooks
    from astrbot.core.astr_agent_runtime.runtime import AstrAgentRuntime
    from astrbot.core.astr_agent_runtime.subagents.context import SubAgentContext
    from astrbot.core.astr_agent_runtime.subagents.service import SubAgentService
    from astrbot.core.platform.astr_message_event import AstrMessageEvent
    from astrbot.core.star.context import Context

    event = MagicMock(spec=AstrMessageEvent)
    event.unified_msg_origin = "aiocqhttp:FriendMessage:12345"

    ctx = MagicMock(spec=Context)
    ctx.get_config.return_value = {
        "agent": {"config": {"subagents": {"enabled": True}}}
    }

    service = MagicMock(spec=SubAgentService)
    service.delivery = SimpleNamespace(callers={})

    runtime = MagicMock(spec=AstrAgentRuntime)
    runtime.subagents = service

    agent_ctx = AstrAgentContext(
        context=ctx,
        event=event,
        agent_session=AgentSessionRef("astrbot", "main-conv-detached"),
        _runtime=runtime,
    )
    run_context = ContextWrapper(context=agent_ctx)
    tool = FunctionTool(name="generate_selfie", description="selfie", parameters={})
    request = SimpleNamespace(conversation=None, func_tool=ToolSet([tool]))

    monkeypatch.setattr(
        "astrbot.core.astr_agent_runtime.hooks.call_event_hook", AsyncMock()
    )
    await MainAgentHooks(request).on_agent_begin(run_context)

    assert isinstance(run_context.context, SubAgentContext)
    assert run_context.context.subagent_scope is not None
    assert run_context.context.subagent_scope.conversation_id == "main-conv-detached"
    assert run_context.context.subagent_scope.umo == "aiocqhttp:FriendMessage:12345"
    assert run_context.context.delegable_tools.get_tool("generate_selfie") is tool
    assert run_context.context.subagent_scope in service.delivery.callers
