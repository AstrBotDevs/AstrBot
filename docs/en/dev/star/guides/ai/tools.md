# Tools

## Defining Tools

Tools enable large language models to invoke external capabilities.

```py
from pydantic import Field
from pydantic.dataclasses import dataclass

# Before AstrBot v4.30.0:
# from astrbot.core.agent.run_context import ContextWrapper
# from astrbot.core.agent.tool import FunctionTool, ToolExecResult
# from astrbot.core.astr_agent_context import AstrAgentContext
from astrbot.api import FunctionTool, ToolExecResult
from astrbot.api.agents import AstrAgentContext, ContextWrapper


@dataclass
class BilibiliTool(FunctionTool[AstrAgentContext]):
    name: str = "bilibili_videos"  # Tool name
    description: str = "A tool to fetch Bilibili videos."  # Tool description
    parameters: dict = Field(
        default_factory=lambda: {
            "type": "object",
            "properties": {
                "keywords": {
                    "type": "string",
                    "description": "Keywords to search for Bilibili videos.",
                },
            },
            "required": ["keywords"],
        }
    )

    async def call(
        self, context: ContextWrapper[AstrAgentContext], **kwargs
    ) -> ToolExecResult:
        return "1. Video Title: How to Use AstrBot\nVideo Link: xxxxxx"
```

## Registering Tools with AstrBot

Once a Tool is defined, if you want it to be automatically invoked during user conversations, register it in your plugin's `__init__` method:

```py
class MyPlugin(Star):
    def __init__(self, context: Context):
        super().__init__(context)
        # >= v4.5.1:
        self.context.add_llm_tools(BilibiliTool())
```

> [!NOTE]
> To toggle registered tools at runtime, use the async methods (`>= v4.27.3`):
> `await self.context.activate_llm_tool_async("bilibili_videos")` and `await self.context.deactivate_llm_tool_async("bilibili_videos")`. (The synchronous `activate_llm_tool` / `deactivate_llm_tool` methods are deprecated.)

> [!WARNING]
> `context.register_llm_tool()` is deprecated. Do not use it in new plugins.
>
> If you must use it for legacy compatibility, `func_args` must be a **list of dicts** in this format:
> ```py
> func_args = [{"type": "string", "name": "arg_name", "description": "..."}, ...]
> ```
> Passing a list of strings or any other format will raise `AttributeError: 'str' object has no attribute 'pop'`.

### Registering Tools via Decorator

Alternatively, you can use the `@filter.llm_tool` decorator to define and register a tool in one step. Make sure to follow the exact format below, including the docstring — AstrBot parses the docstring to generate the parameter schema:

```py
@filter.llm_tool(name="get_weather")  # If name is omitted, the function name is used
async def get_weather(self, event: AstrMessageEvent, location: str) -> str:
    """Get weather information.

    Args:
        location(string): The location to query
    """
    resp = await self.fetch_weather(location)
    # Returning a str feeds the result back to the LLM for its next response;
    # you may also `yield event.plain_result(...)` to message the user directly.
    return f"Weather in {location}: {resp}"
```

In `location(string): The location to query`, `location` is the parameter name, `string` is the type, and the remainder is the description.

Supported JSON Schema types: `string`, `number`, `object`, `boolean`, `array` (Python aliases `str`, `int`, `float`, `bool`, `dict`, `list` are automatically mapped; **do not write `integer`**—it raises `ValueError` at load time). Since `v4.5.7`, single-level `array[T]` element subtypes are supported (e.g. `array[string]`; nested `array[array[string]]` or `Optional[str]` is not supported).

> [!WARNING]
> **Key `@filter.llm_tool` Constraints**:
>
> 1. **Required `Args:` docstring**: `@filter.llm_tool` builds schemas strictly from docstring `Args:` (ignoring Python type annotations and any `parameters=` kwarg). Missing/invalid `Args:` drops arguments silently or raises `ValueError` on load.
> 2. **No JSON Schema `"required"` emitted**: The LLM may omit parameters, so give handler arguments sensible defaults or use `@dataclass` `FunctionTool` + `add_llm_tools()` for strict Draft 2020-12 validation and `"required"`.
> 3. **Multiple messages**: Multiple `yield` statements in an `@filter.llm_tool` handler keep only the last item. To send multiple messages to the user, call `await event.send(...)` and `return` a summary `str` for the LLM.

## Managing Tools & Dynamic MCP Servers (`FunctionToolManager`)

Access all registered tools and MCP servers via `self.context.get_llm_tool_manager()` (since `v4.30.0`, MCP tool names follow `mcp__<server>__<tool>`):

```python
from astrbot.api import ToolSet

tool_mgr = self.context.get_llm_tool_manager()

# Note: get_full_tool_set() includes active=False tools—filter before passing to an LLM!
active_tools = ToolSet([t for t in tool_mgr.get_full_tool_set() if t.active])

# Dynamically enable a remote Streamable HTTP / SSE MCP server (in-memory; does not persist to mcp_server.json)
await tool_mgr.enable_mcp_server(
    name="my_mcp",
    config={
        "url": "https://example.com/mcp",
        "transport": "streamable_http",  # "streamable_http" | "sse"; auto-falls back if omitted
        "headers": {"Authorization": "Bearer TOKEN"},
        "timeout": 30,
    },
)

# Or enable a local Stdio MCP server (command must be in the allowlist: python/node/npx/uv/uvx; shells and -c/-e rejected)
await tool_mgr.enable_mcp_server(
    name="local_mcp",
    config={"command": "uv", "args": ["run", "server.py"], "env": {"API_KEY": "..."}},
)

# Inspect read-only runtime state
rt = tool_mgr.mcp_server_runtime_view.get("my_mcp")
if rt:
    tool_names = [t.name for t in rt.client.tools]

# ALWAYS pass `name`—calling disable_mcp_server() with name=None disconnects ALL MCP servers!
await tool_mgr.disable_mcp_server(name="my_mcp", timeout=10)
```

