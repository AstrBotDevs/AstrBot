# 工具

<!--@include: ../../../_shared/ai/tools.md#intro-->

在[示例插件](../ai.md)的 `metadata.yaml` 中申请工具注册权限。

```yaml
capabilities:
  required:
    - id: llm.tool.register
```

将 `main.py` 替换为以下内容。SDK 根据类型注解生成参数定义，`Annotated` 的第二个参数向模型说明单位。

```python
from typing import Annotated

from astrbot_plugin import Star, on


class GlossaryPlugin(Star):
    @on.tool(
        name="demo_miles_to_km",
        description="Convert a distance in miles to kilometers.",
    )
    async def miles_to_km(self, miles: Annotated[float, "Distance in miles"]) -> float:
        return miles * 1.609344
```

<!--@include: ../../../_shared/ai/tools.md#test-tool-->

- 工具使用异步方法，返回字符串、数字等 JSON 值。需要给模型返回结构化数据时可用字典。
- 要读取调用来源，在 `self` 后面加上 `call: ToolCallContext`，从 `astrbot_plugin.tools` 导入该类型。SDK 会注入这个参数。使用前先判断 `call.event` 是否为 `None`。

## 在运行时管理工具 {#runtime-tools}

如果工具只在特定任务期间可用，保存 `register()` 返回的引用，用它注销工具。下面的片段放在异步处理器内执行，需要同时授予 `llm.tool.register` 和 `models.chat`。使用此方式时移除同名的静态工具，并避免并发注册相同名称。

```python
async def demo_miles_to_km(miles: float) -> float:
    """Convert a distance in miles to kilometers."""
    return miles * 1.609344


ref = await self.context.tools.register(tool=demo_miles_to_km)
try:
    reply = await self.context.models.chat(
        input="Use the conversion tool to convert 20 miles to kilometers.",
        tools=(ref.name,),
    )
    for call in reply.tool_calls:
        self.logger.info("Requested tool: %s", call.name)
finally:
    await self.context.tools.unregister(tool=ref)
```

这里直接调用 [`models.chat()`](./models.md#chat-models)，只记录模型请求的工具名。若要实际执行工具并把结果继续交给模型，使用 [Agent](./agent.md)。

## 把工具写成类 {#tool-class}

如果想把参数定义和实现放在一起，可以继承 `Tool`。把下面的类放在插件类之前，在上面的注册示例中将 `tool=demo_miles_to_km` 改为 `tool=MilesToKm()`。

```python
from astrbot_plugin.tools import Tool, ToolParam


class MilesToKm(Tool):
    name = "demo_miles_to_km"
    description = "Convert miles to kilometers."
    params = (ToolParam(name="miles", type="number", description="Distance in miles"),)

    async def call(self, miles: float) -> float:
        return miles * 1.609344
```

省略 `params` 时，SDK 根据 `call()` 的类型注解推导参数，支持 `str`、`int`、`float` 和 `bool`。有默认值的参数为可选项。只给[独立 Agent](./agent.md#build-agent) 使用时，直接传入 `tools=[MilesToKm()]`，无需全局注册。
