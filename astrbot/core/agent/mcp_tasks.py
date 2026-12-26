"""Session-owned MCP tasks. Remote IDs never serve as chat credentials."""

from __future__ import annotations

import asyncio
import contextvars
import json
import secrets
from dataclasses import dataclass, field
from datetime import timedelta
from functools import wraps
from time import monotonic
from types import SimpleNamespace
from typing import TYPE_CHECKING

import mcp
from mcp.shared.exceptions import McpError

from astrbot import logger
from astrbot.core.agent.mcp_task_http import TASKS, ModernHTTP
from astrbot.core.agent.runtime import AgentPermissions, get_agent_permissions
from astrbot.core.i18n import get_config_locale, translate
from astrbot.core.message.message_event_result import MessageChain
from astrbot.core.resource_settings import tool_ref

if TYPE_CHECKING:
    from astrbot.core.agent.mcp_client import MCPClient, MCPTool
    from astrbot.core.platform.astr_message_event import AstrMessageEvent
    from astrbot.core.star.context import Context

_TERMINAL = {"completed", "failed", "cancelled"}
_MAX_TASKS = 128


@dataclass(frozen=True)
class _Caller:
    host: Context
    tool: MCPTool
    origin: str
    sender: str
    permissions: AgentPermissions


_caller: contextvars.ContextVar[_Caller | None] = contextvars.ContextVar(
    "mcp_task_caller", default=None
)


def bind_caller(call):
    """Carry trusted caller information through the shared client's retry loop.

    Args:
        call: MCP tool entry point.

    Returns:
        The same tool operation, scoped to this caller and coroutine.
    """

    @wraps(call)
    async def scoped(tool, context, **kwargs):
        agent = getattr(context, "context", None)
        event = getattr(agent, "event", None)
        host = getattr(agent, "context", None)
        origin = getattr(event, "unified_msg_origin", None)
        sender = getattr(event, "get_sender_id", lambda: "")()
        caller = None
        if origin and sender and host and getattr(agent, "send_to_user", True):
            caller = _Caller(host, tool, origin, sender, get_agent_permissions(context))
        token = _caller.set(caller)
        try:
            return await call(tool, context, **kwargs)
        finally:
            _caller.reset(token)

    return scoped


def _reply(text: str, *, error: bool = False) -> mcp.types.CallToolResult:
    return mcp.types.CallToolResult(
        content=[mcp.types.TextContent(type="text", text=text)], isError=error
    )


async def _legacy_request(
    session: mcp.ClientSession, method: str, params: dict, timeout: timedelta
) -> dict:
    # The SDK's call_tool parses only CallToolResult, losing task handles.
    result = await session.send_request(
        mcp.types.Request[dict, str](method=method, params=params),
        mcp.types.Result,
        request_read_timeout_seconds=timeout,
    )
    return result.model_dump(by_alias=True, exclude_none=True)


def legacy_task_support(
    tool: mcp.Tool | None, session: mcp.ClientSession | ModernHTTP | None
) -> tuple[bool, str | None]:
    """Check required task support at discovery and dispatch.

    Args:
        tool: Tool advertised by the server, if known.
        session: Current connection, which can change on reconnect.

    Returns:
        Whether legacy task execution is mandatory and any reason it is unavailable.
    """
    execution = getattr(tool, "execution", None)
    # SDKs predating Tasks keep execution as an untyped extra field.
    support = (
        execution.get("taskSupport")
        if isinstance(execution, dict)
        else getattr(execution, "taskSupport", None)
    )
    if support != "required" or isinstance(session, ModernHTTP):
        return False, None
    if not hasattr(session, "get_server_capabilities"):
        return True, "This tool requires an MCP SDK with task support."
    tasks = getattr(session.get_server_capabilities(), "tasks", None)
    tools = getattr(getattr(tasks, "requests", None), "tools", None)
    if getattr(tools, "call", None) is None:
        return True, "This server does not advertise required MCP tasks."
    return True, None


async def call_tool(
    client: MCPClient, name: str, arguments: dict, read_timeout_seconds: timedelta
) -> mcp.types.CallToolResult:
    """Negotiate asynchronous execution without changing ordinary SDK calls.

    Args:
        client: The connection chosen for the original tool.
        name: Remote tool name.
        arguments: Tool arguments without client metadata.
        read_timeout_seconds: Deadline for receiving the initial reply.

    Returns:
        The tool result or a local task receipt.
    """
    session = client.session
    if session is None:
        raise ValueError("MCP client is not connected")
    caller = _caller.get()
    if caller is not None and (
        caller.tool.mcp_client is not client or caller.tool.mcp_tool.name != name
    ):
        caller = None
    modern = isinstance(session, ModernHTTP)
    if not modern:
        tool = next((tool for tool in client.tools if tool.name == name), None)
        required, reason = legacy_task_support(tool, session)
        if reason:
            return _reply(reason, error=True)
        if not required:
            return await session.call_tool(
                name=name,
                arguments=arguments,
                read_timeout_seconds=read_timeout_seconds,
            )
        if caller is None:
            return _reply("This MCP task requires a user and chat session.", error=True)

    params = {"name": name, "arguments": arguments}
    offered = not modern or TASKS in (session.capabilities.get("extensions") or {})
    registry = client.tasks
    enabled = offered and caller is not None and registry.reserve()
    if not modern and not enabled:
        return _reply("Too many active MCP tasks. Try again later.", error=True)
    try:
        if modern:
            result = await session.request(
                "tools/call", params, read_timeout_seconds, tasks=enabled
            )
            if result.get("resultType") != "task":
                return mcp.types.CallToolResult.model_validate(result)
            if not enabled:
                raise ValueError("Unnegotiated MCP task")
            task = result
        else:
            result = await _legacy_request(
                session, "tools/call", {**params, "task": {}}, read_timeout_seconds
            )
            task = result["task"]
        if caller is None or client.session is not session or not client.active:
            raise ValueError("MCP connection changed during submission")
        return registry.register(caller, session, task)
    except Exception as exc:
        if not enabled:
            # Ordinary calls retain the client's normal reconnect and error handling.
            raise
        # A timeout after acceptance must never submit the same job twice.
        logger.warning("MCP task-capable call failed (%s)", type(exc).__name__)
        return _reply(
            "MCP call failed. Check the server before resubmitting.", error=True
        )
    finally:
        if enabled:
            registry.submitting -= 1


@dataclass
class _Task:
    handle: str
    caller: _Caller
    session: mcp.ClientSession | ModernHTTP
    task_id: str
    status: str = "working"
    detail: str = ""
    inputs: dict = field(default_factory=dict)
    answered: set[str] = field(default_factory=set)
    unconfirmed: set[str] = field(default_factory=set)
    interval: float = 2
    started: float = field(default_factory=monotonic)
    expires: float = float("inf")
    cancel_requested: bool = False
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    worker: asyncio.Task | None = None

    @property
    def modern(self) -> bool:
        return isinstance(self.session, ModernHTTP)

    def _check_state(self, state: dict) -> None:
        if state.get("taskId") != self.task_id or state.get(
            "status"
        ) not in _TERMINAL | {"working", "input_required"}:
            raise ValueError("Invalid MCP task state")
        interval = state.get("pollIntervalMs" if self.modern else "pollInterval")
        if isinstance(interval, int) and interval > 0:
            self.interval = max(0.5, interval / 1000)
        key = "ttlMs" if self.modern else "ttl"
        if key in state:
            ttl = state[key]
            if ttl is None:
                self.expires = float("inf")
            elif isinstance(ttl, int) and ttl >= 0:
                self.expires = self.started + ttl / 1000
            else:
                raise ValueError("Invalid MCP task TTL")

    async def allowed(self, event: AstrMessageEvent | None = None) -> bool:
        """Recheck the registered tool and caller before a request or delivery."""
        owner = self.caller
        manager = owner.host.get_llm_tool_manager()
        tool = owner.tool
        permissions = owner.permissions
        if event is not None and not AgentPermissions.from_event(event).is_admin:
            permissions = AgentPermissions()
        # Background checks must not reuse the initiating message's snapshot.
        config = contextvars.Context().run(owner.host.get_config, umo=owner.origin)
        if str(owner.sender) not in config.get("admins_id", []):
            permissions = AgentPermissions()
        context = SimpleNamespace(
            context=SimpleNamespace(
                event=SimpleNamespace(get_sender_id=lambda: owner.sender),
                permissions=permissions,
            )
        )
        resource = tool_ref(tool)
        if await manager._check_tool_permission(tool.name, context, resource.key):
            return False
        client = tool.mcp_client
        if not (
            client.active
            and not client.tasks.closed
            and monotonic() < self.expires
            and tool.active
            and client.session is self.session
            and manager.get_func(tool.name) is tool
            and manager.mcp_client_dict.get(tool.mcp_server_name) is client
        ):
            return False
        live = contextvars.Context().run(owner.host.get_config, umo=owner.origin)
        if permissions.is_admin and str(owner.sender) not in live.get("admins_id", []):
            return False
        # A command must satisfy both its message snapshot and the live route.
        # Check one server directly. Older tool registries take no profile argument.
        selections = [live.get("mcp")]
        if event is not None:
            snapshot = owner.host.get_config(umo=owner.origin).get("mcp")
            if snapshot != selections[0]:
                selections.append(snapshot)
        for selection in selections:
            if selection is None:
                continue
            if not isinstance(selection, dict) or selection.keys() - {
                "mode",
                "servers",
            }:
                return False
            servers = selection.get("servers", [])
            if selection.get("mode") == "inherit" and servers == []:
                continue
            if (
                selection.get("mode") != "selected"
                or not isinstance(servers, list)
                or not all(isinstance(name, str) and name.strip() for name in servers)
                or len(servers) != len(set(servers))
                or tool.mcp_server_name not in servers
            ):
                return False
        return True

    async def _request(self, method: str, **fields) -> dict:
        params = {"taskId": self.task_id, **fields}
        if self.modern:
            reply = await self.session.request(method, params)
            if reply.get("resultType", "complete") != "complete":
                raise ValueError("Unexpected MCP task response")
            return reply
        return await _legacy_request(
            self.session, method, params, timedelta(seconds=60)
        )

    def summary(self, locale: str, *, details: bool = True) -> str:
        """Show only a local handle, the tool and user-facing state."""
        title = f"{self.handle} · {self.caller.tool.name} · {self.status}"
        if not details:
            return title
        lines = [title, self.detail]
        if self.inputs:
            lines.extend(
                [
                    json.dumps(self.inputs, ensure_ascii=False),
                    translate("mcptask_input", locale, handle=self.handle),
                ]
            )
        return "\n".join(line for line in lines if line)

    async def refresh(self, event: AstrMessageEvent | None = None) -> None:
        """Read status and collect the final payload once, under the task lock."""
        try:
            state = await self._request("tasks/get")
        except McpError as exc:
            if exc.error.code != -32602:
                raise
            # The server has discarded this task, even if it advertised no TTL.
            self.status, self.detail, self.inputs = "failed", "", {}
            return
        self._check_state(state)
        status = state["status"]
        detail = state.get("statusMessage") or ""
        if not isinstance(detail, str):
            raise ValueError("Invalid MCP task message")
        pending = {}
        if status == "input_required" and self.modern:
            pending = state["inputRequests"]
            if not isinstance(pending, dict) or not pending:
                raise ValueError("Invalid input requests")
            # Updates are eventually consistent. Never prompt or answer twice.
            pending = {
                key: value for key, value in pending.items() if key not in self.answered
            }
        elif status in ("completed", "failed"):
            if not self.modern:
                if not await self.allowed(event):
                    raise PermissionError
                try:
                    state["result"] = await self._request("tasks/result")
                except McpError as exc:
                    status = "failed"
                    state["error"] = {"message": exc.error.message}
            if status == "failed":
                detail = state.get("error", {}).get("message") or detail
            # Legacy tasks/result can carry a tool error in a successful RPC.
            if status == "completed" or (
                not self.modern
                and not detail
                and state.get("result", {}).get("isError") is True
            ):
                result = mcp.types.CallToolResult.model_validate(state["result"])
                detail = "\n".join(
                    block.text for block in result.content if block.type == "text"
                )
                if status == "failed":
                    # Only include a short text diagnostic, never the raw payload.
                    detail = detail[:1024]
                elif not detail:
                    # Never copy binary blocks or their base64 data into chat.
                    structured = state["result"].get("structuredContent")
                    if structured is not None:
                        detail = json.dumps(structured, ensure_ascii=False)
                    else:
                        detail = ", ".join(block.type for block in result.content)
                if status == "completed" and result.isError:
                    detail = f"Tool error: {detail}"
        # A lost update reply leaves acceptance unknown. A fresh tasks/get lists
        # all outstanding requests, including any that still need a response.
        self.answered.update(self.unconfirmed - pending.keys())
        self.unconfirmed.clear()
        self.status, self.detail, self.inputs = status, detail, pending

    def _valid_responses(self, responses: dict) -> bool:
        if not self.modern or not responses.keys() <= self.inputs.keys():
            return False
        for key, answer in responses.items():
            request = self.inputs[key]
            if (
                request.get("method") != "elicitation/create"
                or request.get("params", {}).get("mode", "form") != "form"
                or not isinstance(answer, dict)
                or answer.keys() - {"action", "content"}
            ):
                return False
            if answer.get("action") == "accept":
                if not isinstance(answer.get("content"), dict):
                    return False
            elif (
                answer.get("action") not in ("decline", "cancel") or "content" in answer
            ):
                return False
        return True

    async def command(
        self, event: AstrMessageEvent, action: str, responses: dict | None, locale: str
    ) -> str:
        """Operate under the same lock as polling so terminal data is fetched once."""
        if self.status in _TERMINAL:
            if self.worker and action == "get":
                self.worker.cancel()
            return self.summary(locale)
        if action == "get":
            await self.refresh(event)
        elif action == "update":
            if self.unconfirmed:
                return translate("mcptask_check_update", locale, handle=self.handle)
            if not responses or not self._valid_responses(responses):
                return translate("mcptask_invalid_input", locale)
            self.unconfirmed.update(responses)
            try:
                await self._request("tasks/update", inputResponses=responses)
            except McpError:
                # An explicit JSON-RPC rejection permits a corrected response.
                self.unconfirmed.clear()
                raise
            except Exception as exc:
                logger.warning("MCP task update unconfirmed (%s)", type(exc).__name__)
                return translate("mcptask_check_update", locale, handle=self.handle)
            self.unconfirmed.clear()
            self.answered.update(responses)
            for key in responses:
                del self.inputs[key]
            return translate("mcptask_updated", locale)
        elif action == "cancel":
            if (
                not self.modern
                and self.session.get_server_capabilities().tasks.cancel is None
            ):
                return translate("mcptask_no_cancel", locale)
            if not self.cancel_requested:
                reply = await self._request("tasks/cancel")
                if not self.modern:
                    self._check_state(reply)
                    if reply["status"] != "cancelled":
                        raise ValueError("Invalid cancel response")
                    self.status, self.detail, self.inputs = (
                        "cancelled",
                        reply.get("statusMessage", ""),
                        {},
                    )
                self.cancel_requested = True
            # Modern servers acknowledge the request before cancellation takes effect.
            if self.modern:
                return translate("mcptask_cancelling", locale)
        if self.status in _TERMINAL and self.worker:
            self.worker.cancel()
        if not await self.allowed(event):
            return translate("mcptask_unavailable", locale)
        return self.summary(locale)

    async def poll(self) -> None:
        """Retry failed notices without refetching a terminal result."""
        previous = {}
        errors = 0
        while True:
            await asyncio.sleep(
                min(self.interval * 2**errors, self.expires - monotonic())
            )
            async with self.lock:
                try:
                    if not await self.allowed():
                        return
                    if self.status not in _TERMINAL:
                        await self.refresh()
                        if self.status not in _TERMINAL and (
                            not self.inputs or self.inputs == previous
                        ):
                            errors = 0
                            continue
                        if not await self.allowed():
                            return
                    host = self.caller.host
                    locale = get_config_locale(host.get_config(umo=self.caller.origin))
                    sent = await host.send_message(
                        self.caller.origin, MessageChain().message(self.summary(locale))
                    )
                    if sent is False:
                        raise RuntimeError("No platform accepted the task notice")
                    if self.status in _TERMINAL:
                        return
                    previous = self.inputs.copy()
                    errors = 0
                except PermissionError:
                    return
                except Exception as exc:
                    logger.warning("MCP task poll failed (%s)", type(exc).__name__)
                    errors += 1
                    if errors >= 3:
                        return


class TaskRegistry:
    """Bound the set of task handles to one MCP client lifetime."""

    def __init__(self) -> None:
        """Initialize the local handles and submission count for one connection."""
        self.entries: dict[str, _Task] = {}
        self.closed = False
        self.submitting = 0

    def reserve(self) -> bool:
        """Reserve capacity before submitting to avoid orphaning accepted jobs."""
        if self.closed:
            return False
        for key, task in list(self.entries.items()):
            if monotonic() >= task.expires:
                self.entries.pop(key)
                if task.worker:
                    task.worker.cancel()
        if len(self.entries) + self.submitting >= _MAX_TASKS:
            oldest = next(
                (
                    key
                    for key, t in self.entries.items()
                    if t.worker and t.worker.done() and not t.lock.locked()
                ),
                None,
            )
            if oldest is None:
                return False
            self.entries.pop(oldest)
        self.submitting += 1
        return True

    def register(
        self, caller: _Caller, session, state: dict
    ) -> mcp.types.CallToolResult:
        """Store a server-issued ID privately and return a chat-local receipt."""
        task_id = state["taskId"]
        if self.closed or not isinstance(task_id, str) or not task_id:
            raise ValueError("Invalid MCP task handle")
        if any(t.task_id == task_id for t in self.entries.values()):
            raise ValueError("Duplicate MCP task ID")
        # Chat commands search all connected servers. Allocate and insert
        # without yielding so concurrent submissions cannot claim the same ID.
        clients = caller.host.get_llm_tool_manager().mcp_client_dict
        handle = secrets.token_hex(6)
        while any(handle in client.tasks.entries for client in clients.values()):
            handle = secrets.token_hex(6)
        task = _Task(handle, caller, session, task_id)
        task._check_state(state)
        self.entries[handle] = task
        task.worker = asyncio.create_task(task.poll(), context=contextvars.Context())
        locale = get_config_locale(caller.host.get_config(umo=caller.origin))
        return _reply(translate("mcptask_started", locale, handle=handle))

    async def close(self) -> None:
        """Release all background polling when the connection is shut down."""
        self.closed = True
        workers = [entry.worker for entry in self.entries.values() if entry.worker]
        self.entries.clear()
        for worker in workers:
            worker.cancel()
        if workers:
            await asyncio.gather(*workers, return_exceptions=True)


async def manage_tasks(
    host: Context,
    event: AstrMessageEvent,
    action: str,
    handle: str = "",
    responses: dict | None = None,
) -> str:
    """Run a chat command only against the original user's local handles.

    Args:
        host: Current AstrBot services.
        event: Authenticated incoming chat message.
        action: List, get, update or cancel.
        handle: Local opaque handle returned to the caller.
        responses: Explicit user responses keyed by input request ID.

    Returns:
        A localized reply for this chat, without raw task IDs or transport errors.
    """
    origin, sender = event.unified_msg_origin, event.get_sender_id()
    locale = get_config_locale(host.get_config(umo=origin))
    unavailable = translate("mcptask_unavailable", locale)
    if not origin or not sender:
        return unavailable
    lines = []
    clients = host.get_llm_tool_manager().mcp_client_dict
    for client in list(clients.values()):
        for task in list(client.tasks.entries.values()):
            if (origin, sender) != (task.caller.origin, task.caller.sender):
                continue
            if action != "list" and task.handle != handle:
                continue
            try:
                async with task.lock:
                    if not await task.allowed(event):
                        continue
                    if action == "list":
                        lines.append(task.summary(locale, details=False))
                        continue
                    return await task.command(event, action, responses, locale)
            except Exception as exc:
                logger.warning("MCP task command failed (%s)", type(exc).__name__)
                return translate("mcptask_error", locale)
    return "\n".join(lines) or (
        translate("mcptask_none", locale) if action == "list" else unavailable
    )
