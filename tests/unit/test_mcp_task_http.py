import asyncio
import json
from contextlib import AsyncExitStack
from datetime import timedelta
from functools import partial

import httpx
import pytest
from mcp.shared.exceptions import McpError

from astrbot.core.agent.mcp_task_http import TASKS, VERSION, discover_http


@pytest.mark.asyncio
async def test_task_http_routes_requests_and_reads_sse(monkeypatch):
    """The request metadata and routing headers must describe the same operation."""
    calls = []

    def handle(request):
        body = json.loads(request.content)
        method = body["method"]
        calls.append(method)
        params = body["params"]
        headers = request.headers
        assert headers["Authorization"] == "Bearer test"
        assert headers["Mcp-Method"] == method
        meta = params["_meta"]
        assert (
            headers["MCP-Protocol-Version"]
            == meta["io.modelcontextprotocol/protocolVersion"]
            == VERSION
        )
        capabilities = meta["io.modelcontextprotocol/clientCapabilities"]
        response = {"jsonrpc": "2.0", "id": body["id"]}
        if method == "server/discover":
            response["result"] = {
                "supportedVersions": [VERSION],
                "capabilities": {"extensions": {TASKS: {}}},
            }
            return httpx.Response(200, json=response)
        if method == "tools/list":
            response["result"] = {
                "resultType": "complete",
                "tools": [{"name": "job", "inputSchema": {"type": "object"}}],
            }
            return httpx.Response(200, json=response)
        if method == "tools/call":
            assert headers["Mcp-Name"] == params["name"] == "job"
            assert capabilities["extensions"][TASKS] == {}
            assert capabilities["elicitation"] == {"form": {}}
            response["result"] = {"resultType": "task", "taskId": "任务"}
            stream = (
                ': heartbeat\n\ndata: {"jsonrpc":"2.0","method":"notifications/progress"}\n\ndata: '
                + json.dumps(response)
                + "\n\n"
            )
            return httpx.Response(
                200, headers={"content-type": "text/event-stream"}, text=stream
            )
        assert headers["Mcp-Name"] == "=?base64?5Lu75Yqh?="
        assert params["taskId"] == "任务"
        response["result"] = {"resultType": "complete"}
        return httpx.Response(200, json=response)

    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        partial(httpx.AsyncClient, transport=httpx.MockTransport(handle)),
    )
    async with AsyncExitStack() as stack:
        client = await discover_http(
            stack,
            {
                "url": "https://example.org/mcp",
                "headers": {"Authorization": "Bearer test"},
            },
        )
        assert client.capabilities["extensions"][TASKS] == {}
        assert (await client.list_tools()).tools[0].name == "job"
        result = await client.request("tools/call", {"name": "job", "arguments": {}})
        for method in ("tasks/get", "tasks/update", "tasks/cancel"):
            await client.request(method, {"taskId": result["taskId"]})
    assert calls == [
        "server/discover",
        "tools/list",
        "tools/call",
        "tasks/get",
        "tasks/update",
        "tasks/cancel",
    ]


@pytest.mark.asyncio
async def test_discovery_distinguishes_legacy_from_modern_protocol_error(monkeypatch):
    """A modern rejection must not silently downgrade the connection."""
    responses = iter(
        [
            httpx.Response(500),
            httpx.Response(401),
            httpx.Response(
                400,
                json={
                    "jsonrpc": "2.0",
                    "error": {"code": -32022, "message": "Unsupported protocol"},
                },
            ),
        ]
    )
    transport = httpx.MockTransport(lambda _: next(responses))
    monkeypatch.setattr(
        httpx, "AsyncClient", partial(httpx.AsyncClient, transport=transport)
    )
    config = {"url": "https://example.org/mcp?key=example-secret"}
    async with AsyncExitStack() as stack:
        assert await discover_http(stack, config) is None
        with pytest.raises(httpx.HTTPStatusError, match="401") as denied:
            await discover_http(stack, config)
        assert "example-secret" not in str(denied.value)
        with pytest.raises(McpError) as exc:
            await discover_http(stack, config)
        assert exc.value.error.code == -32022


@pytest.mark.asyncio
async def test_modern_http_does_not_resubmit_an_ambiguous_call(monkeypatch):
    """An unanswered POST might already have started remote work."""
    calls = []

    async def handle(request):
        body = json.loads(request.content)
        calls.append(body["method"])
        if body["method"] == "server/discover":
            return httpx.Response(
                200,
                json={
                    "jsonrpc": "2.0",
                    "id": body["id"],
                    "result": {
                        "supportedVersions": [VERSION],
                        "capabilities": {"tools": {}},
                    },
                },
            )
        assert (
            body["params"]["_meta"]["io.modelcontextprotocol/clientCapabilities"] == {}
        )
        await asyncio.Event().wait()

    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        partial(httpx.AsyncClient, transport=httpx.MockTransport(handle)),
    )
    async with AsyncExitStack() as stack:
        client = await discover_http(stack, {"url": "https://example.org/mcp"})
        with pytest.raises(httpx.ReadTimeout):
            await client.request(
                "tools/call", {"name": "job"}, timedelta(milliseconds=50), tasks=False
            )
    assert calls == ["server/discover", "tools/call"]


@pytest.mark.asyncio
async def test_discovery_pins_final_url_without_replaying_tool_calls(monkeypatch):
    """Only discovery may follow redirects, and subsequent calls use the final URL."""
    calls = []

    def handle(request):
        rpc = json.loads(request.content)
        calls.append((request.url.path, rpc["method"]))
        assert request.method == "POST" and request.headers["X-Token"] == "test"
        if request.url.path == "/mcp":
            return httpx.Response(307, headers={"Location": "/mcp/"})
        if request.url.path == "/mcp/":
            return httpx.Response(308, headers={"Location": "v2"})
        if rpc["method"] == "server/discover":
            return httpx.Response(
                200,
                json={
                    "jsonrpc": "2.0",
                    "id": rpc["id"],
                    "result": {"capabilities": {"tools": {}}},
                },
            )
        return httpx.Response(307, headers={"Location": "/other"})

    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        partial(httpx.AsyncClient, transport=httpx.MockTransport(handle)),
    )
    async with AsyncExitStack() as stack:
        client = await discover_http(
            stack, {"url": "https://example.org/mcp", "headers": {"X-Token": "test"}}
        )
        assert client is not None
        with pytest.raises(httpx.HTTPStatusError, match="307"):
            await client.request("tools/call", {"name": "job"})
    assert calls == [
        ("/mcp", "server/discover"),
        ("/mcp/", "server/discover"),
        ("/mcp/v2", "server/discover"),
        ("/mcp/v2", "tools/call"),
    ]


@pytest.mark.asyncio
async def test_discovery_rejects_cross_origin_redirects_and_loops(monkeypatch):
    """Do not forward configured credentials or fall back to legacy on invalid redirects."""
    location = "https://other.example.org/mcp"
    calls = []

    def handle(request):
        calls.append(request.url)
        return httpx.Response(307, headers={"Location": location})

    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        partial(httpx.AsyncClient, transport=httpx.MockTransport(handle)),
    )
    config = {"url": "https://example.org/mcp", "headers": {"X-Token": "test"}}
    async with AsyncExitStack() as stack:
        with pytest.raises(httpx.HTTPError):
            await discover_http(stack, config)
        assert calls == [httpx.URL(config["url"])]
        location = "/mcp"
        with pytest.raises(httpx.TooManyRedirects):
            await discover_http(stack, config)
