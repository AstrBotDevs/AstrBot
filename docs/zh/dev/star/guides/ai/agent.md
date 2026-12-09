# Agent

通过 `ctx.agent.run_turn()` 调用现有会话的 Agent，或通过 `tool_loop_agent()` 自行组合模型、提示词和工具。以下示例用于插件的异步方法。

## 调用现有会话的 Agent（`>= v4.30.0`） {#run-session-agent}

通过 `self.context.agent.run_turn()` 向会话提交程序触发的输入。使用内置 runtime 时，会沿用该会话的人格、历史、工具、skills 和 Agent hooks，无需自行构造消息事件或 runner。

```py
from astrbot.api.agents import PlainInput

run = await self.context.agent.run_turn(
    umo=event.unified_msg_origin,
    input_message=[PlainInput(text="视频分析已完成，请向用户简要说明结果。")],
)
result = await run.result()
```

`run_turn()` 提交后即返回，不等待执行完成。同一 session 的 turn 串行执行。`await run.result()` 等待执行、历史保存和输出处理完成。AstrBot 默认发送回复，插件无需再次发送 `result.text`。

用 `conversation_id=cid` 指定一段属于该 `umo` 的已有对话。省略时使用当前对话。

停止执行请使用 `await run.cancel()`。取消结果等待者不会停止 turn。

> [!NOTE]
> **输入校验约束**：
> - `input_message` 不可为空列表；`PlainInput(text=...)` 会去除首尾空白并禁止空串；`ImageInput` / `FileInput` 必须严格二选一地传入非空 `path` 或 `url`（`FileInput.text` 用作附件文件名）。
> - `umo` 中的 `platform_id` 必须对应当前已加载的平台适配器，否则会抛出 `ValueError`。

### 向 hooks 传递 metadata

可以通过 `metadata` 传入业务标记，让已有 hooks 识别插件触发的这一轮：

```py
run = await self.context.agent.run_turn(
    umo=event.unified_msg_origin,
    input_message=[PlainInput(text="请简短地问候用户。")],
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

设置 `send_to_user=False` 后，可以通过 `run.events()` 收集待发送消息，再由插件处理和发送。在插件的异步方法中使用：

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
        await self.context.send_message(
            output.target_umo, chain_from_content(output.content)
        )
```

`output.ready` 的 payload 类型为 `OutputReady`：

| 字段 | 含义 |
| --- | --- |
| `target_umo` | 消息的目标会话。 |
| `source` | `tool` 表示工具准备的消息；`reply` 表示最终回复。 |
| `content` | 有序的 `tuple[OutputComponent, ...]`，包含文本、图片、音频、视频、文件等消息组件。 |

这些事件已包含最终回复，无需再次发送 `result.text`。只需要最终回复时，可筛选 `output.source == "reply"`。`output.ready` 表示内容就绪，不代表平台投递成功。

> [!TIP]
> 构造发送消息链时请始终传入 `OutputReady.content`（已自动剔除 `ReasoningOutput`），不要把 `result.content` 直接传给 `chain_from_content()`——`chain_from_content()` 会把 `ReasoningOutput` 转成普通文本发送给用户，且遇到非 `astrbot.platform` 命名空间的 `ExtensionOutput` 会抛出 `ValueError`。

### 继续对话与追加输入

```py
# Queue another turn in this exact conversation, inheriting the output policy.
next_run = await run.follow_up(
    input_message=[PlainInput(text="再给出三条改进建议。")],
)

# Submit steering while the current turn is still active.
receipt = await run.steer(
    input_message=[PlainInput(text="补充：请重点说明安全隐患。")],
)
if receipt is not None:
    consumed = await receipt
```

`follow_up()` 在原 runtime 和 conversation 中排队开始下一轮。`steer()` 向活跃 turn 追加输入：当 turn 仍在排队中（尚未成为活跃 turn）或权限/参数与原 turn 不一致时返回 `None`，接收时返回 `InputReceipt`，等待回执得到的布尔值表示输入是否已消费并保存。被拒绝的输入不会自动排队。目前 steer 中的图片、文件以文本引用传递。

在原生 runtime 中，steer 会中断正在进行的模型生成，并在同一 turn 内带上补充消息重新请求模型。如果一批工具已在执行，runner 会等工具结果返回，再将 steer 加入下一次模型请求。如果 steer 改变了做法且任务还需继续，临时提示会请模型先用一两句可见文字说明接下来怎么调整。

使用事件存储的主会话会增量保存用户和助手消息。助手的工具调用会在执行工具前持久化，工具结果保存在 `message.appended` 中；`tool.started` 和 `tool.finished` 仅作为运行时通知，不写入会话事件表。执行中断后缺失的工具结果，会在准备下一轮上下文时补为结果未知。

用 `session = await run.get_session()` 获取最新的会话快照。其 `state` 为 `idle`、`queued`、`running` 或 `closed`，还包含 `ref`、`pending_turn_count` 和 `active_turn_id`。原先读取 `run.session` 属性的代码改为调用此方法。

Core 根据 `source_event` 或当前活跃的同 UMO 事件解析权限。没有来源事件的后台调用使用 member 权限，来源事件与目标 UMO 不一致会报错。

不要在当前 turn 的工具中等待同 session 的排队 turn 完成，这会形成互相等待。可以提交后返回，或按目的使用 steer。

### Agent Runtime 事件 {#runtime-events}

`run.events()` 产生有类型的 `RuntimeEvent` 对象，通过 `event.type` 读取事件名称、`event.payload` 读取数据。多个读者可独立重放事件，读取本身不会发送消息。

```py
from astrbot.api.agents import MessageCompleted, OutputReady, TextDelta

async for event in run.events():
    payload = event.payload
    if isinstance(payload, TextDelta):
        # 仅在支持流式的自定义 runtime 中产生增量文本
        print(payload.text, end="")
    elif isinstance(payload, MessageCompleted):
        # 内置 astrbot runtime 通过 context.agent.run_turn() 调用时固定以非流式运行，
        # 请优先消费 MessageCompleted / OutputReady 或最终 result.text
        print(payload.message_id, payload.content)
    elif isinstance(payload, OutputReady):
        print(payload.source, payload.content)

result = await run.result()
print(result.status, result.text)
```

> [!WARNING]
> `context.agent.run_turn()` 内部对内置 `astrbot` 运行时固定传入 `streaming=False`，因此**不会产生 `TextDelta` 与 `ReasoningDelta` 事件**。监听事件流时务必处理 `MessageCompleted`、`OutputReady` 或直接读取 `await run.result()` 的 `result.text`。

| 事件 | 用途 |
| --- | --- |
| `text.delta`、`reasoning.delta` | 展示增量内容。 |
| `message.completed` | 按 `message_id` 用完整快照替换该消息的增量内容。 |
| `output.ready` | 在 `send_to_user=False` 时收集待发送消息。 |
| `tool.started/progress/finished/rejected` | 跟踪工具执行。 |
| `request.started/finished` | 跟踪提供商调用。 |
| `usage.updated` | 读取累计用量；替换上次快照，不要累加。 |
| `turn.started/prepared/finished` | 跟踪 turn 生命周期。SDK 的 `turn.finished` 在输出处理后发布。 |

`result.content` 包含最终回复，`result.text` 提取其中的纯文本。`result.usage` 提供累计用量，`result.metrics.steps` 提供执行步数。未知用量为 `None`，不等同于零；缓存命中 token 包含在输入 token 中。

接口迁移：`event.data` 改为 `event.payload`，`result.chain` 改为 `result.content`。`streaming_delta` / `llm_result` 改用 `text.delta`、`reasoning.delta` / `message.completed`，`agent_stats` 改用 `usage.updated`。从最终结果读取状态、错误和执行指标。

## 构建自定义 Agent（`>= v4.5.7`） {#build-agent}

> [!TIP]
> 本节及下文的多 Agent 编排示例适用于由插件自行配置模型、提示词、上下文和工具，构建 Agent 执行流程。若要在已有会话中触发任务，并沿用会话的人格、历史和工具配置，请使用[调用现有会话的 Agent](#run-session-agent)的方式。

使用 `tool_loop_agent()` 组合模型、提示词与工具。以下示例使用[工具定义示例](./tools.md#定义-tool)中的 `BilibiliTool`：

```py
# AstrBot v4.30.0 之前的导入方式：
# from astrbot.core.agent.tool import ToolSet
from astrbot.api import ToolSet

prov_id = await self.context.get_current_chat_provider_id(event.unified_msg_origin)
llm_resp = await self.context.tool_loop_agent(
    event=event,
    chat_provider_id=prov_id,
    prompt="搜索一下 bilibili 上关于 AstrBot 的相关视频。",
    tools=ToolSet([BilibiliTool()]),
    max_steps=30,  # Agent 最大执行步骤
    tool_call_timeout=120,  # 工具调用超时时间
)
# print(llm_resp.completion_text) # 获取返回的文本
```

`tool_loop_agent()` 方法会自动处理工具调用和大模型请求的循环，直到大模型不再调用工具或者达到最大步骤数为止。

> [!WARNING]
> **`tool_loop_agent()` 注意事项**：
> - `tool_loop_agent()` 的 `**kwargs` **不会透传给底层大模型**（传入 `temperature` / `max_tokens` 会被静默忽略，仅透传给 `ToolLoopAgentRunner.reset()` 的控制项如 `fallback_providers` / `request_max_retries` / `max_context_tokens`）。
> - 默认使用空的 `BaseAgentRunHooks()`，因此**不会触发** `@filter.on_llm_request`、`@filter.on_llm_response`、`@filter.on_using_llm_tool`、`@filter.on_agent_begin` 或 `@filter.on_agent_done` 钩子。
> - 如需实现多智能体委派，请采用下方 `agent-as-tool`（`FunctionTool` + `tool_loop_agent`）模式；不要使用 `v4.30.4` 中已失效的 `@astrbot.api.agent`。

### 自定义 `AgentRuntime`（`>= v4.30.0`） {#custom-runtime}

通过 `self.context.agent.register_runtime(name, runtime)` 可注册第三方 Agent 运行时，并在会话配置的 `config["agent"]["runtime"]` 中启用。实现时注意以下三点：

- `AgentInput` 需从 `astrbot.core.agent.runtime` 导入（未在 `astrbot.api.agents` 导出）。
- **`AgentSession.run_turn()` 会自动发射 `TurnStarted`、`OutputReady(source="reply")` 和 `TurnFinished`**——在 `execute_turn()` 中**严禁手动调用 `turn.emit(TurnFinished(...))`**（否则收尾时抛 `RuntimeError`），也不要重复发射 `OutputReady(source="reply")`。
- 目前无 `unregister_runtime` 接口，重名注册会抛 `ValueError`，热重载时请做好异常捕获。

```python
from astrbot.api.agents import (
    AgentRuntime,
    AgentSession,
    AgentTurn,
    MessageCompleted,
    PlainInput,
    PlainOutput,
    TurnResult,
    TurnStatus,
)
from astrbot.core.agent.runtime import AgentInput


class EchoSession(AgentSession):
    def __init__(self, session_id: str, umo: str, *, runtime_name: str) -> None:
        super().__init__(session_id, umo, runtime_name=runtime_name)
        self._history: list[dict] = []

    async def execute_turn(self, turn: AgentTurn) -> TurnResult:
        text = "".join(
            p.text for p in (turn.input.content or []) if isinstance(p, PlainInput)
        )
        reply = PlainOutput(text=f"Echo: {text}")
        self._history.extend(
            [{"role": "user", "content": text}, {"role": "assistant", "content": reply.text}]
        )
        # 可发射进度事件；切勿手动发射 TurnStarted / OutputReady(source="reply") / TurnFinished
        turn.emit(MessageCompleted(message_id=turn.id, content=(reply,)))
        return TurnResult(status=TurnStatus.COMPLETED, content=(reply,))

    async def history(self) -> list[dict]:
        return list(self._history)


class EchoRuntime(AgentRuntime):
    def __init__(self) -> None:
        self._sessions: dict[str, EchoSession] = {}

    async def open_session(
        self,
        umo: str,
        *,
        session_id: str | None = None,
        options: dict | None = None,
        input: AgentInput | None = None,
    ) -> AgentSession:
        sid = session_id or umo
        if sid not in self._sessions or self._sessions[sid].closed:
            self._sessions[sid] = EchoSession(sid, umo, runtime_name="echo")
        return self._sessions[sid]

    async def close(self) -> None:
        for session in list(self._sessions.values()):
            await session.close()
        self._sessions.clear()


# 在 Star.initialize() 中注册（捕获热重载时的重名 ValueError）
try:
    self.context.agent.register_runtime("echo", EchoRuntime())
except ValueError:
    pass
```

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

