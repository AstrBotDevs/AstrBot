# 事件钩子

<!--@include: ../../_shared/hooks.md#intro-->

<!--@include: ../../_shared/hooks.md#lifecycle-->

```python
from astrbot_plugin import Star, lifecycle


class HelloPlugin(Star):
    @lifecycle.startup
    async def start(self) -> None:
        self.logger.info("Plugin started")

    @lifecycle.config_changed
    async def refresh(self, event: lifecycle.ConfigChangedEvent) -> None:
        if event.previous != event.current:
            self.logger.info("Settings changed")

    @lifecycle.shutdown
    async def stop(self, event: lifecycle.ShutdownEvent) -> None:
        self.logger.info("Plugin stopped")
```

每个生命周期方法最多注册一次，装饰器不加括号，也不需要申请观察权限。

- `startup` 在插件开始接收调用前运行，适合创建客户端、注册 [Web 路由](./plugin-views/web-api.md)。这时其他插件可能还没就绪。
- `config_changed` 在 `self.config` 更新后运行。用 `event.previous` 和 `event.current` 对比[配置](./plugin-config.md)变更。
- `shutdown` 在停止或重载时运行。尽快关闭连接、取消后台任务。如果 `event.deadline` 有值，请在该时间前完成清理。

## 注册钩子与申请权限 {#permissions}

从 `astrbot_plugin` 导入 `hooks`，在 [`metadata.yaml`](./plugin-metadata.md#capabilities) 中按需申请权限。注册观察钩子需要相应的观察权限，修改内容还需要表中的写入权限。

| 装饰器 | `self` 后的参数 | 观察权限 | 写入权限 |
| --- | --- | --- | --- |
| `hooks.waiting_llm_request()` | `event` | `llm.observe` | — |
| `hooks.llm_request()` | `event, request` | `llm.observe` | `llm.modify` |
| `hooks.llm_chunk()` | `event, chunk` | `llm.observe` | — |
| `hooks.llm_response()` | `event, response` | `llm.observe` | `llm.modify` |
| `hooks.agent_start()` | `event` | `llm.observe` | — |
| `hooks.agent_end()` | `event, end` | `llm.observe` | — |
| `hooks.before_tool_call()` | `event, call` | `llm.observe` | — |
| `hooks.after_tool_call()` | `event, result` | `llm.observe` | `llm.modify` |
| `hooks.before_message_send()` | `event, result` | `message.observe` | `message.modify` |
| `hooks.after_message_send()` | `event` | `message.observe` | — |
| `hooks.plugin_error()` | `event, error` | `llm.observe` | — |
| `hooks.plugin_loaded()`, `hooks.plugin_unloaded()` | `plugin` | `plugin.inspect` | — |

例如，要在请求中添加一段系统指令，请把下面两项合并到插件已有的权限声明中。

```yaml
capabilities:
  required:
    - id: llm.observe
    - id: llm.modify
```

如果将观察权限设为可选，未获授权时 SDK 会跳过相应的钩子。如果写入权限可选，先用 `self.context.capabilities.has("llm.modify")` 检查授权。未经授权调用 `LLMRequest` 的修改方法会引发 `CapabilityDenied`。Core 会丢弃未经授权的回复、工具结果和消息链修改。

`@hooks` 下的装饰器要加括号。可传入 `priority`（默认 `0`）、`id`（默认取方法名，在插件内唯一）和 `description`。没有关联消息时 `event` 可以是 `None`。只需要请求、回复等对象时可以省略 `event`。以下示例共用这条导入语句。

```python
from astrbot_plugin import MessageEvent, hooks
```

<!--@include: ../../_shared/hooks.md#model-->

```python
@hooks.waiting_llm_request()
async def waiting(self, event: MessageEvent | None) -> None:
    self.logger.debug("Waiting for a model request")
```

### LLM 请求时

在模型收到请求前，可以读取 `request.input.content`、`provider_id`、`model` 和 `context_count`。这些属性只读。用下面的方法设置稳定的系统指令，Core 会在钩子成功返回后应用修改。

```python
@hooks.llm_request()
async def set_style(self, request: hooks.LLMRequest) -> None:
    request.set_system_section("style", "Use short paragraphs.")
```

段落名可以包含 1 到 64 个英文字母、数字、下划线或短横线。正文不能为空，最多 64 KiB。用 `request.remove_system_section("style")` 移除自己的段落。

<!--@include: ../../_shared/hooks.md#sections-->

在钩子返回前按需读取提示词和历史，单次回调最多设置或移除 128 次具名系统指令。

| `request` 上的方法 | 用途 |
| --- | --- |
| `await request.get_system_prompt()` | 读取完整系统提示词 |
| `await request.get_contexts(limit=3, offset=0)` | 取最近三条历史，按时间从早到晚排列。`offset` 从最新消息开始跳过 |
| `async for msg in request.iter_contexts()` | 遍历历史 |
| `request.set_provider(provider_id, model=...)` | 切换提供商，可同时指定模型 |
| `request.set_model(model)` | 指定模型，传入 `None` 恢复默认值 |
| `request.set_prompt(text)` | 替换当前输入的文本，保留附件 |
| `request.append_user_content(text)` | 为本轮输入追加时间等动态提示，避免频繁修改系统指令 |
| `request.append_context(message)` | 追加一条用户或助手消息，不能包含工具调用 |

### LLM 流式输出时

申请 `llm.observe` 后即可按顺序读取主 Agent 的只读增量。`delta` 是新增正文，`reasoning_delta` 是可选的推理增量。

```python
from astrbot_plugin.llm import ChatChunk


@hooks.llm_chunk(batching="moderate")
async def observe(self, chunk: ChatChunk) -> None:
    if chunk.delta:
        self.logger.debug(f"Received {len(chunk.delta)} text characters")
```

<!--@include: ../../_shared/hooks.md#batching-->

### LLM 请求完成时

模型请求结束后可以读取 `content` 和 `reasoning_content`。获得 `llm.modify` 后还可以改写这两个字段。

```python
@hooks.llm_response()
async def measure(self, response: hooks.LLMResponse) -> None:
    self.logger.debug(f"Reply length: {len(response.content or '')}")
```

<!--@include: ../../_shared/hooks.md#agent-->

### Agent 开始运行时

```python
@hooks.agent_start()
async def begin(self, event: MessageEvent | None) -> None:
    self.logger.debug("Agent started")
```

### LLM 工具调用前

`name`、`description` 和 `args` 均为只读。

```python
@hooks.before_tool_call()
async def before_tool(self, call: hooks.ToolCall) -> None:
    self.logger.debug(f"Calling {call.name} with {len(call.args)} arguments")
```

### LLM 工具调用后

工具执行后，`content` 包含结果中所有文本片段拼接而成的字符串。有 `llm.modify` 权限时，给 `result.content` 赋值会用一段文本替换整个结果，包括原有的非文本内容。

```python
@hooks.after_tool_call()
async def after_tool(self, result: hooks.ToolResult) -> None:
    self.logger.debug(f"Finished {result.name}")
```

### Agent 运行完成时

Agent 退出时触发一次，`run_end_reason` 为 `completed`、`error`、`cancelled` 或 `max_steps`。`run_error` 和最终回复 `response` 可能为空。此时会话历史不一定已经保存。

```python
@hooks.agent_end()
async def finish(self, end: hooks.AgentEnd) -> None:
    self.logger.debug(f"Agent stopped: {end.run_end_reason}")
```

<!--@include: ../../_shared/hooks.md#delivery-->

### 发送消息前

追加一个感叹号需要 `message.observe` 和 `message.modify`。

```python
from astrbot_plugin.message_components import Plain


@hooks.before_message_send()
async def decorate(self, result: hooks.MessageResult) -> None:
    result.chain.append(Plain("!"))
```

### 发送消息后

```python
@hooks.after_message_send()
async def sent(self, event: MessageEvent | None) -> None:
    self.logger.debug("Message sent")
```

<!--@include: ../../_shared/hooks.md#plugins-->

`plugin.inspect` 允许读取插件的 `id`、`name`、`version` 和 `runtime_kind` 等信息。`plugin_error` 需要 `llm.observe`，除插件名和方法名外还能读取 `error` 和 `traceback` 文本。

```python
from astrbot_plugin.context import PluginInfo


@hooks.plugin_loaded()
async def loaded(self, plugin: PluginInfo) -> None:
    self.logger.info(f"Loaded {plugin.name}")


@hooks.plugin_unloaded()
async def unloaded(self, plugin: PluginInfo) -> None:
    self.logger.info(f"Unloaded {plugin.name}")


@hooks.plugin_error()
async def failed(self, error: hooks.PluginError) -> None:
    self.logger.error(f"Handler {error.handler_name} failed in {error.plugin_name}")
```
