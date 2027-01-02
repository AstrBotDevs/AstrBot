# Agent

<!--@include: ../../../_shared/ai/agent.md#intro-->

下面两个完整示例可以分别替换[术语解释插件](../ai.md)的 `main.py`。其他片段放在异步处理器中。

<!--@include: ../../../_shared/ai/agent.md#recap-->

```python
from astrbot.api.agents import PlainInput
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.star import Star


class GlossaryPlugin(Star):
    @filter.command("recap")
    async def recap(self, event: AstrMessageEvent) -> None:
        run = await self.context.agent.run_turn(
            umo=event.unified_msg_origin,
            source_event=event,
            input_message=[PlainInput(text="用三句话总结我们之前的对话。")],
            send_to_user=True,
        )
        await run.result()
```

<!--@include: ../../../_shared/ai/agent.md#delivery-->

`session_id` 是 `conversation_id` 的旧别名，使用时会触发 `DeprecationWarning`。两者同时传入且值不同时会抛出 `ValueError`。

由 `run_turn()`、定时任务、后台任务和子代理结果回传产生的程序化 turn 属于内部唤醒（wakeup），不会激活 `AdapterMessageEvent` 插件处理器或指令处理器（`@filter.event_message_type` / `@filter.command`）。需要感知这些 turn 时，请使用 Agent hooks，例如 `OnWaitingLLMRequestEvent`、`OnLLMRequestEvent` 或 `OnAgentBeginEvent`，并参考[向 hooks 传递 metadata](#向-hooks-传递-metadata)。

### 向 hooks 传递 metadata

可以通过 `metadata` 传入业务标记，让已有 hooks 识别插件触发的这一轮：

```py
run = await self.context.agent.run_turn(
    umo=event.unified_msg_origin,
    input_message=[PlainInput(text="请简短地问候用户。")],
    send_to_user=True,
    metadata={
        "private_companion": {
            "kind": "proactive_message",
            "attempt_id": "check-in-001",
        }
    },
)
```

在已有 hook 中，从该 hook 收到的 wakeup event 读取 metadata：

```py
metadata = event.get_extra("agent_metadata", {})
companion = metadata.get("private_companion", {})
```

请使用插件自己的命名空间和 JSON 兼容值。Metadata 会在 hooks 执行前复制到 `event.get_extra("agent_metadata")`，不会自动加入模型提示词或历史；需要传给模型的上下文应通过 hook 显式添加。

Metadata 默认为 `{}`，不会从 `source_event` 或 `follow_up()` 继承。后续 turn 需要 metadata 时，请指定目标 `conversation_id` 调用 `run_turn()`。

### 收集待发送消息

使用默认设置时，可以通过 `run.events()` 收集待发送消息，再由插件处理和发送。以下示例在消息处理器中直接回复当前事件，并将发往其他聊天的消息发送到各自的目标。

```py
from astrbot.api.agents import PlainInput, TurnStatus, chain_from_content

run = await self.context.agent.run_turn(
    umo=event.unified_msg_origin,
    input_message=[PlainInput(text="请生成视频分析摘要。")],
    send_to_user=False,
)
outputs = []
async for agent_event in run.events():
    if agent_event.type == "output.ready":
        outputs.append(agent_event.payload)

result = await run.result()
if result.status == TurnStatus.COMPLETED:
    # Review or transform the outputs before sending.
    for output in outputs:
        chain = chain_from_content(output.content)
        if output.target_umo == event.unified_msg_origin:
            await event.send(chain)
        else:
            await self.context.send_message(output.target_umo, chain)
```

`output.ready` 的 payload 类型为 `OutputReady`：

| 字段 | 含义 |
| --- | --- |
| `target_umo` | 消息的目标会话。 |
| `source` | `tool` 表示工具准备的消息；`reply` 表示最终回复。 |
| `content` | 有序的 `tuple[OutputComponent, ...]`，包含文本、图片、音频、视频、文件等消息组件。 |

这些事件已包含最终回复，无需再次发送 `result.text`。只需要最终回复时，可筛选 `output.source == "reply"`。`output.ready` 表示内容就绪，不代表平台投递成功。

<!--@include: ../../../_shared/ai/agent.md#continue-turn-->

<!--@include: ../../../_shared/ai/agent.md#runtime-events-->

原先读取 `run.session` 属性的代码改为调用 `await run.get_session()`。`event.data` 改为 `event.payload`，`result.chain` 改为 `result.content`。`streaming_delta` / `llm_result` 改用 `text.delta`、`reasoning.delta` / `message.completed`，`agent_stats` 改用 `usage.updated`。从最终结果读取状态、错误和执行指标。

<!--@include: ../../../_shared/ai/agent.md#custom-agent-->

```python
from pydantic import Field
from pydantic.dataclasses import dataclass

from astrbot.api import FunctionTool, ToolExecResult, ToolSet
from astrbot.api.agents import AstrAgentContext, ContextWrapper
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.star import Star


@dataclass
class LookupPrice(FunctionTool[AstrAgentContext]):
    name: str = "lookup_price"
    description: str = "Return the unit price of a drink in USD."
    parameters: dict = Field(default_factory=lambda: {
        "type": "object",
        "properties": {"drink": {"type": "string", "enum": ["tea", "coffee"]}},
        "required": ["drink"],
    })

    async def call(self, context: ContextWrapper[AstrAgentContext], **kwargs) -> ToolExecResult:
        return {"tea": "$3", "coffee": "$4"}.get(kwargs["drink"], "Unknown drink")


class GlossaryPlugin(Star):
    @filter.command("quote")
    async def quote(self, event: AstrMessageEvent):
        provider_id = await self.context.get_current_chat_provider_id(
            event.unified_msg_origin
        )
        reply = await self.context.tool_loop_agent(
            event=event,
            chat_provider_id=provider_id,
            system_prompt="Call lookup_price with tea or coffee to get unit prices.",
            prompt="两杯茶多少钱？",
            tools=ToolSet([LookupPrice()]),
            max_steps=5,
            tool_call_timeout=120,
        )
        yield event.plain_result(reply.completion_text or "未能取得报价。")
```

`tool_loop_agent()` 会反复调用模型和工具，直到模型不再请求工具或达到 `max_steps`。在 `ToolSet` 中还可以传入[其他工具](./tools.md#定义-tool)。

### 示例：多 Agent 编排 {#multi-agent}

Multi-Agent（多智能体）系统将复杂应用分解为多个专业化智能体，它们协同解决问题。不同于依赖单个智能体处理每一步，多智能体架构允许将更小、更专注的智能体组合成协调的工作流程。我们使用 `agent-as-tool` 模式来实现多智能体系统。

在下面的例子中，我们定义了一个主智能体（Main Agent），它负责根据用户查询将任务分配给不同的子智能体（Sub-Agents）。每个子智能体专注于特定任务，例如获取天气信息。

![multi-agent-example-1](https://files.astrbot.app/docs/zh/dev/star/guides/multi-agent-example-1.svg)

定义 Tools:

```py
from pydantic import Field
from pydantic.dataclasses import dataclass

# AstrBot v4.30.0 之前的导入方式：
# from astrbot.core.agent.run_context import ContextWrapper
# from astrbot.core.agent.tool import FunctionTool, ToolExecResult, ToolSet
# from astrbot.core.astr_agent_context import AstrAgentContext
from astrbot.api import FunctionTool, ToolExecResult, ToolSet, logger
from astrbot.api.agents import AstrAgentContext, ContextWrapper


@dataclass
class AssignAgentTool(FunctionTool[AstrAgentContext]):
    """Main agent uses this tool to decide which sub-agent to delegate a task to."""

    name: str = "assign_agent"
    description: str = "Assign an agent to a task based on the given query"
    parameters: dict = Field(
        default_factory=lambda: {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "The query to call the sub-agent with.",
                },
            },
            "required": ["query"],
        }
    )

    async def call(
        self, context: ContextWrapper[AstrAgentContext], **kwargs
    ) -> ToolExecResult:
        # Here you would implement the actual agent assignment logic.
        # For demonstration purposes, we'll return a dummy response.
        return "Based on the query, you should assign agent 1."


@dataclass
class WeatherTool(FunctionTool[AstrAgentContext]):
    """In this example, sub agent 1 uses this tool to get weather information."""

    name: str = "weather"
    description: str = "Get weather information for a location"
    parameters: dict = Field(
        default_factory=lambda: {
            "type": "object",
            "properties": {
                "city": {
                    "type": "string",
                    "description": "The city to get weather information for.",
                },
            },
            "required": ["city"],
        }
    )

    async def call(
        self, context: ContextWrapper[AstrAgentContext], **kwargs
    ) -> ToolExecResult:
        city = kwargs["city"]
        # Here you would implement the actual weather fetching logic.
        # For demonstration purposes, we'll return a dummy response.
        return f"The current weather in {city} is sunny with a temperature of 25°C."


@dataclass
class SubAgent1(FunctionTool[AstrAgentContext]):
    """Define a sub-agent as a function tool."""

    name: str = "subagent1_name"
    description: str = "subagent1_description"
    parameters: dict = Field(
        default_factory=lambda: {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "The query to call the sub-agent with.",
                },
            },
            "required": ["query"],
        }
    )

    async def call(
        self, context: ContextWrapper[AstrAgentContext], **kwargs
    ) -> ToolExecResult:
        ctx = context.context.context
        event = context.context.event
        logger.info(f"the llm context messages: {context.messages}")
        llm_resp = await ctx.tool_loop_agent(
            event=event,
            chat_provider_id=await ctx.get_current_chat_provider_id(
                event.unified_msg_origin
            ),
            prompt=kwargs["query"],
            tools=ToolSet([WeatherTool()]),
            max_steps=30,
        )
        return llm_resp.completion_text


@dataclass
class SubAgent2(FunctionTool[AstrAgentContext]):
    """Define a sub-agent as a function tool."""

    name: str = "subagent2_name"
    description: str = "subagent2_description"
    parameters: dict = Field(
        default_factory=lambda: {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "The query to call the sub-agent with.",
                },
            },
            "required": ["query"],
        }
    )

    async def call(
        self, context: ContextWrapper[AstrAgentContext], **kwargs
    ) -> ToolExecResult:
        return "I am useless :(, you shouldn't call me :("
```

然后，同样地，通过 `tool_loop_agent()` 方法调用 Agent：

```py
@filter.command("test")
async def test(self, event: AstrMessageEvent):
    umo = event.unified_msg_origin
    prov_id = await self.context.get_current_chat_provider_id(umo)
    llm_resp = await self.context.tool_loop_agent(
        event=event,
        chat_provider_id=prov_id,
        prompt="Test calling sub-agent for Beijing's weather information.",
        system_prompt=(
            "You are the main agent. Your task is to delegate tasks to sub-agents based on user queries."
            "Before delegating, use the 'assign_agent' tool to determine which sub-agent is best suited for the task."
        ),
        tools=ToolSet([SubAgent1(), SubAgent2(), AssignAgentTool()]),
        max_steps=30,
    )
    yield event.plain_result(llm_resp.completion_text)
```
