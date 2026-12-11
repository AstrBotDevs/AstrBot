# 工具

## 定义 Tool

Tool 是大语言模型调用外部工具的能力。

```py
from pydantic import Field
from pydantic.dataclasses import dataclass

# AstrBot v4.30.0 之前的导入方式：
# from astrbot.core.agent.run_context import ContextWrapper
# from astrbot.core.agent.tool import FunctionTool, ToolExecResult
# from astrbot.core.astr_agent_context import AstrAgentContext
from astrbot.api import FunctionTool, ToolExecResult
from astrbot.api.agents import AstrAgentContext, ContextWrapper


@dataclass
class BilibiliTool(FunctionTool[AstrAgentContext]):
    name: str = "bilibili_videos"  # 工具名称
    description: str = "A tool to fetch Bilibili videos."  # 工具描述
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
        return "1. 视频标题：如何使用AstrBot\n视频链接：xxxxxx"
```

## 注册 Tool 到 AstrBot

在上面定义好 Tool 之后，如果你需要实现的功能是让用户在使用 AstrBot 进行对话时自动调用该 Tool，那么你需要在插件的 __init__ 方法中将 Tool 注册到 AstrBot 中：

```py
class MyPlugin(Star):
    def __init__(self, context: Context):
        super().__init__(context)
        # >= v4.5.1 使用：
        self.context.add_llm_tools(BilibiliTool())
```

> [!NOTE]
> 如需在运行时动态启用或停用已注册的工具，请使用异步方法（`>= v4.27.3`）：
> `await self.context.activate_llm_tool_async("bilibili_videos")` 与 `await self.context.deactivate_llm_tool_async("bilibili_videos")`。（同步版 `activate_llm_tool` / `deactivate_llm_tool` 已废弃。）

> [!WARNING]
> `context.register_llm_tool()` 已被弃用，请勿在新插件中使用。
>
> 如需通过该方法注册（旧插件兼容），`func_args` 必须是 **字典列表**，格式为：
> ```py
> func_args = [{"type": "string", "name": "arg_name", "description": "参数描述"}, ...]
> ```
> 传入字符串列表或其他格式会导致 `AttributeError: 'str' object has no attribute 'pop'`。

### 通过装饰器定义 Tool 和注册 Tool

除了上述的通过 `@dataclass` 定义 Tool 的方式之外，你也可以使用装饰器的方式注册 tool 到 AstrBot。请务必按照以下格式编写一个工具（包括函数注释，AstrBot 会解析该函数注释，请务必将注释格式写对）：

```py
@filter.llm_tool(name="get_weather")  # 如果 name 不填，将使用函数名
async def get_weather(self, event: AstrMessageEvent, location: str) -> str:
    """获取天气信息。

    Args:
        location(string): 地点
    """
    resp = await self.fetch_weather(location)
    # 返回 str 时，结果会回传给 LLM 用于总结回复；
    # 若希望直接给用户发消息，也可以改为 `yield event.plain_result(...)`。
    return f"{location} 天气：{resp}"
```

在 `location(string): 地点` 中，`location` 是参数名，`string` 是参数类型，`地点` 是参数描述。

支持的 JSON Schema 类型有 `string`、`number`、`object`、`boolean`、`array`（同时也兼容常见 Python 类型别名 `str`、`int`、`float`、`bool`、`dict`、`list`；**不要写 `integer`**，加载时会抛 `ValueError`）。在 `v4.5.7` 之后，支持单层 `array[T]` 元素子类型（如 `array[string]`，不支持嵌套如 `array[array[string]]` 或 `Optional[str]`）。

> [!WARNING]
> **有参数时，`Args:` 段是必须的，且需注意三点约束**：
>
> 1. **`Args:` 必填且格式严格**：`@filter.llm_tool` 仅通过 docstring 生成 schema，不读取函数签名注解。缺少或写错 `Args:` 会导致参数被静默丢弃或加载时抛 `ValueError`；同时不支持在装饰器上直接传 `parameters=...`。
> 2. **不会生成 JSON Schema `"required"`**：模型调用时可能省略部分参数，建议给方法参数设置默认值；若需要严格校验 `"required"` 或复杂 Draft 2020-12 Schema，请改用上方的 `@dataclass` `FunctionTool` + `add_llm_tools()`。
> 3. **多条消息请用 `await event.send(...)`**：在 `@filter.llm_tool` 中多次 `yield` 只会保留最后一条；如需向用户发送多条消息，请调用 `await event.send(...)` 并 `return` 一段摘要字符串给 LLM。

## 管理工具集与动态接入 MCP（`FunctionToolManager`）

通过 `self.context.get_llm_tool_manager()` 可访问所有已注册工具与 MCP 服务器（自 `v4.30.0` 起 MCP 工具统一命名为 `mcp__<server>__<tool>`）：

```python
from astrbot.api import ToolSet

tool_mgr = self.context.get_llm_tool_manager()

# 注意：get_full_tool_set() 包含 active=False 的未激活工具，传给模型前建议过滤
active_tools = ToolSet([t for t in tool_mgr.get_full_tool_set() if t.active])

# 动态连接远程 Streamable HTTP / SSE MCP 服务器（不自动写入 mcp_server.json）
await tool_mgr.enable_mcp_server(
    name="my_mcp",
    config={
        "url": "https://example.com/mcp",
        "transport": "streamable_http",  # 可选 "streamable_http" | "sse"；省略则自动回退
        "headers": {"Authorization": "Bearer TOKEN"},
        "timeout": 30,
    },
)

# 或连接本地 Stdio MCP 服务器（command 须在白名单内，如 python/node/npx/uv/uvx；禁止 shell 与 -c/-e）
await tool_mgr.enable_mcp_server(
    name="local_mcp",
    config={"command": "uv", "args": ["run", "server.py"], "env": {"API_KEY": "..."}},
)

# 查看运行时只读状态
rt = tool_mgr.mcp_server_runtime_view.get("my_mcp")
if rt:
    tool_names = [t.name for t in rt.client.tools]

# 停用时务必传入 name！省略 name（name=None）会断开全部运行中的 MCP 服务器
await tool_mgr.disable_mcp_server(name="my_mcp", timeout=10)
```

