import asyncio
import copy
import hashlib
import importlib.metadata as importlib_metadata
import logging
import os
import re
import sys
from collections.abc import Awaitable, Callable
from contextlib import AsyncExitStack, suppress
from datetime import timedelta
from pathlib import Path, PureWindowsPath
from typing import Any, Generic

import httpx
from packaging.version import Version
from tenacity import (
    RetryCallState,
    before_sleep_log,
    retry,
    retry_if_exception,
    stop_after_attempt,
    wait_exponential,
)

from astrbot import logger
from astrbot.core.agent.run_context import ContextWrapper
from astrbot.core.utils.log_pipe import LogPipe

from .run_context import TContext
from .tool import FunctionTool

_DEFAULT_STDIO_COMMAND_ALLOWLIST = frozenset(
    {
        "python",
        "python3",
        "py",
        "node",
        "npx",
        "npm",
        "pnpm",
        "yarn",
        "bun",
        "bunx",
        "deno",
        "uv",
        "uvx",
    }
)
_DENIED_STDIO_COMMANDS = frozenset(
    {
        "bash",
        "sh",
        "zsh",
        "fish",
        "cmd",
        "cmd.exe",
        "powershell",
        "powershell.exe",
        "pwsh",
        "pwsh.exe",
        "osascript",
        "open",
        "curl",
        "wget",
        "nc",
        "netcat",
        "telnet",
        "ssh",
        "scp",
        "rm",
        "mv",
        "cp",
        "dd",
        "mkfs",
        "sudo",
        "su",
        "chmod",
        "chown",
        "kill",
        "killall",
        "shutdown",
        "reboot",
        "poweroff",
        "halt",
    }
)
_SHELL_META_RE = re.compile(r"[\r\n\x00;&|<>`$]")
_PYTHON_INLINE_CODE_FLAGS = frozenset({"-c"})
_JS_INLINE_CODE_FLAGS = frozenset({"-e", "--eval", "-p", "--print"})
_DENIED_DOCKER_ARGS = frozenset(
    {
        "--privileged",
        "--pid=host",
        "--network=host",
        "--net=host",
        "--ipc=host",
    }
)
_STDIO_ALLOWLIST_ENV = "ASTRBOT_MCP_STDIO_ALLOWED_COMMANDS"
_TOOL_REFRESH_INITIAL_DELAY = 1.0
_TOOL_REFRESH_MAX_DELAY = 60.0
_MCP_RECONNECT_ERROR_MESSAGES = (
    "session terminated",
    "session was terminated",
)


def _is_mcp_reconnect_error(exc: BaseException) -> bool:
    """Check whether an MCP tool-call failure should trigger a reconnect.

    A broken stdio pipe surfaces as ``anyio.ClosedResourceError``; a
    streamable-HTTP server may report the same condition as a generic error
    whose message mentions the terminated session; and a wedged server makes
    the call hit its read deadline (``TimeoutError`` or an ``McpError`` whose
    code is ``httpx.codes.REQUEST_TIMEOUT``). Anything else (business errors,
    upstream 5xx) must not trigger a reconnect.

    Args:
        exc: The exception raised by the MCP session call.

    Returns:
        True if the exception indicates a terminated or wedged MCP session
        and a reconnect is warranted.
    """
    if "anyio" in globals() and isinstance(exc, anyio.ClosedResourceError):
        return True
    if isinstance(exc, TimeoutError):
        return True
    if McpError is not None and isinstance(exc, McpError):
        error = getattr(exc, "error", None)
        if error is not None and error.code == httpx.codes.REQUEST_TIMEOUT:
            return True
    message = str(exc).lower()
    return any(marker in message for marker in _MCP_RECONNECT_ERROR_MESSAGES)


try:
    import anyio
    import mcp
    from mcp.client.sse import sse_client
    from mcp.shared.exceptions import McpError
except (ModuleNotFoundError, ImportError):
    logger.warning(
        "Warning: Missing 'mcp' dependency, MCP services will be unavailable."
    )
    McpError = None  # type: ignore[assignment, unused-ignore]

streamable_http_client_legacy = None
streamable_http_client = None

try:
    from mcp.client.streamable_http import (
        streamablehttp_client as streamable_http_client_legacy,
    )
except (ModuleNotFoundError, ImportError):
    try:
        from mcp.client.streamable_http import (
            streamable_http_client as streamable_http_client,
        )
    except (ModuleNotFoundError, ImportError):
        logger.warning(
            "Warning: Missing 'mcp' dependency or MCP library version too old, Streamable HTTP connection unavailable.",
        )


def _prepare_config(config: dict) -> dict:
    """Prepare configuration, handle nested format"""
    if config.get("mcpServers"):
        first_key = next(iter(config["mcpServers"]))
        config = dict(config["mcpServers"][first_key])
    else:
        config = dict(config)
    config.pop("active", None)
    return config


def _normalize_stdio_command_name(command: str) -> str:
    command = command.strip()
    if "\\" in command:
        command_name = PureWindowsPath(command).name
    else:
        command_name = Path(command).name
    command_name = command_name.lower()
    for suffix in (".exe", ".cmd", ".bat"):
        if command_name.endswith(suffix):
            return command_name[: -len(suffix)]
    return command_name


def _get_stdio_command_allowlist() -> set[str]:
    allowed = set(_DEFAULT_STDIO_COMMAND_ALLOWLIST)
    configured = os.environ.get(_STDIO_ALLOWLIST_ENV, "")
    if configured.strip():
        allowed = {
            _normalize_stdio_command_name(item)
            for item in configured.split(",")
            if item.strip()
        }
    return allowed


def _is_stdio_config(config: dict) -> bool:
    cfg = _prepare_config(config.copy())
    return "url" not in cfg


def _validate_stdio_args(command_name: str, args: object) -> None:
    if args is None:
        return
    if not isinstance(args, list) or not all(isinstance(arg, str) for arg in args):
        raise ValueError("MCP stdio args must be a list of strings.")

    for arg in args:
        if "\x00" in arg or "\r" in arg or "\n" in arg:
            raise ValueError("MCP stdio args cannot contain control characters.")

    if command_name.startswith("python") or command_name == "py":
        if any(
            arg == "-c"
            or (arg.startswith("-") and not arg.startswith("--") and "c" in arg)
            for arg in args
        ):
            raise ValueError(
                "MCP stdio Python servers must be launched from a module or file; inline code flags such as -c are not allowed."
            )
    elif command_name in {"node", "deno", "bun"} or command_name.startswith("node"):
        if any(
            arg in _JS_INLINE_CODE_FLAGS
            or arg == "eval"
            or (
                arg.startswith("-")
                and not arg.startswith("--")
                and any(c in arg for c in "ep")
            )
            for arg in args
        ):
            raise ValueError(
                "MCP stdio JavaScript servers must be launched from a package or file; inline eval flags are not allowed."
            )
    elif command_name == "docker":
        denied = []
        for i, arg in enumerate(args):
            if arg in _DENIED_DOCKER_ARGS:
                denied.append(arg)
            elif (
                arg in {"--network", "--net", "--pid", "--ipc"}
                and i + 1 < len(args)
                and args[i + 1] == "host"
            ):
                denied.append(f"{arg} {args[i + 1]}")
        if denied:
            raise ValueError(
                f"MCP stdio Docker args are unsafe and not allowed: {', '.join(denied)}."
            )


def validate_mcp_stdio_config(config: dict) -> None:
    """Validate stdio MCP config before any subprocess can be spawned."""
    cfg = _prepare_config(config.copy())
    if "url" in cfg:
        return

    command = cfg.get("command")
    if not isinstance(command, str) or not command.strip():
        raise ValueError("MCP stdio server requires a non-empty command.")
    if _SHELL_META_RE.search(command):
        raise ValueError("MCP stdio command contains unsafe shell metacharacters.")

    command_name = _normalize_stdio_command_name(command)
    if command_name in _DENIED_STDIO_COMMANDS:
        raise ValueError(f"MCP stdio command `{command_name}` is not allowed.")

    allowed = _get_stdio_command_allowlist()
    if command_name not in allowed:
        allowed_display = ", ".join(sorted(allowed))
        raise ValueError(
            f"MCP stdio command `{command_name}` is not allowed. "
            f"Allowed commands: {allowed_display}. "
            f"Set {_STDIO_ALLOWLIST_ENV} to override this list if you trust another launcher."
        )

    _validate_stdio_args(command_name, cfg.get("args"))

    env = cfg.get("env")
    if env is not None and not isinstance(env, dict):
        raise ValueError("MCP stdio env must be an object.")
    if isinstance(env, dict) and not all(
        isinstance(key, str) and isinstance(value, str) for key, value in env.items()
    ):
        raise ValueError("MCP stdio env keys and values must be strings.")


def _prepare_stdio_env(config: dict) -> dict:
    """Preserve Windows executable resolution for stdio subprocesses."""
    if sys.platform != "win32":
        return config
    prepared = config.copy()
    env = dict(prepared.get("env") or {})
    env = _merge_environment_variables(env)
    prepared["env"] = env
    return prepared


def _merge_environment_variables(env: dict) -> dict:
    """合并环境变量，处理Windows不区分大小写的情况"""
    merged = env.copy()

    # 将用户环境变量转换为统一的大小写形式便于比较
    user_keys_lower = {k.lower(): k for k in merged.keys()}

    for sys_key, sys_value in os.environ.items():
        sys_key_lower = sys_key.lower()
        if sys_key_lower not in user_keys_lower:
            # 使用系统环境变量中的原始大小写
            merged[sys_key] = sys_value

    return merged


async def _quick_test_mcp_connection(config: dict) -> tuple[bool, str]:
    """Quick test MCP server connectivity"""
    import aiohttp

    cfg = _prepare_config(config.copy())

    url = cfg["url"]
    headers = cfg.get("headers", {})
    timeout = cfg.get("timeout", 10)

    try:
        if "transport" in cfg:
            transport_type = cfg["transport"]
        elif "type" in cfg:
            transport_type = cfg["type"]
        else:
            raise Exception("MCP connection config missing transport or type field")

        async with aiohttp.ClientSession() as session:
            if transport_type == "streamable_http":
                test_payload = {
                    "jsonrpc": "2.0",
                    "method": "initialize",
                    "id": 0,
                    "params": {
                        "protocolVersion": "2024-11-05",
                        "capabilities": {},
                        "clientInfo": {"name": "test-client", "version": "1.2.3"},
                    },
                }
                async with session.post(
                    url,
                    headers={
                        **headers,
                        "Content-Type": "application/json",
                        "Accept": "application/json, text/event-stream",
                    },
                    json=test_payload,
                    timeout=aiohttp.ClientTimeout(total=timeout),
                ) as response:
                    if response.status == 200:
                        return True, ""
                    return False, f"HTTP {response.status}: {response.reason}"
            else:
                async with session.get(
                    url,
                    headers={
                        **headers,
                        "Accept": "application/json, text/event-stream",
                    },
                    timeout=aiohttp.ClientTimeout(total=timeout),
                ) as response:
                    if response.status == 200:
                        return True, ""
                    return False, f"HTTP {response.status}: {response.reason}"

    except TimeoutError:
        return False, f"Connection timeout: {timeout} seconds"
    except Exception as e:
        return False, f"{e!s}"


def _normalize_mcp_input_schema(schema: dict[str, Any]) -> dict[str, Any]:
    """Normalize common non-standard MCP JSON Schema variants.

    Some MCP servers incorrectly mark required properties with a boolean
    `required: true` on the property schema itself. Draft 2020-12 requires the
    parent object to declare `required` as an array of property names instead.
    We lift those booleans to the parent object so the schema remains usable
    without disabling validation entirely.
    """

    def _normalize(node: Any) -> Any:
        if isinstance(node, list):
            return [_normalize(item) for item in node]

        if not isinstance(node, dict):
            return node

        normalized = {}
        for key, value in node.items():
            if key in {"const", "enum", "default", "examples"}:
                # Instance data can itself contain keys like properties and required.
                normalized[key] = value
            elif key in {
                "properties",
                "patternProperties",
                "$defs",
                "definitions",
                "dependentSchemas",
                "dependencies",
            } and isinstance(value, dict):
                # The keys here are names, even when a property is called "default".
                normalized[key] = {
                    name: _normalize(subschema) for name, subschema in value.items()
                }
            else:
                normalized[key] = _normalize(value)

        properties = normalized.get("properties")
        if isinstance(properties, dict):
            original_properties = node.get("properties")
            if not isinstance(original_properties, dict):
                original_properties = {}
            required = normalized.get("required")
            required_list = required[:] if isinstance(required, list) else []

            for prop_name, prop_schema in properties.items():
                if not isinstance(prop_schema, dict):
                    continue

                original_prop_schema = original_properties.get(prop_name, {})
                prop_required = (
                    original_prop_schema.get("required")
                    if isinstance(original_prop_schema, dict)
                    else None
                )
                if isinstance(prop_required, bool):
                    if prop_schema.get("required") is prop_required:
                        prop_schema.pop("required", None)
                    if prop_required:
                        required_list.append(prop_name)

            if required_list:
                normalized["required"] = list(dict.fromkeys(required_list))
            elif isinstance(required, list):
                normalized.pop("required", None)

        return normalized

    return _normalize(copy.deepcopy(schema))


class MCPClient:
    def __init__(self) -> None:
        self.session: mcp.ClientSession | None = None

        # Each connection runs in its own task so that anyio cancel scopes
        # are always exited from the task that entered them, preventing
        #   RuntimeError: Attempted to exit cancel scope in a different task
        self._connection_task: asyncio.Task | None = None
        self._old_connection_tasks: list[asyncio.Task] = []

        # Internal; managed exclusively by _run_connection.
        self.exit_stack: AsyncExitStack | None = None

        self.name: str | None = None
        self.active: bool = True
        self.tools: list[mcp.Tool] = []
        self._tools_lock = asyncio.Lock()
        self._pending_tool_refresh: asyncio.Event | None = None
        self.on_tools_changed: Callable[[list[mcp.Tool]], Awaitable[None]] | None = None
        self.server_errlogs: list[str] = []
        self.running_event = asyncio.Event()

        self._mcp_server_config: dict | None = None
        self._server_name: str | None = None
        self._reconnect_lock = asyncio.Lock()  # Lock for thread-safe reconnection
        self._reconnecting: bool = False

    async def _run_connection(
        self,
        mcp_server_config: dict,
        name: str,
        ready: asyncio.Future,
    ) -> None:
        """Own the full lifetime of one MCP connection.

        This coroutine is always run inside a dedicated asyncio.Task
        (_connection_task).  Because *this task* is the one that enters every
        anyio cancel scope (via sse_client / streamablehttp_client), anyio's
        _host_task check is always satisfied when the stack is later closed —
        either in the task's own finally block (normal path) or when the task
        is cancelled from outside (cleanup / reconnect path).

        This avoids the
            RuntimeError: Attempted to exit cancel scope in a different task
        that previously occurred when aclose() was called from a different task
        or from the asyncio async-generator GC finalizer.
        """
        # Capture the stack in a local variable so that if self.exit_stack is
        # overwritten by a concurrent _run_connection (during reconnect), this
        # task's finally block still closes only the resources it opened.
        stack = self.exit_stack = AsyncExitStack()
        tools_changed = self._pending_tool_refresh or asyncio.Event()
        try:
            try:
                await self._do_connect(mcp_server_config, name, tools_changed)
            except Exception as exc:
                if not ready.done():
                    ready.set_exception(exc)
                raise
            else:
                if not ready.done():
                    ready.set_result(None)
            # The initial listing covers changes during the handshake. Consume
            # later notifications here, never inside the SDK's receive loop:
            # that same loop must deliver the tools/list response.
            tools_changed.clear()
            while True:
                await tools_changed.wait()
                # The server may only notify once. Keep retrying until a valid
                # list is published or the connection owner is cancelled.
                delay = _TOOL_REFRESH_INITIAL_DELAY
                while True:
                    tools_changed.clear()
                    try:
                        await self.refresh_tools()
                        break
                    except Exception as exc:
                        logger.warning(
                            "Failed to refresh MCP tools for %s (%s). Retrying in %s s.",
                            name,
                            type(exc).__name__,
                            delay,
                        )
                    previous = self.tools
                    with suppress(TimeoutError):
                        await asyncio.wait_for(tools_changed.wait(), timeout=delay)
                    # A manual refresh may have replaced the list during backoff.
                    if self.tools is not previous:
                        break
                    delay = (
                        _TOOL_REFRESH_INITIAL_DELAY
                        if tools_changed.is_set()
                        else min(_TOOL_REFRESH_MAX_DELAY, delay * 2)
                    )
        finally:
            try:
                await stack.aclose()
            except Exception as e:
                logger.debug(f"Error closing exit stack for {name}: {e}")
            # Clear the instance reference only if it still points to this task's
            # stack; a concurrent reconnect may have already replaced it.
            if self.exit_stack is stack:
                self.exit_stack = None
            # Guard against the task exiting before ready was resolved.
            if not ready.done():
                ready.set_exception(RuntimeError("Connection task exited early"))

    async def connect_to_server(self, mcp_server_config: dict, name: str) -> None:
        """Connect to MCP server by spawning a dedicated owner task.

        The owner task (_connection_task) holds the AsyncExitStack and all
        anyio cancel scopes for the lifetime of this connection.  To disconnect,
        cancel _connection_task — the finally block in _run_connection will call
        aclose() from within the correct task context.

        If `url` parameter exists:
            1. When transport is specified as `streamable_http`, use Streamable HTTP connection.
            2. When transport is specified as `sse`, use SSE connection.
            3. If not specified, default to SSE connection to MCP service.

        An initial connection failure is retried once.  Reconnects already have
        their own bounded retry in call_tool_with_reconnect(), so a reconnect
        attempt only opens one new connection here.

        Args:
            mcp_server_config (dict): Configuration for the MCP server. See https://modelcontextprotocol.io/quickstart/server

        Raises:
            RuntimeError: If the installed mcp SDK is the 2.x line, which this
                client cannot drive.
            Exception: The connection still fails after the initial retry.
        """
        # mcp 2.x renamed Tool.inputSchema to input_schema and takes float
        # timeout seconds instead of timedelta, so the 1.x client code below
        # cannot drive a server on 2.x. Plugin dependencies share this
        # environment and can upgrade mcp past the core pin, so name the
        # version here instead of surfacing a per-server initialization
        # timeout for a cause the log never explains.
        try:
            installed_mcp_version = importlib_metadata.version("mcp")
        except importlib_metadata.PackageNotFoundError:
            installed_mcp_version = None
        if (
            installed_mcp_version is not None
            and Version(installed_mcp_version).major >= 2
        ):
            raise RuntimeError(
                f"Unsupported MCP SDK version: mcp {installed_mcp_version} is "
                "installed; this client drives the mcp 1.x API and cannot use "
                "the mcp 2.x line. MCP servers stay unavailable until a "
                'supported release is installed (pip install "mcp>=1.8.0,<2").'
            )

        self._mcp_server_config = mcp_server_config
        self._server_name = name
        self.active = True

        max_attempts = 1 if self._reconnecting else 2
        for attempt in range(max_attempts):
            ready: asyncio.Future = asyncio.get_running_loop().create_future()

            # Defensively cancel any existing connection task that was not cleaned
            # up before this call (e.g. if connect_to_server is called twice).
            if self._connection_task and not self._connection_task.done():
                self._cancel_connection_task(self._connection_task)
                self._connection_task = None

            self._connection_task = asyncio.create_task(
                self._run_connection(mcp_server_config, name, ready),
                name=f"mcp-conn:{name}",
            )

            try:
                await ready
                return
            except asyncio.CancelledError:
                # Caller was cancelled while waiting — tear down the connection task.
                # cancel() is asynchronous; the task will not finish until the next
                # event-loop iteration, so we track it in _old_connection_tasks so
                # that cleanup() can await it later.
                if self._connection_task and not self._connection_task.done():
                    self._cancel_connection_task(self._connection_task)
                self._connection_task = None
                self.session = None
                raise
            except Exception as exc:
                # _do_connect raised; the connection task's finally block may still
                # be running (e.g. awaiting stack.aclose()).  Track it so that
                # cleanup() can await it, but do NOT cancel it — we want the
                # finally block to finish cleaning up resources naturally.
                if self._connection_task and not self._connection_task.done():
                    self._old_connection_tasks.append(self._connection_task)
                self._connection_task = None
                self.session = None

                if attempt + 1 < max_attempts:
                    logger.warning(
                        f"Initial connection to MCP server {name} failed, retrying once: {exc}"
                    )
                    await asyncio.sleep(1)
                    continue
                raise

    async def _do_connect(
        self, mcp_server_config: dict, name: str, tools_changed: asyncio.Event
    ) -> None:
        """Internal: perform the actual connection inside _run_connection's task."""
        # exit_stack is always set by _run_connection before _do_connect is called.
        assert self.exit_stack is not None
        cfg = _prepare_config(mcp_server_config.copy())

        async def handle_message(message: object) -> None:
            if isinstance(message, mcp.types.ServerNotification) and isinstance(
                message.root, mcp.types.ToolListChangedNotification
            ):
                tools_changed.set()

        def record_log(line: str) -> None:
            # Stdio servers can be very chatty. Bound the dashboard history.
            self.server_errlogs.append(line[:4096])
            del self.server_errlogs[:-100]

        async def logging_callback(
            params: mcp.types.LoggingMessageNotificationParams,
        ) -> None:
            if params.level in ("warning", "error", "critical", "alert", "emergency"):
                record_log(f"[{params.level.upper()}] {params.data}")

        read_timeout = None
        if "url" in cfg:
            read_timeout = timedelta(seconds=cfg.get("session_read_timeout", 60))
            configured_transport = cfg.get("transport") or cfg.get("type")
            transport_type = configured_transport or "streamable_http"
            success, error_msg = await _quick_test_mcp_connection(
                {**cfg, "transport": transport_type}
            )
            # An endpoint that rejects Streamable HTTP's POST may serve legacy
            # SSE via GET instead. Authentication and network errors propagate.
            if (
                not configured_transport
                and not success
                and error_msg.startswith(
                    (
                        "HTTP 400:",
                        "HTTP 404:",
                        "HTTP 405:",
                        "HTTP 406:",
                        "HTTP 415:",
                        "HTTP 422:",
                        "HTTP 501:",
                    )
                )
            ):
                transport_type = "sse"
                success, sse_error = await _quick_test_mcp_connection(
                    {**cfg, "transport": transport_type}
                )
                if not success:
                    error_msg = f"Streamable HTTP: {error_msg}. SSE: {sse_error}"
            if not success:
                raise Exception(error_msg)

            if transport_type != "streamable_http":
                # SSE transport method
                self._streams_context = sse_client(
                    url=cfg["url"],
                    headers=cfg.get("headers", {}),
                    timeout=cfg.get("timeout", 5),
                    sse_read_timeout=cfg.get("sse_read_timeout", 60 * 5),
                )
                read_s, write_s = await self.exit_stack.enter_async_context(
                    self._streams_context,
                )
            else:
                timeout_seconds = cfg.get("timeout", 30)
                sse_read_timeout_seconds = cfg.get("sse_read_timeout", 60 * 5)
                if streamable_http_client_legacy:
                    timeout = timedelta(seconds=timeout_seconds)
                    sse_read_timeout = timedelta(seconds=sse_read_timeout_seconds)
                    self._streams_context = streamable_http_client_legacy(
                        url=cfg["url"],
                        headers=cfg.get("headers", {}),
                        timeout=timeout,
                        sse_read_timeout=sse_read_timeout,
                        terminate_on_close=cfg.get("terminate_on_close", True),
                    )
                elif streamable_http_client:
                    http_client = await self.exit_stack.enter_async_context(
                        httpx.AsyncClient(
                            headers=cfg.get("headers", {}),
                            timeout=httpx.Timeout(
                                timeout_seconds,
                                read=sse_read_timeout_seconds,
                            ),
                            follow_redirects=True,
                        ),
                    )
                    self._streams_context = streamable_http_client(
                        url=cfg["url"],
                        http_client=http_client,
                        terminate_on_close=cfg.get("terminate_on_close", True),
                    )
                else:
                    raise RuntimeError(
                        "Streamable HTTP transport is not available in the installed MCP library version."
                    )
                read_s, write_s, _ = await self.exit_stack.enter_async_context(
                    self._streams_context,
                )

        else:
            validate_mcp_stdio_config(cfg)
            cfg = _prepare_stdio_env(cfg)
            server_params = mcp.StdioServerParameters(
                **cfg,
            )

            errlog = LogPipe(
                level=logging.INFO,
                logger=logger,
                identifier=f"MCPServer-{name}",
                callback=record_log,
            )
            self.exit_stack.callback(errlog.close)
            read_s, write_s = await self.exit_stack.enter_async_context(
                mcp.stdio_client(
                    server_params,
                    errlog=errlog,  # type: ignore
                ),
            )

        session = await self.exit_stack.enter_async_context(
            mcp.ClientSession(
                read_s,
                write_s,
                read_timeout_seconds=read_timeout,
                logging_callback=logging_callback,
                message_handler=handle_message,
            ),
        )
        # Manual refresh must not issue tools/list before the handshake completes.
        await session.initialize()
        self.session = session

    async def refresh_tools(self) -> None:
        """Apply the session read deadline to refreshes, including stdio."""
        cfg = _prepare_config(self._mcp_server_config or {})
        async with asyncio.timeout(cfg.get("session_read_timeout", 60)):
            await self.list_tools_and_save()

    async def list_tools_and_save(self) -> mcp.ListToolsResult:
        """Refresh the cached list only after registration succeeds.

        Returns:
            The tool list from the active session.

        Raises:
            ValueError: The session is unavailable or changed during discovery.
        """
        async with self._tools_lock:
            session = self.session
            if session is None:
                raise ValueError("MCP client is not connected")
            response = await session.list_tools()
            if self.session is not session:
                raise ValueError("MCP session changed during tool discovery")
            if self.on_tools_changed is not None:
                await self.on_tools_changed(response.tools)
            self.tools = response.tools
            self._pending_tool_refresh = None
            return response

    def _cancel_connection_task(self, task: asyncio.Task) -> None:
        """Cancel a connection owner task and track it until it finishes."""
        # Prune already-finished tasks to avoid accumulating references over
        # many reconnections in a long-running process.
        self._old_connection_tasks = [
            t for t in self._old_connection_tasks if not t.done()
        ]
        if task.done():
            return
        task.cancel()
        self._old_connection_tasks.append(task)

    async def _reconnect(self) -> None:
        """Reconnect to the MCP server using the stored configuration.

        Cancels the current _connection_task (which owns the exit_stack and all
        anyio cancel scopes) and starts a fresh one.  Because each connection
        task enters and exits its own anyio cancel scope, there is no
        cross-task cancel-scope violation and no GC finalizer surprise.

        Uses asyncio.Lock to ensure thread-safe reconnection in concurrent environments.

        Raises:
            Exception: raised when reconnection fails
        """
        async with self._reconnect_lock:
            if not self.active:
                return
            if self._reconnecting:
                logger.debug(
                    f"MCP Client {self._server_name} is already reconnecting, skipping"
                )
                return

            if not self._mcp_server_config or not self._server_name:
                raise Exception("Cannot reconnect: missing connection configuration")

            self._reconnecting = True
            try:
                logger.info(
                    f"Attempting to reconnect to MCP server {self._server_name}..."
                )

                # Cancel the old connection task.  Its finally block will call
                # exit_stack.aclose() from within the correct task context, so
                # anyio cancel scopes are exited cleanly without triggering the
                # GC-finalizer busy-spin bug.
                if self._connection_task and not self._connection_task.done():
                    self._cancel_connection_task(self._connection_task)
                self._connection_task = None
                self.session = None

                # A handshake does not validate the previous session's tools.
                # Block dispatch until the new connection publishes its list.
                self._pending_tool_refresh = asyncio.Event()
                await self.connect_to_server(self._mcp_server_config, self._server_name)
                await self.refresh_tools()

                logger.info(
                    f"Successfully reconnected to MCP server {self._server_name}"
                )
            except Exception as e:
                logger.error(
                    f"Failed to reconnect to MCP server {self._server_name}: {e}"
                )
                raise
            finally:
                self._reconnecting = False
                # Reuse the connection owner's retry loop if initial discovery
                # or registration failed, even without a list_changed notification.
                if self.session is None:
                    self._pending_tool_refresh = None
                elif self._pending_tool_refresh is not None:
                    self._pending_tool_refresh.set()

    async def call_tool_with_reconnect(
        self,
        tool_name: str,
        arguments: dict,
        read_timeout_seconds: timedelta,
        *,
        tool: "MCPTool | None" = None,
    ) -> mcp.types.CallToolResult:
        """Call MCP tool with automatic reconnection on failure, max 2 retries.

        Args:
            tool_name: tool name
            arguments: tool arguments
            read_timeout_seconds: read timeout
            tool: Registration to recheck before dispatch and after reconnecting.

        Returns:
            MCP tool call result

        Raises:
            ValueError: MCP session is not available
            anyio.ClosedResourceError: raised after reconnection failure
        """
        last_reconnectable: BaseException | None = None

        def unavailable() -> bool:
            return (
                not self.active
                or self._pending_tool_refresh is not None
                or (tool is not None and (tool.retired or not tool.active))
            )

        async def _reconnect_before_retry(retry_state: RetryCallState) -> None:
            if unavailable():
                return
            # Log, then reconnect outside the retry predicate so that a failing
            # reconnect never masquerades as a retryable tool error.
            before_sleep_log(logger, logging.WARNING)(retry_state)
            try:
                await self._reconnect()
            except Exception:
                logger.exception(
                    "MCP reconnect before retry failed for tool %s.", tool_name
                )

        @retry(
            retry=retry_if_exception(_is_mcp_reconnect_error),
            stop=stop_after_attempt(2),
            wait=wait_exponential(multiplier=1, min=1, max=3),
            before_sleep=_reconnect_before_retry,
            reraise=True,
        )
        async def _call_with_retry():
            nonlocal last_reconnectable
            if unavailable():
                return mcp.types.CallToolResult(
                    isError=True,
                    content=[
                        mcp.types.TextContent(type="text", text="MCP tool unavailable.")
                    ],
                )
            if not self.session:
                # The session disappeared (e.g. a failed reconnect cleared it).
                # Surface the original tool error instead of a bare ValueError.
                if last_reconnectable is not None:
                    raise last_reconnectable
                raise ValueError("MCP session is not available for MCP function tools.")

            try:
                return await self.session.call_tool(
                    name=tool_name,
                    arguments=arguments,
                    read_timeout_seconds=read_timeout_seconds,
                )
            except Exception as exc:
                if _is_mcp_reconnect_error(exc):
                    last_reconnectable = exc
                raise

        if not self.session and not unavailable():
            # A previous call may have exhausted its retry after clearing the
            # session. Try one reconnect before rejecting the next tool call.
            try:
                await self._reconnect()
            except Exception:
                if last_reconnectable is not None:
                    raise last_reconnectable
                raise

        return await _call_with_retry()

    async def cleanup(self) -> None:
        """Clean up resources by cancelling the connection owner task."""
        # Invalidate in-flight discovery and retries held by old tool wrappers.
        self.active = False
        self.session = None
        self._mcp_server_config = None
        self._pending_tool_refresh = None
        self.on_tools_changed = None
        # Cancel current and any old connection tasks via the shared helper so
        # all cancellation + tracking behaviour goes through one code path.
        if self._connection_task:
            self._cancel_connection_task(self._connection_task)
            self._connection_task = None

        if self._old_connection_tasks:
            pending = [t for t in self._old_connection_tasks if not t.done()]
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)
            self._old_connection_tasks.clear()

        # Set running_event to unblock any waiting tasks
        self.running_event.set()


class MCPTool(FunctionTool, Generic[TContext]):
    """A function tool that calls an MCP service."""

    @staticmethod
    def server_namespace(server_name: str) -> str:
        """Build the server segment of an MCP function name.

        Args:
            server_name: Original key in the MCP server configuration.

        Returns:
            A readable ASCII segment or a stable six-letter hash.
        """
        if (
            re.fullmatch(r"[A-Za-z0-9]+(?:[-_][A-Za-z0-9]+)*", server_name)
            and len(server_name) <= 40
        ):
            return server_name
        digest = hashlib.sha256(server_name.encode()).digest()
        value = int.from_bytes(digest[:8], "big")
        letters = []
        for _ in range(6):
            value, letter = divmod(value, 26)
            letters.append(chr(ord("a") + letter))
        return "".join(letters)

    def __init__(
        self,
        mcp_tool: mcp.Tool,
        mcp_client: MCPClient,
        mcp_server_name: str,
        **kwargs,
    ) -> None:
        prefix = f"mcp__{self.server_namespace(mcp_server_name)}__"
        limit = 64 - len(prefix)
        tool_name = re.sub(r"[^A-Za-z0-9_-]+", "_", mcp_tool.name)
        # Preserve the original MCP name for dispatch. Hash lossy aliases so
        # their spelling doesn't depend on which other tools are connected.
        if not tool_name or tool_name != mcp_tool.name or len(tool_name) > limit:
            suffix = hashlib.sha256(mcp_tool.name.encode()).hexdigest()[:12]
            stem = tool_name.strip("_") or "tool"
            tool_name = f"{stem[: limit - len(suffix) - 1]}_{suffix}"
        super().__init__(
            name=f"{prefix}{tool_name}",
            description=mcp_tool.description or "",
            parameters=_normalize_mcp_input_schema(mcp_tool.inputSchema),
        )
        self.mcp_tool = mcp_tool
        self.mcp_client = mcp_client
        self.mcp_server_name = mcp_server_name
        # Unlike the user-controlled active flag, retirement is permanent.
        self.retired = False

    async def call(
        self, context: ContextWrapper[TContext], **kwargs
    ) -> mcp.types.CallToolResult:
        return await self.mcp_client.call_tool_with_reconnect(
            tool_name=self.mcp_tool.name,
            arguments=kwargs,
            read_timeout_seconds=timedelta(seconds=context.tool_call_timeout),
            tool=self,
        )
