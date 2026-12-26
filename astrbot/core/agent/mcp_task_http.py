"""Per-request MCP metadata and Streamable HTTP for the Tasks extension.

The 1.x SDK transport opens a legacy session with initialize. Modern servers
instead accept independent POSTs starting with server/discover.
"""

import asyncio
from base64 import b64encode
from contextlib import AsyncExitStack, aclosing
from dataclasses import dataclass, field
from datetime import timedelta
from uuid import uuid4

import httpx
import mcp
from httpx_sse import EventSource
from mcp.shared.exceptions import McpError
from mcp.types import ErrorData

from astrbot import __version__

VERSION = "2026-07-28"
TASKS = "io.modelcontextprotocol/tasks"
MODERN_ERRORS = frozenset({-32020, -32021, -32022})


def request_params(method: str, params: dict, *, tasks: bool = True) -> dict:
    """Declare the client's capabilities for this request.

    Args:
        method: MCP method being called.
        params: Method parameters without the protocol envelope.
        tasks: Whether this caller can manage asynchronous tasks.

    Returns:
        A new parameter object with the required per-request metadata.
    """
    capabilities = {}
    if tasks:
        capabilities["extensions"] = {TASKS: {}}
        if method == "tools/call" or method.startswith("tasks/"):
            capabilities["elicitation"] = {"form": {}}
    return {
        **params,
        "_meta": {
            **params.get("_meta", {}),
            "io.modelcontextprotocol/protocolVersion": VERSION,
            "io.modelcontextprotocol/clientInfo": {
                "name": "AstrBot",
                "version": __version__,
            },
            "io.modelcontextprotocol/clientCapabilities": capabilities,
        },
    }


async def _read_reply(response: httpx.Response) -> dict:
    """Read one JSON-RPC response, skipping request-scoped SSE notifications."""
    content_type = response.headers.get("content-type", "").partition(";")[0].strip()
    if content_type == "text/event-stream":
        async with aclosing(EventSource(response).aiter_sse()) as events:
            async for event in events:
                if not event.data:
                    continue
                message = event.json()
                if (
                    isinstance(message, dict)
                    and "method" in message
                    and "id" not in message
                ):
                    continue
                return message
        raise ValueError("MCP stream ended without a response")
    await response.aread()
    return response.json()


@dataclass(repr=False)
class ModernHTTP:
    """Stateless MCP requests over one server's connection pool."""

    _client: httpx.AsyncClient
    _url: str
    _timeout: float
    capabilities: dict = field(default_factory=dict)

    async def list_tools(self) -> mcp.ListToolsResult:
        """Discover tools using the same result model as the SDK.

        Returns:
            The validated tools for this server.

        Raises:
            ValueError: The server returned an invalid or deferred listing.
        """
        result = await self.request("tools/list", {})
        if result.get("resultType", "complete") != "complete":
            raise ValueError("tools/list requires an immediate result")
        return mcp.ListToolsResult.model_validate(result)

    async def _post(self, headers: dict, body: dict) -> tuple[httpx.Response, dict]:
        """Follow same-origin discovery redirects without replaying any operation."""
        redirects = 0
        while True:
            async with self._client.stream(
                "POST", self._url, headers=headers, json=body, follow_redirects=False
            ) as response:
                if (
                    body["method"] == "server/discover"
                    and response.next_request is not None
                    and response.status_code != 303
                ):
                    # Reissue discovery as POST even when HTTPX suggests GET.
                    # Headers may contain credentials beyond Authorization.
                    source, target = response.url, response.next_request.url
                    if (
                        source.scheme != target.scheme
                        or source.netloc != target.netloc
                        or source.userinfo != target.userinfo
                    ):
                        raise httpx.RemoteProtocolError(
                            "Cross-origin MCP discovery redirect"
                        )
                    if redirects >= 5:
                        raise httpx.TooManyRedirects("Too many MCP discovery redirects")
                    redirects += 1
                    self._url = str(target)
                    continue
                if not response.is_success and response.status_code not in (400, 404):
                    # HTTPX's default error includes the endpoint URL, which
                    # may contain an account key in the path or query.
                    raise httpx.HTTPStatusError(
                        f"MCP endpoint returned HTTP {response.status_code}",
                        request=response.request,
                        response=response,
                    )
                return response, await _read_reply(response)

    async def request(
        self,
        method: str,
        params: dict,
        timeout: timedelta | None = None,
        *,
        tasks: bool = True,
    ) -> dict:
        """Send one POST without replaying a potentially accepted tool call.

        Args:
            method: MCP operation to invoke.
            params: Operation parameters.
            timeout: Optional total deadline including streamed notifications.
            tasks: Whether this caller can manage asynchronous tasks.

        Returns:
            The JSON-RPC result object.

        Raises:
            McpError: The server returned a JSON-RPC error.
            ValueError: The response was malformed or mismatched.
            httpx.HTTPError: Transport failure or deadline exceeded.
        """
        request_id = uuid4().hex
        body = {
            "jsonrpc": "2.0",
            "id": request_id,
            "method": method,
            "params": request_params(method, params, tasks=tasks),
        }
        headers = {
            "Accept": "application/json, text/event-stream",
            "Content-Type": "application/json",
            "MCP-Protocol-Version": VERSION,
            "Mcp-Method": method,
        }
        if method == "tools/call" or method.startswith("tasks/"):
            name = params["name" if method == "tools/call" else "taskId"]
            # Mcp-Name must round-trip opaque IDs, including literal sentinels.
            if not (name.isascii() and name.isprintable() and name.strip() == name) or (
                name.startswith("=?base64?") and name.endswith("?=")
            ):
                name = f"=?base64?{b64encode(name.encode()).decode()}?="
            headers["Mcp-Name"] = name

        deadline = timeout.total_seconds() if timeout is not None else self._timeout
        try:
            async with asyncio.timeout(deadline):
                response, message = await self._post(headers, body)
        except TimeoutError as exc:
            raise httpx.ReadTimeout("MCP request deadline expired") from exc
        if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
            raise ValueError("Invalid MCP response")
        if "error" in message and message.get("id") in (None, request_id):
            raise McpError(ErrorData.model_validate(message["error"]))
        if (
            not response.is_success
            or message.get("id") != request_id
            or not isinstance(message.get("result"), dict)
        ):
            raise ValueError("Missing or mismatched MCP response")
        return message["result"]


async def discover_http(stack: AsyncExitStack, cfg: dict) -> ModernHTTP | None:
    """Probe a Streamable HTTP endpoint without opening a legacy session.

    Args:
        stack: Owner of a successfully discovered HTTP client.
        cfg: Prepared server configuration including URL and credentials.

    Returns:
        A modern connection, or None to try the SDK's legacy handshake.

    Raises:
        McpError: The server explicitly rejected a modern request.
        httpx.HTTPError: Authentication or network failure.
    """
    async with AsyncExitStack() as probe:
        timeout = cfg.get("timeout", 10)
        client = await probe.enter_async_context(
            httpx.AsyncClient(
                headers=cfg.get("headers"),
                timeout=httpx.Timeout(timeout, read=cfg.get("sse_read_timeout", 300)),
            )
        )
        connection = ModernHTTP(client, cfg["url"], cfg.get("session_read_timeout", 60))
        try:
            result = await connection.request(
                "server/discover", {}, timedelta(seconds=timeout)
            )
        except McpError as exc:
            if exc.error.code in MODERN_ERRORS:
                raise
            return None
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code not in (
                400,
                404,
                405,
                406,
                415,
                422,
                500,
                501,
            ):
                raise
            return None
        except ValueError:
            return None
        if "protocolVersion" in result or not isinstance(
            result.get("capabilities"), dict
        ):
            return None
        versions = result.get("supportedVersions", [VERSION])
        if not isinstance(versions, list) or VERSION not in versions:
            raise ValueError("Unsupported MCP protocol version")
        if result.get("resultType", "complete") != "complete":
            raise ValueError("server/discover requires an immediate result")
        connection.capabilities = result["capabilities"]
        await stack.enter_async_context(probe.pop_all())
        return connection
