# Agent

用会话 Agent 继续用户正在进行的对话。要让模型单独完成一个任务，并限制它可以使用的工具，创建独立 Agent。

下面两个示例可以分别替换[术语解释插件](../ai.md)的 `main.py`。在 `metadata.yaml` 中申请同一项权限。

```yaml
capabilities:
  required:
    - id: agent.run
```

## 调用会话 Agent {#run-session-agent}

发送 `/recap`，让当前会话的 Agent 总结已有对话。将处理中的事件传给 `source_event`，AstrBot 就能确定会话和触发消息。

```python
from astrbot_plugin import MessageEvent, Star, on
from astrbot_plugin.agents import PlainInput


class Main(Star):
    @on.command("recap")
    async def recap(self, event: MessageEvent) -> None:
        run = await self.context.agent.run_turn(
            source_event=event,
            input_message=[PlainInput("用三句话总结我们之前的对话。")],
            send_to_user=True,
        )
        await run.result()
```

**一条回复只交给一方发送。** 示例显式传入 `send_to_user=True`。AstrBot 接受这一轮后负责投递，并跳过这条消息的默认模型回复。处理器只等待完成，避免再次返回 `result.text`。

默认值是 `send_to_user=False`。此时插件可通过 `result = await run.result()` 取得结果并自行处理。这一轮仍会保存到对话历史，原消息的默认模型回复规则保持不变。

## 创建带专用工具的独立 Agent {#build-agent}

配置支持工具调用的聊天模型，重载以下插件并发送 `/quote`。Agent 可以调用 `lookup_price` 查询单价，再算出两杯茶的总价。这个工具只给当前 Agent 使用，无需 `llm.tool.register`。

```python
from astrbot_plugin import Star, on
from astrbot_plugin.agents import PlainInput, TurnStatus


async def lookup_price(drink: str) -> str:
    """Return the unit price of a drink in USD."""
    return {"tea": "$3", "coffee": "$4"}.get(drink.casefold(), "Unknown drink")


class Main(Star):
    @on.command("quote")
    async def quote(self) -> str:
        agent = await self.context.agent.create(
            system_prompt="Call lookup_price with tea or coffee to get unit prices.",
            tools=[lookup_price],
        )
        async with agent:
            run = await agent.run_turn(
                input_message=[PlainInput("两杯茶多少钱？")],
            )
            result = await run.result()
        if result.status == TurnStatus.COMPLETED and result.text:
            return result.text
        return "未能取得报价。"
```

独立 Agent 从空历史开始，不继承会话的人格或工具，也没有消息投递目标。示例由指令返回最终文本。退出 `async with` 时会关闭 Agent 并释放私有工具。需要追问时，在同一个代码块里继续调用 `agent.run_turn()`。

## 读取运行事件 {#runtime-events}

`run_turn()` 返回 `AgentRun`。只关心最终回复时等待 `run.result()`。需要跟踪过程时，在运行期间用 `async for item in run.events():` 消费事件。取消运行用 `await run.cancel()`。

参阅 [Agent 服务](https://astrbotdevs.github.io/astrbot-plugin-sdk/ref/agents/)、[Agent 运行](https://astrbotdevs.github.io/astrbot-plugin-sdk/ref/run/)和[注册工具](./tools.md)。
