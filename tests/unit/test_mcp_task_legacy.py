import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import mcp
import pytest
from mcp.shared.memory import create_client_server_memory_streams
from mcp.shared.message import SessionMessage

from astrbot.core.agent.mcp_client import MCPClient, MCPTool
from astrbot.core.agent.mcp_tasks import manage_tasks
from astrbot.core.provider.func_tool_manager import FunctionToolManager
from astrbot.core.resource_settings import resolve_tools


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["get", "tool_error", "cancel", "unsupported"])
async def test_legacy_task_requests_preserve_params_and_cache_terminal_status(case):
    """Inspect serialized SDK requests to catch silently dropped task parameters."""
    client = MCPClient()
    event = SimpleNamespace(
        unified_msg_origin="test:room", get_sender_id=lambda: "alice"
    )
    manager = SimpleNamespace(
        mcp_client_dict={"demo": client},
        _check_tool_permission=AsyncMock(return_value=None),
    )
    host = SimpleNamespace(
        get_config=lambda umo: {}, get_llm_tool_manager=lambda: manager
    )
    context = SimpleNamespace(
        context=SimpleNamespace(event=event, context=host), tool_call_timeout=3
    )
    remote = {"taskId": "remote-123"}
    calls = []
    results = {
        "initialize": {
            "protocolVersion": mcp.types.LATEST_PROTOCOL_VERSION,
            "serverInfo": {"name": "demo", "version": "1"},
            "capabilities": {
                "tools": {},
                "tasks": {"requests": {"tools": {"call": {}}}, "cancel": {}},
            },
        },
        "tools/list": {
            "tools": [
                {"name": "echo", "inputSchema": {}},
                {
                    "name": "job",
                    "inputSchema": {},
                    "execution": {"taskSupport": "required"},
                },
            ]
        },
        "echo": {"content": [{"type": "text", "text": "sync"}]},
        "job": {"task": {**remote, "status": "working", "pollInterval": 60000}},
        "tasks/get": {**remote, "status": "completed"},
        "tasks/result": {"content": [{"type": "text", "text": "analysis ready"}]},
        "tasks/cancel": {**remote, "status": "cancelled"},
    }

    if case == "tool_error":
        results["tasks/get"]["status"] = "failed"
        results["tasks/result"] = {
            "isError": True,
            "content": [
                {"type": "image", "data": "cHJpdmF0ZQ==", "mimeType": "image/png"},
                {"type": "text", "text": "document is encrypted"},
            ],
            "_meta": {"io.modelcontextprotocol/related-task": remote},
        }
    elif case == "unsupported":
        del results["initialize"]["capabilities"]["tasks"]

    async def serve(reader, writer):
        async for message in reader:
            request = message.message.root
            method = request.method
            if method == "notifications/initialized":
                continue
            if method not in ("initialize", "tools/list"):
                calls.append((method, request.params))
            result = results[
                request.params["name"] if method == "tools/call" else method
            ]
            response = mcp.types.JSONRPCResponse(
                jsonrpc="2.0", id=request.id, result=result
            )
            await writer.send(SessionMessage(mcp.types.JSONRPCMessage(response)))

    async with (
        asyncio.timeout(5),
        create_client_server_memory_streams() as (streams, peer),
        asyncio.TaskGroup() as group,
        mcp.ClientSession(*streams) as session,
    ):
        server = group.create_task(serve(*peer))
        client.session = session
        try:
            await session.initialize()
            await client.list_tools_and_save()
            echo, job = (MCPTool(tool, client, "demo") for tool in client.tools)
            manager.get_func = {job.name: job}.get
            registry = FunctionToolManager()
            registry.func_list = [echo, job]
            # A saved "enabled" preference cannot add missing protocol support.
            job.active = True
            names = [
                t.name for t in resolve_tools(None, registry.get_registered_tools())
            ]
            assert (await echo.call(context)).content[0].text == "sync"
            receipt = await job.call(context, doc="test")
            expected = [("tools/call", {"name": "echo", "arguments": {}})]
            if "execution" not in mcp.Tool.model_fields or case == "unsupported":
                assert names == [echo.name]
                assert job.unavailable_reason
                assert receipt.isError
                assert calls == expected
                return
            assert names == [echo.name, job.name]
            assert not receipt.isError
            (handle,) = client.tasks.entries
            assert handle in receipt.content[0].text
            assert remote["taskId"] not in receipt.content[0].text
            action = "get" if case == "tool_error" else case
            summary = await manage_tasks(host, event, action, handle)
            if case == "tool_error":
                assert "failed" in summary and "document is encrypted" in summary
                assert "cHJpdmF0ZQ==" not in summary and remote["taskId"] not in summary
            else:
                assert ("analysis ready" if action == "get" else "cancelled") in summary
            assert await manage_tasks(host, event, "get", handle) == summary
            expected += [
                (
                    "tools/call",
                    {"name": "job", "arguments": {"doc": "test"}, "task": {}},
                ),
                (f"tasks/{action}", remote),
            ]
            if action == "get":
                expected.append(("tasks/result", remote))
            assert calls == expected
        finally:
            await client.cleanup()
            server.cancel()
