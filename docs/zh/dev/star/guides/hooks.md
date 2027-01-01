# 事件钩子

<!--@include: ../../_shared/hooks.md#intro-->

在有消息事件的钩子中，如需额外发送消息，请使用 `await event.send(...)`。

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

Core 在创建实例后调用 `initialize()`，停用或重载时调用 `terminate()`。在 WebUI 中保存[插件配置](./plugin-config.md)后，Core 会重新加载插件，新的实例会收到更新后的配置。

### Bot 初始化完成时

> v3.4.34 后

```python
from astrbot.api.event import filter, AstrMessageEvent

@filter.on_astrbot_loaded()
async def on_astrbot_loaded(self):
    print("AstrBot 初始化完成")
```

`@filter.on_astrbot_loaded()` 用于等待整个 AstrBot 初始化完毕。要在每个平台适配器启动后收到通知，可以使用 `@filter.on_platform_loaded()`。它同样只接收 `self`，可能触发多次，内置 WebChat 不触发。

```python
@filter.on_platform_loaded()
async def platform_ready(self) -> None:
    logger.info("Platform adapter started")
```

<!--@include: ../../_shared/hooks.md#model-->

例如，等待期间可以先给用户一个提示。

```python
from astrbot.api.event import filter, AstrMessageEvent

@filter.on_waiting_llm_request()
async def on_waiting_llm(self, event: AstrMessageEvent):
    await event.send(event.plain_result("🤔 正在等待请求..."))
```

### LLM 请求时

AstrBot 在调用模型前触发 `on_llm_request`。插件可以读取或修改本次请求的 `ProviderRequest`。对于稳定的系统指令，建议在每次需要它的请求中声明一个具名段落（Section）。

```python
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.provider import ProviderRequest

@filter.on_llm_request()
async def set_style(self, event: AstrMessageEvent, req: ProviderRequest) -> None:
    req.set_system_section("style", "请使用短段落。")
```

用 `req.remove_system_section("style")` 移除自己添加的段落。

读取 `req.system_prompt` 可以看到此前各个处理器修改后的完整文本。例如，前一个插件通过 `+=` 追加了一段文字，当前插件再添加 Section 时，这段文字仍然保留。直接赋值或追加的文本仅对本次请求生效。原生 Agent 的会话提示词历史只保存显式声明的 Section。

<!--@include: ../../_shared/hooks.md#sections-->

> [!WARNING]
> **动态上下文**
>
> 每轮修改系统提示词可能降低缓存命中率，增加成本和延迟。对于当前时间、相关记忆片段等少量动态信息，建议使用 `req.extra_user_content_parts`。AstrBot 会将这些内容块追加到本轮用户输入之后。
>
> ```python
> # AstrBot v4.30.0 之前的导入方式：
> # from astrbot.core.agent.message import TextPart
> from astrbot.api.agents import TextPart
>
> @filter.on_llm_request()
> async def add_dynamic_prompt(self, event: AstrMessageEvent, req: ProviderRequest):
>     req.extra_user_content_parts.append(
>         TextPart(
>             text=(
>                 "<dynamic_context>\n"
>                 "当前时间：2026-05-03 20:00\n"
>                 "好感度：72\n"
>                 "相关记忆：用户喜欢简洁直接的回答。\n"
>                 "</dynamic_context>"
>             )
>         )
>     )
> ```
>
> 如果追加的内容只希望参与本轮 LLM 请求，不希望被持久化到会话历史中，可以调用 `.mark_as_temp()` 标记为临时内容（`>= v4.24.0`）：
>
> ```python
> req.extra_user_content_parts.append(
>     TextPart(text="<runtime_hint>这段提示只在本轮请求中生效。</runtime_hint>").mark_as_temp()
> )
> ```
>
> 对于长期记忆、知识库、外部系统查询等内容量较大或不一定每轮都需要的信息，不建议全部塞进提示词。可以优先注册为 `llm_tool`，让模型在需要时调用；也可以先在插件中检索出本轮真正相关的少量摘要，再放入 `extra_user_content_parts`。

### LLM 流式输出时

`on_llm_chunk` 按顺序观察主 Agent 的流式输出。只读的 `LLMChunk` 中，`delta` 是新增正文，`reasoning_delta` 是模型提供的新增推理内容，可能为 `None`。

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

### LLM 请求完成时

在 LLM 请求完成后，会触发 `on_llm_response` 钩子。

可以获取到 `LLMResponse` 对象，可以对其进行修改。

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

### Agent 开始运行时

> 适用于 AstrBot 版本 > v4.23.1

在 Agent 开始运行时，会触发 `on_agent_begin` 钩子。

```python
from astrbot.api.event import filter, AstrMessageEvent
# AstrBot v4.30.0 之前的导入方式：
# from astrbot.core.agent.run_context import ContextWrapper
# from astrbot.core.astr_agent_context import AstrAgentContext
from astrbot.api.agents import AstrAgentContext, ContextWrapper

@filter.on_agent_begin()
async def on_agent_begin(
    self, event: AstrMessageEvent, run_context: ContextWrapper[AstrAgentContext]
):
    print("Agent 开始运行")
```

### LLM 工具调用前

> 适用于 AstrBot 版本 > v4.23.1

在 Agent 准备调用 LLM 工具时，会触发 `on_using_llm_tool` 钩子。

可以获取到 `FunctionTool` 对象和工具调用参数。

```python
from astrbot.api.event import filter, AstrMessageEvent
# AstrBot v4.30.0 之前的导入方式：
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

### LLM 工具调用后

> 适用于 AstrBot 版本 > v4.23.1

在 LLM 工具调用完成后，会触发 `on_llm_tool_respond` 钩子。

可以获取到 `FunctionTool` 对象、工具调用参数和工具调用结果。

```python
from mcp.types import CallToolResult

from astrbot.api.event import filter, AstrMessageEvent
# AstrBot v4.30.0 之前的导入方式：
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

### Agent 运行完成时

内置 runner 在执行退出时调用一次 `on_agent_done`，包括错误、取消和步数耗尽。通过 `run_context.run_end_reason`（`completed`、`error`、`cancelled` 或 `max_steps`）和 `run_context.run_error` 读取结果。该 hook 不代表历史已保存。

`resp` 可能为 `None` 或中断提示。需要在发送前修改模型回复，请使用 `on_llm_response`。

```python
from astrbot.api.event import filter, AstrMessageEvent
from astrbot.api.provider import LLMResponse
# AstrBot v4.30.0 之前的导入方式：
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

> 此处发送消息请使用 `event.send()`，不支持 `yield`。停止事件不会跳过后续清理处理函数。

<!--@include: ../../_shared/hooks.md#delivery-->

### 发送消息前

在发送消息前，会触发 `on_decorating_result` 钩子。

例如，给消息链追加一个感叹号。

```python
from astrbot.api.event import filter, AstrMessageEvent
import astrbot.api.message_components as Comp

@filter.on_decorating_result()
async def on_decorating_result(self, event: AstrMessageEvent):
    result = event.get_result()
    if result is not None:
        result.chain.append(Comp.Plain("!"))
```

### 发送消息后

在发送消息给消息平台后，会触发 `after_message_sent` 钩子。

```python
from astrbot.api.event import filter, AstrMessageEvent

@filter.after_message_sent()
async def after_message_sent(self, event: AstrMessageEvent):
    print("Message sent")
```

<!--@include: ../../_shared/hooks.md#plugins-->

`on_plugin_loaded` 和 `on_plugin_unloaded` 收到 `StarMetadata`。`on_plugin_error` 收到异常对象和格式化的堆栈文本。需要自行处理错误提示时，使用 `event.stop_event()` 抑制默认报错回显。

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
