# 工具

<!--@include: ../../../_shared/ai/tools.md#intro-->

用以下代码替换[术语解释插件](../ai.md)的 `main.py`。`@filter.llm_tool` 从文档字符串的 `Args:` 部分提取参数名、类型和说明。

```python
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.star import Star


class GlossaryPlugin(Star):
    @filter.llm_tool(name="demo_miles_to_km")
    async def miles_to_km(self, event: AstrMessageEvent, miles: float) -> str:
        """Convert a distance in miles to kilometers.

        Args:
            miles(number): Distance in miles.
        """
        return str(miles * 1.609344)
```

<!--@include: ../../../_shared/ai/tools.md#test-tool-->

模型会收到工具返回的字符串。在参数说明中使用 `number` 表示数值。若省略装饰器的 `name`，工具名默认为函数名。

支持的参数类型有 `string`, `number`, `object`, `boolean`, `array`。在 v4.5.7 之后，支持对 `array` 类型参数指定子类型，例如 `array[string]`。

> [!WARNING]
> **`Args:` 段是必须的，且格式不能写错。**
>
> `@filter.llm_tool` 装饰器通过解析函数的 docstring 来生成工具的参数 schema，**不会**读取函数签名中的类型注解。如果 docstring 缺少 `Args:` 段，或格式不符合 `参数名(类型): 描述` 的规范，框架生成的参数 schema 将为空，LLM 传入的参数会被静默丢弃，最终导致函数因缺少参数而报错。
>
> 此外，装饰器**不支持**通过 `parameters=...` 显式传入参数 schema，该写法会被忽略。如需手动控制 schema，请使用下方的 `@dataclass` + `add_llm_tools()` 方式。

## 在运行时管理工具 {#runtime-tools}

在异步方法或协程中动态控制已注册工具的启用状态时，请使用异步方法（同步方法 `activate_llm_tool()` 与 `deactivate_llm_tool()` 已标记为弃用）：

```py
activated = await self.context.activate_llm_tool_async("demo_miles_to_km")
deactivated = await self.context.deactivate_llm_tool_async("demo_miles_to_km")
```

## 定义 Tool

需要直接编写 JSON Schema 时，可以继承 `FunctionTool`。下面的示例返回一条固定的视频搜索结果。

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

如果希望用户在对话中使用这个工具，可以在插件的 `__init__` 方法中调用 `add_llm_tools()` 进行注册。

```py
from astrbot.api.star import Context, Star


class MyPlugin(Star):
    def __init__(self, context: Context):
        super().__init__(context)
        # >= v4.5.1 使用：
        self.context.add_llm_tools(BilibiliTool())

        # < v4.5.1 之前使用：
        # tool_mgr = self.context.provider_manager.llm_tools
        # tool_mgr.func_list.append(BilibiliTool())
```

> [!WARNING]
> `context.register_llm_tool()` 已被弃用，请勿在新插件中使用。
>
> 如需通过该方法注册（旧插件兼容），`func_args` 必须是 **字典列表**，格式为：
> ```py
> func_args = [{"type": "string", "name": "arg_name", "description": "参数描述"}, ...]
> ```
> 传入字符串列表或其他格式会导致 `AttributeError: 'str' object has no attribute 'pop'`。
