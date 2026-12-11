# Handling Message Events

Event listeners can receive message content delivered by the platform and implement features such as commands, command groups, and event listening.

Event listener decorators are located in `astrbot.api.event.filter` and must be imported first. Please make sure to import it, otherwise it will conflict with Python's built-in `filter` higher-order function.

```py
from astrbot.api.event import filter, AstrMessageEvent
```

## Messages and Events

AstrBot receives messages delivered by messaging platforms and encapsulates them as `AstrMessageEvent` objects, which are then passed to plugins for processing.

![message-event](https://files.astrbot.app/docs/en/dev/star/guides/message-event.svg)

### Message Events

`AstrMessageEvent` is AstrBot's message event object, which stores information about the message sender, message content, etc.

### Message Object

`AstrBotMessage` is AstrBot's message object, which stores the specific content of messages delivered by the messaging platform. The `AstrMessageEvent` object contains a `message_obj` attribute to retrieve this message object.

```py{11}
class AstrBotMessage:
    """AstrBot's message object"""

    type: MessageType  # Message type
    self_id: str  # Bot's identification ID
    session_id: str  # Session ID. Holds the raw adapter value; the event's session_id is rewritten when Isolate Conversation is enabled.
    message_id: str  # Message ID
    group_id: str = ""  # Group ID, empty if it's a private chat
    sender: MessageMember  # Sender
    message: List[
        BaseMessageComponent
    ]  # Message chain. For example: [Plain("Hello"), At(qq=123456)]
    message_str: str  # The most straightforward plain text message string, concatenating Plain messages (text messages) from the message chain
    raw_message: object
    timestamp: int  # Message timestamp
```

Here, `raw_message` is the **raw message object** from the messaging platform adapter.

> [!WARNING]
> When users enable **Isolate Conversation** (`platform_settings.unique_session`), the `session_id` of group messages is rewritten to a platform-specific composite ID, and `unified_msg_origin` changes along with it. On QQ (`aiocqhttp`), for example, `default:GroupMessage:987654321` becomes `default:GroupMessage:123456789_987654321` (`sender ID_group ID`). The format is not consistent across platforms: Lark (`lark`) uses `sender ID%group ID`.
> If your plugin needs to store or query data per group, use `event.get_group_id()` to get the raw group ID instead of relying on `session_id` or parsing `unified_msg_origin`. Otherwise the same session is identified differently depending on whether the setting is enabled, and lookups will fail.
> The rewrite only happens on platforms that register an isolated-session ID builder; on all others (for example Telegram or Discord) `session_id` stays unchanged. The built value differs per platform: QQ, Slack and Matrix produce `sender ID_group ID`, Lark produces `sender ID%group ID`, Misskey produces `session ID_sender ID`, while **DingTalk returns only the `sender ID` with no group component**. Do not assume that `session_id` contains a group ID on every platform.

### Message Chain

![message-chain](https://files.astrbot.app/docs/en/dev/star/guides/message-chain.svg)

A `message chain` describes the structure of a message. It's an ordered list where each element is called a `message segment`.

Common message segment types include:

- `Plain`: Text message segment
- `At`: Mention message segment
- `Image`: Image message segment
- `Record`: Audio message segment
- `Video`: Video message segment
- `File`: File message segment

Most messaging platforms support the above message segment types.

Additionally, the OneBot v11 platform (QQ personal accounts, etc.) also supports the following common message segment types:

- `Face`: Emoji message segment
- `Node`: A node in a forward message
- `Nodes`: Multiple nodes in a forward message
- `Poke`: Poke message segment

In AstrBot, message chains are represented as lists of type `List[BaseMessageComponent]`.

## Commands

![message-event-simple-command](https://files.astrbot.app/docs/en/dev/star/guides/message-event-simple-command.svg)

```python
from astrbot.api.event import filter, AstrMessageEvent
from astrbot.api.star import Context, Star


class MyPlugin(Star):
    def __init__(self, context: Context):
        super().__init__(context)

    @filter.command("helloworld")  # from astrbot.api.event.filter import command
    async def helloworld(self, event: AstrMessageEvent):
        """This is a hello world command"""
        user_name = event.get_sender_name()
        message_str = event.message_str  # Get the plain text content of the message
        yield event.plain_result(f"Hello, {user_name}!")
```

> [!TIP]
> Commands cannot contain spaces, otherwise AstrBot will parse them as a second parameter. You can use the command group feature below, or use a listener to parse the message content yourself.

## Commands with Parameters

![command-with-param](https://files.astrbot.app/docs/en/dev/star/guides/command-with-param.svg)

AstrBot automatically parses command parameters from type annotations. To capture all remaining text (including spaces) after preceding arguments, use `GreedyStr`:

```python
from astrbot.core.star.filter.command import GreedyStr


@filter.command("add")
async def add(self, event: AstrMessageEvent, a: int, b: int):
    # /add 1 2 -> Result is: 3
    yield event.plain_result(f"Wow! The answer is {a + b}!")


@filter.command("echo", alias={"say"})
async def echo(
    self,
    event: AstrMessageEvent,
    count: int,
    loud: bool = False,
    text: GreedyStr,
):
    # GreedyStr must be last with NO default value; bool params must ALWAYS have a default!
    yield event.plain_result((text.upper() if loud else text) * count)
```

> [!WARNING]
> **Command Parameter Parsing Caveats**:
> - **Never give `GreedyStr` a default value**: writing `text: GreedyStr = ""` silently disables greedy capture. It must be the final parameter; when omitted by the user it receives `""`, and whitespace/newlines are collapsed to single spaces.
> - **Always give `bool` parameters a default value**: an uninitialized `flag: bool` falls back to `bool(raw_str)`, turning `"false"` into `True`. Supply `flag: bool = False` (or `True`) to parse `"true"`/`"yes"`/`"1"` and `"false"`/`"no"`/`"0"`.
> - **Annotate all required parameters**: unannotated required params (`async def cmd(self, event, arg)`) raise `TypeError`. Parameters defaulting to `None` (`arg: str | None = None`) auto-cast digit-only strings to `int`.
> - **Never stack two `@filter.command(...)` decorators** on the same method (AND logic prevents matching); use `alias={"a", "b"}` instead.

## Command Groups

Command groups help you organize commands.

```python
@filter.command_group("math")
def math(self):
    pass


@math.command("add")
async def add(self, event: AstrMessageEvent, a: int, b: int):
    # /math add 1 2 -> Result is: 3
    yield event.plain_result(f"Result is: {a + b}")


@math.command("sub")
async def sub(self, event: AstrMessageEvent, a: int, b: int):
    # /math sub 1 2 -> Result is: -1
    yield event.plain_result(f"Result is: {a - b}")
```

The command group function doesn't need to implement any logic; just use `pass` directly or add comments within the function. Subcommands of the command group are registered using `command_group_name.command`.

When a user doesn't input a subcommand, an error will be reported and the tree structure of the command group will be rendered.

![image](https://files.astrbot.app/docs/source/images/plugin/image-1.png)

![image](https://files.astrbot.app/docs/source/images/plugin/898a169ae7ed0478f41c0a7d14cb4d64.png)

![image](https://files.astrbot.app/docs/source/images/plugin/image-2.png)

Theoretically, command groups can be nested infinitely!

```py
"""
math
├── calc
│   ├── add (a(int),b(int),)
│   ├── sub (a(int),b(int),)
│   ├── help (command with no parameters)
"""


@filter.command_group("math")
def math(self):
    pass


@math.group("calc")  # Note: this is group, not command_group
def calc(self):
    pass


@calc.command("add")
async def add(self, event: AstrMessageEvent, a: int, b: int):
    yield event.plain_result(f"Result is: {a + b}")


@calc.command("sub")
async def sub(self, event: AstrMessageEvent, a: int, b: int):
    yield event.plain_result(f"Result is: {a - b}")


@calc.command("help")
async def calc_help(self, event: AstrMessageEvent):
    # /math calc help
    yield event.plain_result("This is a calculator plugin with add and sub commands.")
```

> [!WARNING]
> **Decorator Stacking Order on Command Groups**:
> - Place `@filter.custom_filter(MyGroupFilter)` **above** `@filter.command_group(...)`, and place `@group.custom_filter(MySubFilter)` **above** `@group.command(...)` (putting it below silently drops the filter).
> - Never place `@filter.permission_type(...)` **above** `@filter.command_group(...)` (raises `AttributeError` at import time); apply it to each `@group.command(...)` subcommand instead.

## Command Aliases

> Available after v3.4.28

You can add different aliases for commands or command groups:

```python
@filter.command("help", alias={"帮助", "helpme"})
async def help(self, event: AstrMessageEvent):
    yield event.plain_result("This is a calculator plugin with add and sub commands.")
```

### Event Type Filtering

#### Receive All

This will receive all events.

```python
@filter.event_message_type(filter.EventMessageType.ALL)
async def on_all_message(self, event: AstrMessageEvent):
    yield event.plain_result("Received a message.")
```

#### Group Chat and Private Chat

```python
@filter.event_message_type(filter.EventMessageType.PRIVATE_MESSAGE)
async def on_private_message(self, event: AstrMessageEvent):
    message_str = event.message_str  # Get the plain text content of the message
    yield event.plain_result("Received a private message.")
```

`EventMessageType` is an `enum.Flag` bitflag enum (combinable with `|`) containing `GROUP_MESSAGE`, `PRIVATE_MESSAGE`, `OTHER_MESSAGE`, and `ALL`.

#### Messaging Platform

```python
@filter.platform_adapter_type(
    filter.PlatformAdapterType.AIOCQHTTP | filter.PlatformAdapterType.QQOFFICIAL
)
async def on_aiocqhttp(self, event: AstrMessageEvent):
    """Only receive messages from AIOCQHTTP and QQOFFICIAL"""
    yield event.plain_result("Received a message")
```

In the current version, `PlatformAdapterType` supports these 20 built-in enum adapters: `AIOCQHTTP`, `QQOFFICIAL`, `QQOFFICIAL_WEBHOOK`, `TELEGRAM`, `WECOM`, `WECOM_AI_BOT`, `LARK`, `DINGTALK`, `DISCORD`, `SLACK`, `KOOK`, `VOCECHAT`, `WEIXIN_OFFICIAL_ACCOUNT`, `SATORI`, `MISSKEY`, `LINE`, `MATRIX`, `WEIXIN_OC`, `MATTERMOST`, `WEBCHAT`, `ALL`.

> [!NOTE]
> `@filter.platform_adapter_type(...)` only matches the built-in enum adapters above; custom third-party adapter names always evaluate to `False`. Match custom adapters by checking `event.get_platform_name()` inside your handler or a `CustomFilter`.

#### Permission Filter

```python
@filter.permission_type(filter.PermissionType.ADMIN, raise_error=True)
@filter.command("test")
async def test(self, event: AstrMessageEvent):
    yield event.plain_result("Admins only")
```

`PermissionType` supports (pass `raise_error=False` to skip silently without sending a denial message):

- `PermissionType.ADMIN`: AstrBot global administrators (`admins_id`) only
- `PermissionType.MEMBER`: regular members and administrators
- `PermissionType.GROUP_ADMIN` (`>= v4.28.1`): AstrBot global administrators in group chats, allowed for everyone in private chats (**does not** check platform-native group admin roles)
- `PermissionType.SHARED_GROUP_ADMIN` (`>= v4.28.1`): AstrBot global administrators in shared (non-isolated) group chats; allowed in private or isolated sessions

> [!WARNING]
> **Never combine `PermissionType` flags with `|`** (e.g., `PermissionType.ADMIN | PermissionType.GROUP_ADMIN`): the filter uses `==` comparison and falls through to `True`, silently allowing every user!

#### Regex Matching

Match message text with `@filter.regex()` (uses `re.search` since `v4.19.3`; supports compiled `re.Pattern` since `v4.23.5`):

```python
import re


@filter.regex(r"^weather\s+(.+)$")
async def on_weather(self, event: AstrMessageEvent):
    match = re.search(r"^weather\s+(.+)$", event.message_str.strip())
    city = match.group(1) if match else ""
    yield event.plain_result(f"Query received: {city}")
```

> [!NOTE]
> `@filter.regex()` matches `event.get_message_str().strip()` **after** `wake_prefix` stripping and does **not** inject capture groups as handler arguments; re-run `re.search()` inside the handler when extracting groups.

#### Custom Filter (`>= v3.4.28`)

Subclass `filter.CustomFilter` and implement `filter(self, event, cfg) -> bool`. Custom filters can be combined with `&` and `|`:

```python
from astrbot.api import AstrBotConfig
from astrbot.api.event import AstrMessageEvent, filter


class VipOnlyFilter(filter.CustomFilter):
    def filter(self, event: AstrMessageEvent, cfg: AstrBotConfig) -> bool:
        return event.get_sender_id() in {"10001", "10002"}


@filter.custom_filter(VipOnlyFilter)  # Pass the class for a single filter, not VipOnlyFilter()
# Combining 2 zero-arg classes works: @filter.custom_filter(FilterA & FilterB)
# Chaining 3+ filters (or parameterized filters) requires instances: @filter.custom_filter(FilterA() & FilterB() & FilterC())
@filter.command("vip")
async def vip_cmd(self, event: AstrMessageEvent):
    yield event.plain_result("VIP command")
```

> [!NOTE]
> Passing a single `CustomFilter()` instance raises `TypeError`, whereas chaining 3 or more filters requires instantiating all operands (`FilterA() & FilterB() & FilterC()`). `raise_error` on `CustomFilter` is currently ignored (returning `False` skips silently).

### Multiple Filters

Multiple filters can be used simultaneously by adding multiple decorators to a function. Filters use `AND` logic, meaning the function will only execute if all filters pass.

```python
@filter.command("helloworld")
@filter.event_message_type(filter.EventMessageType.PRIVATE_MESSAGE)
async def helloworld(self, event: AstrMessageEvent):
    yield event.plain_result("Hello!")
```

### Event Hooks

> [!WARNING]
> - Event hooks **cannot** be combined with `@filter.command`, `@filter.command_group`, `@filter.event_message_type`, `@filter.platform_adapter_type`, or `@filter.permission_type`.
> - **Never place any `yield` statement inside a lifecycle hook** (even in an unreachable branch), as Python compiles it into an async generator and triggers `AssertionError` at runtime. Use `await event.send(...)` or `await self.context.send_message(...)` instead.

#### On Bot Initialization Complete

> Available since `v3.4.35` (cold boot only—never fires on hot-reload or runtime plugin install)

```python
from astrbot.api.event import filter


@filter.on_astrbot_loaded()
async def on_astrbot_loaded(self):
    self.logger.info("AstrBot initialization complete")
```

#### On Platform Adapter Loaded

> Available since `v4.1.0` (fires **once per platform adapter instance** on startup and every platform reload—keep logic idempotent)

```python
@filter.on_platform_loaded()
async def on_platform_loaded(self):
    self.logger.info("Platform adapters loaded")
```

#### Plugin Load / Unload & Error Hooks

> `on_plugin_error` is available since `v4.17.5`; `on_plugin_loaded` and `on_plugin_unloaded` are available since `v4.18.2`.

```python
from astrbot.core.star import StarMetadata


@filter.on_plugin_loaded()
async def on_plugin_loaded(self, metadata: StarMetadata):
    # Also fires for disabled plugins where metadata.activated is False and star_cls is None
    if metadata.activated and metadata.star_cls is not None:
        self.logger.info("Plugin loaded: %s", metadata.name)


@filter.on_plugin_unloaded()
async def on_plugin_unloaded(self, metadata: StarMetadata):
    self.logger.info("Plugin unloaded: %s", metadata.name)


@filter.on_plugin_error()
async def on_plugin_error(
    self,
    event: AstrMessageEvent,
    plugin_name: str | None,
    handler_name: str,
    error: Exception,
    traceback_text: str,
):
    # Fires only for AdapterMessageEvent message handlers (not hooks, llm_tool, initialize/terminate, or background tasks)
    self.logger.error("Plugin %s.%s failed: %s", plugin_name, handler_name, error)
    # Call event.stop_event() to suppress the default error reply
```

#### On Waiting for LLM Request

This hook is triggered when AstrBot is preparing to call the LLM but has not yet acquired the session lock.

It is suitable for sending feedback such as "Waiting for request..." to the user, or for obtaining the LLM request outside the lock without waiting for it to be released.

```python
from astrbot.api.event import filter, AstrMessageEvent


@filter.on_waiting_llm_request()
async def on_waiting_llm(self, event: AstrMessageEvent):
    await event.send(event.plain_result("🤔 Waiting for request..."))
```

> You cannot use yield to send messages here; use `event.send()` directly. Calling `event.stop_event()` inside `on_waiting_llm_request` or `on_llm_request` cancels the pending LLM request.

#### On LLM Request

In AstrBot's default execution flow, the `on_llm_request` hook is triggered before calling the LLM.

You can obtain the `ProviderRequest` object and modify it.

The ProviderRequest object contains all information about the LLM request, including the request text, system prompt, etc.

```python
from astrbot.api.event import filter, AstrMessageEvent
from astrbot.api.provider import ProviderRequest


@filter.on_llm_request()
async def my_custom_hook_1(
    self, event: AstrMessageEvent, req: ProviderRequest
):  # Note there are three parameters
    print(req)  # Print the request text
    req.system_prompt += "Custom system_prompt"  # If there is another suitable approach, avoid using this to append prompts that change every round. It can break prompt caching and greatly increase cost (7 - 20x).
```

> [!WARNING]
> **About appending prompts**
>
> `req.system_prompt += ...` is suitable for stable, long-lived role settings or global rules. Do not append content that changes every round to `system_prompt`, such as the current time, affinity score, status panel, short-term memory snippets, or retrieval summaries. Doing so makes the system prompt different for each request, which can break provider-side prompt caching and significantly increase both cost and time to first token.
>
> For small or medium-sized dynamic prompts that change every round, prefer appending them through `req.extra_user_content_parts`. These parts are added after the current user input as extra user-message content, which is more suitable for dynamic context such as "current time", "character affinity", or "relevant memory snippets":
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
> If the appended content should only affect the current LLM request and should not be persisted into conversation history, call `.mark_as_temp()` (`>= v4.24.2`) to mark it as temporary:
>
> ```python
> req.extra_user_content_parts.append(
>     TextPart(text="<runtime_hint>This hint only applies to the current request.</runtime_hint>").mark_as_temp()
> )
> ```
>
> For long-term memory, knowledge bases, or external system queries that may be large or unnecessary for every round, do not put everything directly into the prompt. Prefer registering them as `llm_tool` functions so the model can call them when needed, or retrieve only a small relevant summary in your plugin and append that summary through `extra_user_content_parts`.

> You cannot use yield to send messages here. If you need to send, please use the `event.send()` method directly.

#### On LLM Response Complete

After the LLM request completes, the `on_llm_response` hook is triggered.

You can obtain the `LLMResponse` object and modify it.

```python
from astrbot.api.event import filter, AstrMessageEvent
from astrbot.api.provider import LLMResponse


@filter.on_llm_response()
async def on_llm_resp(
    self, event: AstrMessageEvent, resp: LLMResponse
):  # Note there are three parameters
    print(resp)
```

> You cannot use yield to send messages here. If you need to send, please use the `event.send()` method directly.

#### On Agent Begin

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
):  # Note there are three parameters
    print("Agent started")
```

> You cannot use yield to send messages here. If you need to send, please use the `event.send()` method directly.

#### Before LLM Tool Call

> Requires AstrBot `>= v4.12.2` (since `v4.30.0`, MCP tools use the unified `mcp__<server>__<tool>` naming convention)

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
    print(tool.name, tool_args)
```

> You cannot use yield to send messages here; use `event.send()` directly. Note that `on_using_llm_tool` supports logging, telemetry, and in-place mutation of `tool_args`, but **cannot block tool execution** (`event.stop_event()` and raised exceptions are ignored).

#### After LLM Tool Call

> Requires AstrBot `>= v4.12.2`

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
    print(tool.name, tool_args, tool_result)
```

> You cannot use yield to send messages here. If you need to send, please use the `event.send()` method directly.

#### On Agent Done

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
        print(resp.completion_text)
```

> Use `event.send()` to send messages here; `yield` is not supported. Stopping the event does not skip the remaining cleanup handlers.

#### Before Sending Message

Before sending a message, the `on_decorating_result` hook is triggered.

You can implement some message decoration here, such as converting to voice, converting to image, adding prefixes, etc.

```python
from astrbot.api.event import filter, AstrMessageEvent
import astrbot.api.message_components as Comp


@filter.on_decorating_result()
async def on_decorating_result(self, event: AstrMessageEvent):
    result = event.get_result()
    if result is None:
        return  # An earlier higher-priority hook may have cleared the result
    chain = result.chain
    print(chain)  # Print the message chain
    chain.append(
        Comp.Plain("!")
    )  # Add an exclamation mark at the end of the message chain
```

> You cannot use yield here; use `event.send()` for extra messages. This hook runs only for passive `yield`ed replies (not `event.send()` / `context.send_message()`; in streaming mode it runs only at `STREAMING_FINISH`).

#### After Message Sent

Triggered after a non-streaming yielded reply is sent to the platform (does not fire for streams, direct `event.send()` / `context.send_message()`, or skipped empty chains; `event.get_result()` is still populated).

```python
from astrbot.api.event import filter, AstrMessageEvent


@filter.after_message_sent()
async def after_message_sent(self, event: AstrMessageEvent):
    pass
```

> You cannot use yield to send messages here. If you need to send, please use the `event.send()` method directly.

### Priority

Commands, event listeners, and event hooks can have priority set to execute before other commands, listeners, or hooks. The default priority is `0`.

```python
@filter.command("helloworld", priority=1)
async def helloworld(self, event: AstrMessageEvent):
    yield event.plain_result("Hello!")
```

## Controlling Event Propagation

```python{6}
@filter.command("check_ok")
async def check_ok(self, event: AstrMessageEvent):
    ok = self.check()  # Your own logic
    if not ok:
        yield event.plain_result("Check failed")
        event.stop_event()  # Always yield BEFORE calling stop_event()
```

> [!WARNING]
> **Never call `event.stop_event()` before `yield`, and never write `yield event.plain_result("Check failed").stop_event()`!** When `event.is_stopped()` is already `True`, the pipeline halts before `ResultDecorateStage` and `RespondStage`, silently dropping the reply.

When event propagation is stopped, all subsequent steps are skipped.

To suppress only AstrBot's default LLM pipeline while letting other plugins continue:

- Any `yield`ed reply or `await event.send(...)` automatically marks a send operation and suppresses the default LLM.
- If your handler returns **without** sending a reply and you do not want the default LLM to run, call `event.should_call_llm(True)` (`>= v3.4.31`; note the inverted boolean polarity: `True` **suppresses** the default LLM, `False` allows it) or `event.stop_event()`.

> [!TIP]
> See the [Plugin API & Version Reference](./api-reference.md) for all 16 `EventType` hooks, filter signatures, and `AstrMessageEvent` methods.
