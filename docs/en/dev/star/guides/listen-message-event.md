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

AstrBot will automatically parse command parameters for you.

```python
@filter.command("add")
async def add(self, event: AstrMessageEvent, a: int, b: int):
    # /add 1 2 -> Result is: 3
    yield event.plain_result(f"Wow! The answer is {a + b}!")
```

## Command Groups

Command groups help you organize commands.

```python
@filter.command_group("math")
def math():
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
def math():
    pass


@math.group("calc")  # Note: this is group, not command_group
def calc():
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

`EventMessageType` is an `Enum` type that contains all event types. Current event types are `PRIVATE_MESSAGE` and `GROUP_MESSAGE`.

#### Messaging Platform

```python
@filter.platform_adapter_type(
    filter.PlatformAdapterType.AIOCQHTTP | filter.PlatformAdapterType.QQOFFICIAL
)
async def on_aiocqhttp(self, event: AstrMessageEvent):
    """Only receive messages from AIOCQHTTP and QQOFFICIAL"""
    yield event.plain_result("Received a message")
```

In the current version, `PlatformAdapterType` supports the following values: `AIOCQHTTP`, `QQOFFICIAL`, `QQOFFICIAL_WEBHOOK`, `TELEGRAM`, `WECOM`, `WECOM_AI_BOT`, `LARK`, `DINGTALK`, `DISCORD`, `SLACK`, `KOOK`, `VOCECHAT`, `WEIXIN_OFFICIAL_ACCOUNT`, `SATORI`, `MISSKEY`, `LINE`, `MATRIX`, `WEIXIN_OC`, `MATTERMOST`, `WEBCHAT`, `ALL`.

#### Admin Commands

```python
@filter.permission_type(filter.PermissionType.ADMIN)
@filter.command("test")
async def test(self, event: AstrMessageEvent):
    pass
```

Only admins can use the `test` command.

### Multiple Filters

Multiple filters can be used simultaneously by adding multiple decorators to a function. Filters use `AND` logic, meaning the function will only execute if all filters pass.

```python
@filter.command("helloworld")
@filter.event_message_type(filter.EventMessageType.PRIVATE_MESSAGE)
async def helloworld(self, event: AstrMessageEvent):
    yield event.plain_result("Hello!")
```

### Event Hooks

> [!TIP]
> Event hooks do not support being used together with @filter.command, @filter.command_group, @filter.event_message_type, @filter.platform_adapter_type, or @filter.permission_type.

#### On Bot Initialization Complete

> Available after v3.4.34

```python
from astrbot.api.event import filter, AstrMessageEvent


@filter.on_astrbot_loaded()
async def on_astrbot_loaded(self):
    print("AstrBot initialization complete")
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

> You cannot use yield to send messages here. If you need to send, please use the `event.send()` method directly.

#### On LLM Request

Use `on_llm_request` to inspect or edit the `ProviderRequest` before AstrBot calls the model. For stable instructions, declare a named section on each request where it should apply.

```python
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.provider import ProviderRequest


@filter.on_llm_request()
async def set_style(self, event: AstrMessageEvent, req: ProviderRequest) -> None:
    req.set_system_section("style", "Use short paragraphs.")
```

AstrBot appends new sections as hooks run. There is no separate ordering parameter. Setting the same name again updates the section in place. Names are local to each plugin, so `req.remove_system_section("style")` only removes your plugin's section.

Read `req.system_prompt` to see the current text, including edits from earlier handlers. For example, if another plugin uses `+=` before your hook, its text stays visible when you add a section. Direct assignments and appends affect the current request only. The native agent records only declared sections in the conversation's prompt history.

Core saves a snapshot of named instructions on first use. Each request collects fresh declarations from active plugins and withdraws any sections they omit. A persona change or withdrawal rebuilds the full system prompt. Keep secrets and temporary private data out of named sections.

When a plugin updates a section, the native agent can keep the original prompt prefix and put the change in a `<system-reminder>` at the start of that turn’s user message. The reminder has user-role priority. Only the model request includes the reminder. The stored user message stays unchanged. After context compaction, Core rebuilds the full prompt from the current sections.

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

> You cannot use yield to send messages here. If you need to send, please use the `event.send()` method directly.

#### On LLM Stream Chunk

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

The first increment of each part is delivered immediately. Subsequent increments are combined until the count limit or the time window is reached. Switching between text and reasoning, changing parts or ending the stream flushes the pending batch. Single increments longer than 1,024 characters are delivered directly.

| `batching` | Max text increments | Max reasoning increments | Window |
| --- | ---: | ---: | ---: |
| `light` | 3 | 5 | 25 ms |
| `moderate` (default) | 9 | 15 | 60 ms |
| `heavy` | 30 | 50 | 200 ms |

Use `light` for responsive UI updates or `heavy` for periodic statistics. Each hook can choose independently. Omitting the option selects `moderate`.

Non-streaming requests and direct model calls from plugins skip this hook. The stream never replays the complete response. Each observer processes chunks independently in order. The agent waits when a queue fills and at the end of the model request. Use `on_llm_response` if you only need the final reply.

#### On LLM Response Complete

After the LLM request completes, the `on_llm_response` hook is triggered.

You can obtain the `ProviderResponse` object and modify it.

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
    print(tool.name, tool_args)
```

> You cannot use yield to send messages here. If you need to send, please use the `event.send()` method directly.

#### After LLM Tool Call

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
    chain = result.chain
    print(chain)  # Print the message chain
    chain.append(
        Comp.Plain("!")
    )  # Add an exclamation mark at the end of the message chain
```

> You cannot use yield to send messages here. This hook is only for decorating event.get_result().chain. If you need to send, please use the `event.send()` method directly.

#### After Message Sent

After a message is sent to the messaging platform, the `after_message_sent` hook is triggered.

```python
from astrbot.api.event import filter, AstrMessageEvent


@filter.after_message_sent()
async def after_message_sent(self, event: AstrMessageEvent):
    pass
```

> You cannot use yield to send messages here. If you need to send, please use the `event.send()` method directly.

On OneBot v11 (aiocqhttp), use `ids = event.get_extra("_sent_message_ids", [])` in this hook to read reply IDs. The list accumulates integer IDs returned by OneBot for the same event, in order. Use `ids.copy()` to keep a snapshot.

You can also read the list after `await event.send(...)`. That call alone does not trigger the hook. The list excludes proactive messages sent via `self.context.send_message()`.

If a later segment fails, the list retains earlier IDs. The response stage skips this hook if none of its `event.send()` calls return normally.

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
        event.stop_event()  # Stop event propagation
```

When event propagation is stopped, all subsequent steps will not be executed.

Assuming there's a plugin A, after A terminates event propagation, all subsequent operations will not be executed, such as executing other plugins' handlers or requesting the LLM.
