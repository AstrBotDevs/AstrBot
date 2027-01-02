"""Exercise MCP task ownership and delivery through the registered tool and chat command."""

import asyncio
import json
from functools import partial
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
import pytest_asyncio

from astrbot.builtin_stars.builtin_commands.commands import MCPTaskCommand
from astrbot.core.agent.mcp_task_http import TASKS
from astrbot.core.agent.run_context import ContextWrapper
from astrbot.core.i18n import translate
from astrbot.core.platform.astr_message_event import AstrMessageEvent
from astrbot.core.platform.astrbot_message import AstrBotMessage, MessageMember
from astrbot.core.platform.message_type import MessageType
from astrbot.core.platform.platform_metadata import PlatformMetadata
from astrbot.core.provider.func_tool_manager import FunctionToolManager


def _event(args="", user="alice", room="one"):
    message = AstrBotMessage()
    message.type = MessageType.GROUP_MESSAGE
    message.sender = MessageMember(user_id=user)
    message.message = []
    return AstrMessageEvent(
        f"mcptask {args}", message, PlatformMetadata("test", "Test", "bot"), room
    )


@pytest_asyncio.fixture
async def job(monkeypatch):
    state = {"taskId": "remote-secret", "status": "working", "pollIntervalMs": 60000}
    calls = []
    messages = asyncio.Queue()

    def handle(request):
        rpc = json.loads(request.content)
        method, params = rpc["method"], rpc["params"]
        result = {"resultType": "complete"}
        if method == "server/discover":
            result["capabilities"] = {"tools": {}, "extensions": {TASKS: {}}}
        elif method == "tools/list":
            result["tools"] = [{"name": "job", "inputSchema": {"type": "object"}}]
        elif method == "tools/call":
            result.update(state, resultType="task")
        else:
            calls.append((method, params))
            assert params["taskId"] == state["taskId"]
            if method == "tasks/get":
                if state.get("discarded"):
                    return httpx.Response(
                        400,
                        json={
                            "jsonrpc": "2.0",
                            "id": rpc["id"],
                            "error": {
                                "code": -32602,
                                "message": "unknown remote-secret",
                            },
                        },
                    )
                result.update(state)
            elif method == "tasks/cancel":
                state["status"] = "cancelled"
            elif method == "tasks/update":
                drop = state.pop("drop", None)
                if drop == "request":
                    raise httpx.ReadTimeout("Server did not receive input")
                state.update(
                    status="completed",
                    result={"content": [{"type": "text", "text": "private answer"}]},
                )
                state.pop("inputRequests")
                if drop == "reply":
                    raise httpx.ReadTimeout(
                        "Reply lost after the server accepted input"
                    )
            else:
                pytest.fail(f"Unexpected RPC: {method}")
        return httpx.Response(
            200, json={"jsonrpc": "2.0", "id": rpc["id"], "result": result}
        )

    async def deliver(origin, message):
        messages.put_nowait((origin, message.get_plain_text()))
        return True

    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        partial(httpx.AsyncClient, transport=httpx.MockTransport(handle)),
    )
    manager = FunctionToolManager()
    await manager.enable_mcp_server("tasks", {"url": "https://example.org/mcp"})
    tool = manager.get_func("mcp__tasks__job")
    config = {}
    host = SimpleNamespace(
        get_llm_tool_manager=lambda: manager,
        get_config=lambda umo: config,
        get_locale=AsyncMock(return_value="zh-CN"),
        send_message=deliver,
    )
    command = MCPTaskCommand(host)

    async def submit(role="member", tool=tool):
        event = _event()
        event.role = role
        ctx = ContextWrapper(context=SimpleNamespace(event=event, context=host))
        result = await tool.call(ctx)
        receipt = result.content[0].text
        assert not result.isError and state["taskId"] not in receipt
        return receipt.split("/mcptask get ")[1].split()[0]

    async def run(args="", role="member", **identity):
        event = _event(args, **identity)
        event.role = role
        # GreedyStr normalizes whitespace, even inside JSON string values.
        await command.mcptask(event, " ".join(args.split()))
        return event.get_result().get_plain_text()

    try:
        yield SimpleNamespace(
            state=state,
            host=host,
            calls=calls,
            messages=messages,
            manager=manager,
            config=config,
            tool=tool,
            submit=submit,
            run=run,
        )
    finally:
        await manager.disable_mcp_server()


@pytest.mark.asyncio
async def test_only_owner_can_answer_pending_input_and_receive_result_once(job):
    job.state["pollIntervalMs"] = 100
    handle = await job.submit()
    job.state.update(
        status="input_required",
        inputRequests={
            "req1": {"method": "elicitation/create", "params": {"mode": "form"}}
        },
    )
    origin, prompt = await asyncio.wait_for(job.messages.get(), 5)
    assert origin == _event().unified_msg_origin
    assert handle in prompt and "req1" in prompt
    responses = {"req1": {"action": "accept", "content": {"name": "Li  Lei"}}}
    update = f"update {handle} {json.dumps(responses)}"
    await job.run(f"update {handle} []")
    unknown = f'update {handle} {{"other": {{"action": "decline"}}}}'
    assert await job.run(unknown) == translate("mcptask_invalid_input")
    for identity in ({"user": "bob"}, {"room": "two"}):
        assert await job.run(update, **identity) == translate("mcptask_unavailable")
    assert all(method == "tasks/get" for method, _ in job.calls)
    await asyncio.gather(job.run(update), job.run(update))
    assert [p["inputResponses"] for m, p in job.calls if m == "tasks/update"] == [
        responses
    ]

    origin, answer = await asyncio.wait_for(job.messages.get(), 5)
    assert origin == _event().unified_msg_origin
    assert "private answer" in answer and job.state["taskId"] not in answer
    count = len(job.calls)
    for _ in range(2):
        assert await job.run(f"get {handle}") == answer
    job.tool.active = False
    assert await job.run(f"get {handle}") == translate("mcptask_unavailable")
    assert len(job.calls) == count and job.messages.empty()


@pytest.mark.asyncio
async def test_ownership_and_current_tool_access_guard_reads_and_cancellation(job):
    handle = await job.submit()
    assert handle in await job.run()
    for identity in ({"user": "bob"}, {"room": "two"}):
        assert handle not in await job.run("list", **identity)
        for action in ("get", "cancel"):
            assert await job.run(f"{action} {handle}", **identity) == translate(
                "mcptask_unavailable"
            )
    assert not job.calls
    await asyncio.gather(job.run(f"cancel {handle}"), job.run(f"cancel {handle}"))
    assert "cancelled" in await job.run(f"get {handle}")
    await job.run(f"cancel {handle}")
    assert [method for method, _ in job.calls] == ["tasks/cancel", "tasks/get"]


@pytest.mark.asyncio
async def test_disconnect_stops_outstanding_poll_and_forgets_handle(job):
    handle = await job.submit()
    client = job.manager.mcp_client_dict["tasks"]
    worker = client.tasks.entries[handle].worker
    assert not worker.done()
    await job.manager.disable_mcp_server("tasks")
    assert worker.done() and not client.tasks.entries
    assert handle not in await job.run()
    assert not job.calls and job.messages.empty()


@pytest.mark.asyncio
async def test_expired_task_cannot_be_polled_or_cancelled(job):
    job.state["ttlMs"] = 10
    handle = await job.submit()
    worker = job.tool.mcp_client.tasks.entries[handle].worker
    await asyncio.wait_for(worker, 2)
    assert handle not in await job.run()
    assert await job.run(f"cancel {handle}") == translate("mcptask_unavailable")
    assert not job.calls and job.messages.empty()


@pytest.mark.asyncio
async def test_revoked_admin_cannot_reuse_an_earlier_role(job, monkeypatch):
    monkeypatch.setattr(job.manager, "_default_permission", lambda name: "admin")
    job.config["admins_id"] = ["alice"]
    handle = await job.submit(role="admin")
    assert handle in await job.run(role="admin")
    job.config["admins_id"].clear()
    assert await job.run(f"cancel {handle}", role="admin") == translate(
        "mcptask_unavailable"
    )
    assert not job.calls


@pytest.mark.asyncio
async def test_answered_form_is_ignored_while_server_catches_up(job):
    handle = await job.submit()
    pending = {"req1": {"method": "elicitation/create", "params": {"mode": "form"}}}
    update = f'update {handle} {{"req1": {{"action": "decline"}}}}'
    for _ in range(2):
        job.state.update(status="input_required", inputRequests=pending)
        await job.run(f"get {handle}")
        await job.run(update)
    assert [m for m, _ in job.calls].count("tasks/update") == 1


@pytest.mark.asyncio
async def test_server_discard_stops_queries_without_exposing_remote_id(job):
    handle = await job.submit()
    job.state["discarded"] = True
    result = await job.run(f"get {handle}")
    assert "failed" in result and job.state["taskId"] not in result
    assert await job.run(f"get {handle}") == result
    assert len(job.calls) == 1


@pytest.mark.asyncio
async def test_profile_selection_is_checked_even_without_a_profile_aware_registry(job):
    handle = await job.submit()
    job.config["mcp"] = {"mode": "selected", "servers": ["tasks"]}
    assert handle in await job.run(f"get {handle}")
    for selection in (
        {"mode": "selected", "servers": ["other"]},
        {"mode": "disabled"},
        {"mode": "selected", "servers": "tasks"},
    ):
        job.config["mcp"] = selection
        assert await job.run(f"cancel {handle}") == translate("mcptask_unavailable")
    job.config["mcp"] = {"mode": "inherit"}
    assert handle in await job.run()
    assert [m for m, _ in job.calls] == ["tasks/get"]


@pytest.mark.asyncio
async def test_failed_delivery_retries_prompt_and_cached_result(job):
    sent = job.host.send_message
    attempts = []

    async def flaky(origin, message):
        attempts.append(message.get_plain_text())
        if len(attempts) == 1:
            return False
        if len(attempts) == 3:
            raise RuntimeError("Adapter unavailable")
        return await sent(origin, message)

    job.host.send_message = flaky
    job.state["pollIntervalMs"] = 100
    handle = await job.submit()
    job.state.update(
        status="input_required",
        inputRequests={
            "req": {"method": "elicitation/create", "params": {"mode": "form"}}
        },
    )
    _, prompt = await asyncio.wait_for(job.messages.get(), 5)
    assert "req" in prompt
    await job.run(f'update {handle} {{"req": {{"action": "decline"}}}}')
    _, result = await asyncio.wait_for(job.messages.get(), 5)
    assert "private answer" in result
    assert attempts == [prompt, prompt, result, result]
    methods = [m for m, _ in job.calls]
    assert methods[methods.index("tasks/update") :] == ["tasks/update", "tasks/get"]


@pytest.mark.asyncio
@pytest.mark.parametrize("drop", ["request", "reply"])
async def test_uncertain_update_requires_fresh_status_before_resubmission(job, drop):
    handle = await job.submit()
    job.state.update(
        status="input_required",
        drop=drop,
        inputRequests={
            "req": {"method": "elicitation/create", "params": {"mode": "form"}}
        },
    )
    await job.run(f"get {handle}")
    update = f'update {handle} {{"req": {{"action": "decline"}}}}'
    for _ in range(2):
        assert await job.run(update) == translate("mcptask_check_update", handle=handle)
    status = await job.run(f"get {handle}")
    assert [m for m, _ in job.calls] == ["tasks/get", "tasks/update", "tasks/get"]
    if drop == "request":
        assert "input_required" in status
        assert await job.run(update) == translate("mcptask_updated")
        status = await job.run(f"get {handle}")
    assert "private answer" in status


@pytest.mark.asyncio
async def test_handles_do_not_collide_across_servers(job, monkeypatch):
    await job.manager.enable_mcp_server("second", {"url": "https://example.org/other"})
    second = job.manager.get_func("mcp__second__job")
    handles = iter(["aaa", "aaa", "bbb"])
    monkeypatch.setattr(
        "astrbot.core.agent.mcp_tasks.secrets.token_hex", lambda n: next(handles)
    )
    first_handle = await job.submit()
    other_handle = await job.submit(tool=second)
    assert first_handle != other_handle
    assert second.name in await job.run(f"get {other_handle}")
    assert job.tool.name in await job.run(f"get {first_handle}")
