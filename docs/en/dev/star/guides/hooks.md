# Event hooks

<!--@include: ../../_shared/hooks.md#intro-->

When a hook receives a message event, use `await event.send(...)` to send an additional message.

<!--@include: ../../_shared/hooks.md#lifecycle-->

```python
from astrbot.api import logger
from astrbot.api.star import Star


class HelloPlugin(Star):
    async def initialize(self) -> None:
        logger.info("Plugin started")

    async def terminate(self) -> None:
        logger.info("Plugin stopped")
```

Core calls `initialize()` after creating the instance and `terminate()` when disabling or reloading it. Saving [plugin configuration](./plugin-config.md) in the WebUI reloads the plugin with the updated settings.

### On Bot Initialization Complete

> Available after v3.4.34

```python
from astrbot.api.event import filter, AstrMessageEvent

@filter.on_astrbot_loaded()
async def on_astrbot_loaded(self):
    print("AstrBot initialization complete")
```

Use `@filter.on_astrbot_loaded()` when the entire AstrBot instance must be ready. `@filter.on_platform_loaded()` runs when a platform adapter starts. It also takes only `self` and can run multiple times. Built-in WebChat skips it.

```python
@filter.on_platform_loaded()
async def platform_ready(self) -> None:
    logger.info("Platform adapter started")
```

<!--@include: ../../_shared/hooks.md#model-->

For example, let users know that the request is waiting.

```python
from astrbot.api.event import filter, AstrMessageEvent

@filter.on_waiting_llm_request()
async def on_waiting_llm(self, event: AstrMessageEvent):
    await event.send(event.plain_result("🤔 Waiting for request..."))
```

### On LLM Request

Use `on_llm_request` to inspect or edit the `ProviderRequest` before AstrBot calls the model. For stable instructions, declare a named section on each request where it should apply.

```python
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.provider import ProviderRequest

@filter.on_llm_request()
async def set_style(self, event: AstrMessageEvent, req: ProviderRequest) -> None:
    req.set_system_section("style", "Use short paragraphs.")
```

Remove your own section with `req.remove_system_section("style")`.

Read `req.system_prompt` to see the current text, including edits from earlier handlers. For example, if another plugin uses `+=` before your hook, its text stays visible when you add a section. Direct assignments and appends affect the current request only. The native agent records only declared sections in the conversation's prompt history.

<!--@include: ../../_shared/hooks.md#sections-->

> [!WARNING]
> **Dynamic context**
>
> Changing the system prompt every turn can reduce cache reuse and increase costs and latency. For small pieces of changing context, such as the current time or relevant memories, use `req.extra_user_content_parts`. AstrBot adds these parts after the user's input.
>
> ```python
> # Before AstrBot v4.30.0:
> # from astrbot.core.agent.message import TextPart
> from astrbot.api.agents import TextPart
>
> @filter.on_llm_request()
> async def add_dynamic_prompt(self, event: AstrMessageEvent, req: ProviderRequest):
>     req.extra_user_content_parts.append(
>         TextPart(
>             text=(
>                 "<dynamic_context>\n"
>                 "Current time: 2026-05-03 20:00\n"
>                 "Affinity: 72\n"
>                 "Relevant memory: The user prefers concise and direct answers.\n"
>                 "</dynamic_context>"
>             )
>         )
>     )
> ```
>
> If the appended content should only affect the current LLM request and should not be persisted into conversation history, call `.mark_as_temp()` to mark it as temporary (`>= v4.24.0`):
>
> ```python
> req.extra_user_content_parts.append(
>     TextPart(text="<runtime_hint>This hint only applies to the current request.</runtime_hint>").mark_as_temp()
> )
> ```
>
> For long-term memory, knowledge bases, or external system queries that may be large or unnecessary for every round, do not put everything directly into the prompt. Prefer registering them as `llm_tool` functions so the model can call them when needed, or retrieve only a small relevant summary in your plugin and append that summary through `extra_user_content_parts`.

### On LLM Stream Chunk

`on_llm_chunk` observes the main agent's streamed output in order. Each read-only `LLMChunk` carries new text in `delta` and optional reasoning in `reasoning_delta`.

```python
from astrbot.api import logger
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.provider import LLMChunk

@filter.on_llm_chunk(batching="moderate")
async def observe(self, event: AstrMessageEvent, chunk: LLMChunk) -> None:
    if chunk.delta:
        logger.debug(f"Received {len(chunk.delta)} text characters")
```

<!--@include: ../../_shared/hooks.md#batching-->

### On LLM Response Complete

After the LLM request completes, the `on_llm_response` hook is triggered.

You can obtain the `LLMResponse` object and modify it.

```python
from astrbot.api.event import filter, AstrMessageEvent
from astrbot.api.provider import LLMResponse

@filter.on_llm_response()
async def on_llm_resp(
    self, event: AstrMessageEvent, resp: LLMResponse
) -> None:
    print(len(resp.completion_text or ""))
```

<!--@include: ../../_shared/hooks.md#agent-->

### On Agent Begin

> Requires AstrBot version > v4.23.1

When the Agent starts running, the `on_agent_begin` hook is triggered.

```python
from astrbot.api.event import filter, AstrMessageEvent
# Before AstrBot v4.30.0:
# from astrbot.core.agent.run_context import ContextWrapper
# from astrbot.core.astr_agent_context import AstrAgentContext
from astrbot.api.agents import AstrAgentContext, ContextWrapper

@filter.on_agent_begin()
async def on_agent_begin(
    self, event: AstrMessageEvent, run_context: ContextWrapper[AstrAgentContext]
) -> None:
    print("Agent started")
```

### Before LLM Tool Call

> Requires AstrBot version > v4.23.1

When the Agent is about to call an LLM tool, the `on_using_llm_tool` hook is triggered.

You can obtain the `FunctionTool` object and tool call arguments.

```python
from astrbot.api.event import filter, AstrMessageEvent
# Before AstrBot v4.30.0:
# from astrbot.core.agent.tool import FunctionTool
from astrbot.api import FunctionTool

@filter.on_using_llm_tool()
async def on_using_llm_tool(
    self,
    event: AstrMessageEvent,
    tool: FunctionTool,
    tool_args: dict | None,
):
    print(tool.name, len(tool_args or {}))
```

### After LLM Tool Call

> Requires AstrBot version > v4.23.1

After the LLM tool call completes, the `on_llm_tool_respond` hook is triggered.

You can obtain the `FunctionTool` object, tool call arguments, and tool call result.

```python
from mcp.types import CallToolResult

from astrbot.api.event import filter, AstrMessageEvent
# Before AstrBot v4.30.0:
# from astrbot.core.agent.tool import FunctionTool
from astrbot.api import FunctionTool

@filter.on_llm_tool_respond()
async def on_llm_tool_respond(
    self,
    event: AstrMessageEvent,
    tool: FunctionTool,
    tool_args: dict | None,
    tool_result: CallToolResult | None,
):
    print(tool.name, tool_result is not None)
```

### On Agent Done

The built-in runner calls `on_agent_done` once when execution exits, including errors, cancellation, and step-limit exhaustion. Read `run_context.run_end_reason` (`completed`, `error`, `cancelled`, or `max_steps`) and `run_context.run_error` for the outcome. This hook does not confirm history persistence.

`resp` may be `None` or an interruption response. To modify a model reply before delivery, use `on_llm_response`.

```python
from astrbot.api.event import filter, AstrMessageEvent
from astrbot.api.provider import LLMResponse
# Before AstrBot v4.30.0:
# from astrbot.core.agent.run_context import ContextWrapper
# from astrbot.core.astr_agent_context import AstrAgentContext
from astrbot.api.agents import AstrAgentContext, ContextWrapper

@filter.on_agent_done()
async def on_agent_done(
    self,
    event: AstrMessageEvent,
    run_context: ContextWrapper[AstrAgentContext],
    resp: LLMResponse | None,
):
    print(run_context.run_end_reason, run_context.run_error)
    if resp is not None:
        print(len(resp.completion_text or ""))
```

> Use `event.send()` to send messages here. This hook does not support `yield`. Stopping the event does not skip the remaining cleanup handlers.

<!--@include: ../../_shared/hooks.md#delivery-->

### Before Sending Message

Before sending a message, the `on_decorating_result` hook is triggered.

For example, append an exclamation mark to the message chain.

```python
from astrbot.api.event import filter, AstrMessageEvent
import astrbot.api.message_components as Comp

@filter.on_decorating_result()
async def on_decorating_result(self, event: AstrMessageEvent):
    result = event.get_result()
    if result is not None:
        result.chain.append(Comp.Plain("!"))
```

### After Message Sent

After a message is sent to the messaging platform, the `after_message_sent` hook is triggered.

```python
from astrbot.api.event import filter, AstrMessageEvent

@filter.after_message_sent()
async def after_message_sent(self, event: AstrMessageEvent):
    print("Message sent")
```

<!--@include: ../../_shared/hooks.md#plugins-->

`on_plugin_loaded` and `on_plugin_unloaded` receive `StarMetadata`. `on_plugin_error` receives the exception and formatted traceback. If you handle the error message yourself, use `event.stop_event()` to suppress the default reply.

```python
from astrbot.api import logger
from astrbot.api.event import AstrMessageEvent, filter

@filter.on_plugin_loaded()
async def loaded(self, metadata) -> None:
    logger.info("Loaded %s", metadata.name)

@filter.on_plugin_unloaded()
async def unloaded(self, metadata) -> None:
    logger.info("Unloaded %s", metadata.name)

@filter.on_plugin_error()
async def failed(
    self, event: AstrMessageEvent, plugin_name: str, handler_name: str,
    error: Exception, traceback_text: str,
) -> None:
    logger.error("Handler %s failed in %s", handler_name, plugin_name)
```
