# Agents

<!--@include: ../../../_shared/ai/agent.md#intro-->

Try each complete example as `main.py` in the [glossary plugin](../ai.md). Use the shorter snippets inside async handlers.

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
            input_message=[PlainInput(text="Summarize our conversation in three sentences.")],
            send_to_user=True,
        )
        await run.result()
```

<!--@include: ../../../_shared/ai/agent.md#delivery-->

The deprecated `session_id` alias for `conversation_id` emits a `DeprecationWarning`. Passing different values for both raises `ValueError`.

Programmatic turns created by `run_turn()`, cron jobs, background tasks, and subagent deliveries run as internal wakeups. They do not activate `AdapterMessageEvent` plugin handlers or command handlers (`@filter.event_message_type` / `@filter.command`); use Agent hooks such as `OnWaitingLLMRequestEvent`, `OnLLMRequestEvent`, or `OnAgentBeginEvent` to observe these turns. See [Pass metadata to hooks](#pass-metadata-to-hooks).

### Pass metadata to hooks

Pass `metadata` to identify a plugin-triggered turn in existing hooks:

```py
run = await self.context.agent.run_turn(
    umo=event.unified_msg_origin,
    input_message=[PlainInput(text="Check in with the user briefly.")],
    send_to_user=True,
    metadata={
        "private_companion": {
            "kind": "proactive_message",
            "attempt_id": "check-in-001",
        }
    },
)
```

Inside an existing hook, read the metadata from that hook's wakeup event:

```py
metadata = event.get_extra("agent_metadata", {})
companion = metadata.get("private_companion", {})
```

Use a plugin namespace and JSON-compatible values. Metadata is copied into `event.get_extra("agent_metadata")` before hooks run. It is not added to the model prompt or history; add model context explicitly through a hook if needed.

Metadata defaults to `{}` and is not inherited from `source_event` or by `follow_up()`. To pass metadata to another turn, call `run_turn()` with the target `conversation_id`.

### Collect messages before sending

With the default settings, your plugin can collect prepared messages through `run.events()` before sending them. This handler replies directly to the current event and sends any messages for other chats to their respective destinations.

```py
from astrbot.api.agents import PlainInput, TurnStatus, chain_from_content

run = await self.context.agent.run_turn(
    umo=event.unified_msg_origin,
    input_message=[PlainInput(text="Summarize the video analysis.")],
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

The `output.ready` payload is an `OutputReady` instance:

| Field | Meaning |
| --- | --- |
| `target_umo` | Destination conversation. |
| `source` | `tool` for a message prepared by a tool; `reply` for the final reply. |
| `content` | An ordered `tuple[OutputComponent, ...]` containing text, images, audio, video, files, and other message components. |

These events already include the final reply; do not send `result.text` again. To keep only the final reply, filter on `output.source == "reply"`. An `output.ready` event means content is prepared, not that the platform has received it.

<!--@include: ../../../_shared/ai/agent.md#continue-turn-->

<!--@include: ../../../_shared/ai/agent.md#runtime-events-->

Replace reads of the former `run.session` property with `await run.get_session()`. Use `event.payload` instead of `event.data`, and `result.content` instead of `result.chain`. Replace `streaming_delta` / `llm_result` with `text.delta`, `reasoning.delta` / `message.completed`, and `agent_stats` with `usage.updated`. Read status, errors, and metrics from the final result.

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
            prompt="How much are two cups of tea?",
            tools=ToolSet([LookupPrice()]),
            max_steps=5,
            tool_call_timeout=120,
        )
        yield event.plain_result(reply.completion_text or "Could not get a quote.")
```

`tool_loop_agent()` repeats the model and tool calls until the model stops requesting tools or reaches `max_steps`. Pass [other tools](./tools.md#defining-tools) in the `ToolSet`.

### Example: Multi-Agent Orchestration {#multi-agent}

Multi-Agent systems decompose complex applications into multiple specialized agents that collaborate to solve problems. Unlike relying on a single agent to handle every step, multi-agent architectures allow smaller, more focused agents to be composed into coordinated workflows. We implement multi-agent systems using the `agent-as-tool` pattern.

In the example below, we define a Main Agent responsible for delegating tasks to different Sub-Agents based on user queries. Each Sub-Agent focuses on specific tasks, such as retrieving weather information.

![multi-agent-example-1](https://files.astrbot.app/docs/en/dev/star/guides/multi-agent-example-1.svg)

Define Tools:

```py
# Before AstrBot v4.30.0:
# from astrbot.core.agent.run_context import ContextWrapper
# from astrbot.core.agent.tool import FunctionTool, ToolExecResult, ToolSet
# from astrbot.core.astr_agent_context import AstrAgentContext
from astrbot.api import FunctionTool, ToolExecResult, ToolSet, logger
from astrbot.api.agents import AstrAgentContext, ContextWrapper
from pydantic import Field
from pydantic.dataclasses import dataclass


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

Then, similarly, invoke the Agent using the `tool_loop_agent()` method:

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
