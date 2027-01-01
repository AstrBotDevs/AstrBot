# Event hooks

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

Register each lifecycle callback at most once. These decorators take no parentheses and require no observation permissions.

- `startup` runs before the plugin accepts calls. Create clients or register [web routes](./plugin-views/web-api.md) here. Other plugins may still be starting.
- `config_changed` runs after `self.config` has been updated. Compare `event.previous` and `event.current` to identify [configuration](./plugin-config.md) changes.
- `shutdown` runs on stop or reload. Close connections and cancel background tasks promptly. If `event.deadline` is set, finish cleanup before then.

## Registration and permissions {#permissions}

Import `hooks` from `astrbot_plugin` and declare the permissions in [`metadata.yaml`](./plugin-metadata.md#capabilities). Registering a hook requires its observation permission. Editing a payload also requires the listed write permission.

| Decorator | Arguments after `self` | Observe | Modify |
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

For example, merge these two entries into the plugin’s existing permissions to add a system instruction to a request.

```yaml
capabilities:
  required:
    - id: llm.observe
    - id: llm.modify
```

If an optional observation permission is denied, the SDK skips the corresponding hooks. For optional writes, check the grant first with `self.context.capabilities.has("llm.modify")`. Unauthorized `LLMRequest` edits raise `CapabilityDenied`. Core discards unauthorized edits to responses, tool results and message chains.

Use parentheses with the hook decorators. They accept `priority` (default `0`), `id` (unique within the plugin, defaults to the method name) and `description`. If no message is associated with the hook, `event` can be `None`. Omit it if you only need the payload. The remaining examples use this import.

```python
from astrbot_plugin import MessageEvent, hooks
```

<!--@include: ../../_shared/hooks.md#model-->

```python
@hooks.waiting_llm_request()
async def waiting(self, event: MessageEvent | None) -> None:
    self.logger.debug("Waiting for a model request")
```

### On LLM Request

Before the model receives the request, inspect `request.input.content`, `provider_id`, `model` and `context_count`. These properties are read-only. Set a stable system instruction as shown below. Core applies edits when the hook returns successfully.

```python
@hooks.llm_request()
async def set_style(self, request: hooks.LLMRequest) -> None:
    request.set_system_section("style", "Use short paragraphs.")
```

Use 1–64 ASCII letters, digits, underscores or hyphens for the name. Supply nonblank text of at most 64 KiB. Call `request.remove_system_section("style")` to remove your section.

<!--@include: ../../_shared/hooks.md#sections-->

Read prompts and history as needed before the hook returns. Each callback can make up to 128 edits to named system sections.

| Method on `request` | Purpose |
| --- | --- |
| `await request.get_system_prompt()` | Read the full system prompt |
| `await request.get_contexts(limit=3, offset=0)` | Read the latest three messages in chronological order. The offset skips messages from the newest end |
| `async for msg in request.iter_contexts()` | Iterate through history |
| `request.set_provider(provider_id, model=...)` | Switch providers and optionally specify a model |
| `request.set_model(model)` | Select a model or pass `None` to restore the default |
| `request.set_prompt(text)` | Replace the current input text while keeping attachments |
| `request.append_user_content(text)` | Add dynamic hints such as the time to the current input to keep system instructions stable |
| `request.append_context(message)` | Append a user or assistant message without tool calls |

### On LLM Stream Chunk

With `llm.observe` you can read the main agent’s stream in order. A read-only chunk exposes text in `delta` and optional reasoning in `reasoning_delta`.

```python
from astrbot_plugin.llm import ChatChunk


@hooks.llm_chunk(batching="moderate")
async def observe(self, chunk: ChatChunk) -> None:
    if chunk.delta:
        self.logger.debug(f"Received {len(chunk.delta)} text characters")
```

<!--@include: ../../_shared/hooks.md#batching-->

### On LLM Response Complete

Read `content` and `reasoning_content` when the request finishes. With `llm.modify` you may also replace either field.

```python
@hooks.llm_response()
async def measure(self, response: hooks.LLMResponse) -> None:
    self.logger.debug(f"Reply length: {len(response.content or '')}")
```

<!--@include: ../../_shared/hooks.md#agent-->

### On Agent Begin

```python
@hooks.agent_start()
async def begin(self, event: MessageEvent | None) -> None:
    self.logger.debug("Agent started")
```

### Before LLM Tool Call

The `name`, `description` and `args` fields are read-only.

```python
@hooks.before_tool_call()
async def before_tool(self, call: hooks.ToolCall) -> None:
    self.logger.debug(f"Calling {call.name} with {len(call.args)} arguments")
```

### After LLM Tool Call

After execution, `content` combines all text parts of the result into one string. With `llm.modify`, assigning to `result.content` replaces the entire result, including any non-text parts, with one block of text.

```python
@hooks.after_tool_call()
async def after_tool(self, result: hooks.ToolResult) -> None:
    self.logger.debug(f"Finished {result.name}")
```

### On Agent Done

This runs once on exit. The `run_end_reason` is `completed`, `error`, `cancelled` or `max_steps`. Both `run_error` and the final `response` may be absent. Conversation history may still be pending.

```python
@hooks.agent_end()
async def finish(self, end: hooks.AgentEnd) -> None:
    self.logger.debug(f"Agent stopped: {end.run_end_reason}")
```

<!--@include: ../../_shared/hooks.md#delivery-->

### Before Sending Message

Appending an exclamation mark requires both `message.observe` and `message.modify`.

```python
from astrbot_plugin.message_components import Plain


@hooks.before_message_send()
async def decorate(self, result: hooks.MessageResult) -> None:
    result.chain.append(Plain("!"))
```

### After Message Sent

```python
@hooks.after_message_send()
async def sent(self, event: MessageEvent | None) -> None:
    self.logger.debug("Message sent")
```

<!--@include: ../../_shared/hooks.md#plugins-->

With `plugin.inspect` you receive the plugin’s `id`, `name`, `version` and `runtime_kind`. The `plugin_error` hook requires `llm.observe` and includes `error` and `traceback` strings alongside the plugin and method names.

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
