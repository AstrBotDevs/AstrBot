# Agent

<!--@include: ../../../_shared/ai/agent.md#intro-->

下面两个示例可以分别替换[术语解释插件](../ai.md)的 `main.py`。在 `metadata.yaml` 中申请同一项权限。

```yaml
capabilities:
  required:
    - id: agent.run
```

<!--@include: ../../../_shared/ai/agent.md#recap-->

```python
from astrbot_plugin import MessageEvent, Star, on
from astrbot_plugin.agents import PlainInput


class GlossaryPlugin(Star):
    @on.command("recap")
    async def recap(self, event: MessageEvent) -> None:
        run = await self.context.agent.run_turn(
            source_event=event,
            input_message=[PlainInput("用三句话总结我们之前的对话。")],
            send_to_user=True,
        )
        await run.result()
```

<!--@include: ../../../_shared/ai/agent.md#delivery-->

需要取得待发送的消息时，传入 `send_to_user=False`，在 [运行事件](#runtime-events)中读取 `output.ready`。通过 `from astrbot_plugin.agents import chain_from_content` 导入转换函数，使用 `chain_from_content(item.payload.content)` 构造消息链。根据 `item.payload.target_umo` 选择[发送目标](../send-message.md)，主动发送需要 `message.send`。

在 `run_turn()` 中传入 `metadata` 可以让[事件钩子](../hooks.md)通过 `event.get_extra("agent_metadata")` 读取 JSON 格式的业务信息。`follow_up()` 不继承这些信息。需要传入新的标记时，使用 `conversation_id` 再次调用 `run_turn()`。

<!--@include: ../../../_shared/ai/agent.md#continue-turn-->

<!--@include: ../../../_shared/ai/agent.md#runtime-events-->

<!--@include: ../../../_shared/ai/agent.md#custom-agent-->

提供私有工具无需申请 `llm.tool.register`。

```python
from astrbot_plugin import Star, on
from astrbot_plugin.agents import PlainInput, TurnStatus


async def lookup_price(drink: str) -> str:
    """Return the unit price of a drink in USD."""
    return {"tea": "$3", "coffee": "$4"}.get(drink.casefold(), "Unknown drink")


class GlossaryPlugin(Star):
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

### 继续追问 {#independent-follow-up}

想让 Agent 记住刚才的报价，可以在 `async with agent:` 里、第一次 `result = await run.result()` 后追加下面的代码。例子沿用前一次的工具和上下文。

```python
if result.status == TurnStatus.COMPLETED:
    follow = await run.follow_up(
        input_message=[PlainInput("What if I add a coffee?")]
    )
    result = await follow.result()
if result.error is not None:
    self.logger.warning("Quote failed: %s", result.error.code)
```

`agent.create()` 默认使用宿主选中的模型，每轮最多执行 30 步。传入 `provider_id` 可以选定模型，`max_steps` 可以调整步数上限。设置 `persistent=True` 时，宿主会保存历史，可以通过 `agent.conversation_id` 读取 ID。默认不持久化，关闭后无法继续使用这个句柄。

要让普通对话也能使用同一个工具，请先[注册工具](./tools.md)，再把已注册的工具名传给 `tools`。
