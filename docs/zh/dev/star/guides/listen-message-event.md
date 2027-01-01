# 处理消息事件

事件监听器可以收到平台下发的消息内容，可以实现指令、指令组、事件监听等功能。

事件监听器的注册器在 `astrbot.api.event.filter` 下，需要先导入。请务必导入，否则会和 python 的高阶函数 filter 冲突。

```py
from astrbot.api.event import filter, AstrMessageEvent
```

## 消息与事件

AstrBot 接收消息平台下发的消息，并将其封装为 `AstrMessageEvent` 对象，传递给插件进行处理。

![message-event](https://files.astrbot.app/docs/zh/dev/star/guides/message-event.svg)

### 消息事件

`AstrMessageEvent` 是 AstrBot 的消息事件对象，其中存储了消息发送者、消息内容等信息。

### 消息对象

`AstrBotMessage` 是 AstrBot 的消息对象，其中存储了消息平台下发的消息具体内容，`AstrMessageEvent` 对象中包含一个 `message_obj` 属性用于获取该消息对象。

```py{11}
class AstrBotMessage:
    """AstrBot 的消息对象"""

    type: MessageType  # 消息类型
    self_id: str  # 机器人的识别id
    session_id: str  # 会话id。此处保存平台适配器给出的原始值；开启隔离对话后，事件对象的 session_id 会被改写。
    message_id: str  # 消息id
    group_id: str = ""  # 群组id，如果为私聊，则为空
    sender: MessageMember  # 发送者
    message: List[BaseMessageComponent]  # 消息链。比如 [Plain("Hello"), At(qq=123456)]
    message_str: (
        str  # 最直观的纯文本消息字符串，将消息链中的 Plain 消息（文本消息）连接起来
    )
    raw_message: object
    timestamp: int  # 消息时间戳
```

其中，`raw_message` 是消息平台适配器的**原始消息对象**。

> [!WARNING]
> 当用户开启**隔离对话**（`platform_settings.unique_session`，即 WebUI「平台与消息」中的开关）时，群消息的 `session_id` 会被改写为平台相关的复合 ID，`unified_msg_origin` 也随之变化。以 QQ（`aiocqhttp`）为例，`default:GroupMessage:987654321` 会变成 `default:GroupMessage:123456789_987654321`（`发送者ID_群ID`）。各平台的格式并不统一，例如飞书（`lark`）使用 `发送者ID%群ID`。
> 如果插件需要以群为单位存储或查询数据，请使用 `event.get_group_id()` 获取原始群号，而不要直接使用 `session_id` 或解析 `unified_msg_origin`，否则同一会话在隔离对话开启前后的标识会不一致，导致查询不到数据。
> 改写只发生在已注册隔离 ID 构造器的平台上，其余平台（如 Telegram、Discord）的 `session_id` 保持不变。各平台的构造结果并不统一：QQ、Slack、Matrix 为 `发送者ID_群ID`，飞书（`lark`）为 `发送者ID%群ID`，Misskey 为 `会话ID_发送者ID`，而**钉钉（`dingtalk`）只返回 `发送者ID`、不含群号**。请不要假定所有平台的 `session_id` 都包含群号。

### 消息链

![message-chain](https://files.astrbot.app/docs/zh/dev/star/guides/message-chain.svg)

`消息链`描述一个消息的结构，是一个有序列表，列表中每一个元素称为`消息段`。

常见的消息段类型有：

- `Plain`：文本消息段
- `At`：提及消息段
- `Image`：图片消息段
- `Record`：语音消息段
- `Video`：视频消息段
- `File`：文件消息段

大多数消息平台都支持上面的消息段类型。

此外，OneBot v11 平台（QQ 个人号等）还支持以下较为常见的消息段类型：

- `Face`：表情消息段
- `Node`：合并转发消息中的一个节点
- `Nodes`：合并转发消息中的多个节点
- `Poke`：戳一戳消息段

在 AstrBot 中，消息链表示为 `List[BaseMessageComponent]` 类型的列表。

## 指令

![message-event-simple-command](https://files.astrbot.app/docs/zh/dev/star/guides/message-event-simple-command.svg)

```python
from astrbot.api.event import filter, AstrMessageEvent
from astrbot.api.star import Context, Star


class MyPlugin(Star):
    def __init__(self, context: Context):
        super().__init__(context)

    @filter.command("helloworld")  # from astrbot.api.event.filter import command
    async def helloworld(self, event: AstrMessageEvent):
        """这是 hello world 指令"""
        user_name = event.get_sender_name()
        message_str = event.message_str  # 获取消息的纯文本内容
        yield event.plain_result(f"Hello, {user_name}!")
```

> [!TIP]
> 指令不能带空格，否则 AstrBot 会将其解析到第二个参数。可以使用下面的指令组功能，或者也使用监听器自己解析消息内容。

## 带参指令

![command-with-param](https://files.astrbot.app/docs/zh/dev/star/guides/command-with-param.svg)

AstrBot 会自动帮你解析指令的参数。

```python
@filter.command("add")
async def add(self, event: AstrMessageEvent, a: int, b: int):
    # /add 1 2 -> 结果是: 3
    yield event.plain_result(f"Wow! The answer is {a + b}!")
```

## 指令组

指令组可以帮助你组织指令。

```python
@filter.command_group("math")
def math():
    pass


@math.command("add")
async def add(self, event: AstrMessageEvent, a: int, b: int):
    # /math add 1 2 -> 结果是: 3
    yield event.plain_result(f"结果是: {a + b}")


@math.command("sub")
async def sub(self, event: AstrMessageEvent, a: int, b: int):
    # /math sub 1 2 -> 结果是: -1
    yield event.plain_result(f"结果是: {a - b}")
```

指令组函数内不需要实现任何函数，请直接 `pass` 或者添加函数内注释。指令组的子指令使用 `指令组名.command` 来注册。

当用户没有输入子指令时，会报错并，并渲染出该指令组的树形结构。

![image](https://files.astrbot.app/docs/source/images/plugin/image-1.png)

![image](https://files.astrbot.app/docs/source/images/plugin/898a169ae7ed0478f41c0a7d14cb4d64.png)

![image](https://files.astrbot.app/docs/source/images/plugin/image-2.png)

理论上，指令组可以无限嵌套！

```py
"""
math
├── calc
│   ├── add (a(int),b(int),)
│   ├── sub (a(int),b(int),)
│   ├── help (无参数指令)
"""


@filter.command_group("math")
def math():
    pass


@math.group("calc")  # 请注意，这里是 group，而不是 command_group
def calc():
    pass


@calc.command("add")
async def add(self, event: AstrMessageEvent, a: int, b: int):
    yield event.plain_result(f"结果是: {a + b}")


@calc.command("sub")
async def sub(self, event: AstrMessageEvent, a: int, b: int):
    yield event.plain_result(f"结果是: {a - b}")


@calc.command("help")
async def calc_help(self, event: AstrMessageEvent):
    # /math calc help
    yield event.plain_result("这是一个计算器插件，拥有 add, sub 指令。")
```

## 指令别名

> v3.4.28 后

可以为指令或指令组添加不同的别名：

```python
@filter.command("help", alias={"帮助", "helpme"})
async def help(self, event: AstrMessageEvent):
    yield event.plain_result("这是一个计算器插件，拥有 add, sub 指令。")
```

### 事件类型过滤

#### 接收所有

这将接收所有的事件。

```python
@filter.event_message_type(filter.EventMessageType.ALL)
async def on_all_message(self, event: AstrMessageEvent):
    yield event.plain_result("收到了一条消息。")
```

#### 群聊和私聊

```python
@filter.event_message_type(filter.EventMessageType.PRIVATE_MESSAGE)
async def on_private_message(self, event: AstrMessageEvent):
    message_str = event.message_str  # 获取消息的纯文本内容
    yield event.plain_result("收到了一条私聊消息。")
```

`EventMessageType` 是一个 `Enum` 类型，包含了所有的事件类型。当前的事件类型有 `PRIVATE_MESSAGE` 和 `GROUP_MESSAGE`。

#### 消息平台

```python
@filter.platform_adapter_type(
    filter.PlatformAdapterType.AIOCQHTTP | filter.PlatformAdapterType.QQOFFICIAL
)
async def on_aiocqhttp(self, event: AstrMessageEvent):
    """只接收 AIOCQHTTP 和 QQOFFICIAL 的消息"""
    yield event.plain_result("收到了一条信息")
```

当前版本下，`PlatformAdapterType` 支持以下值：`AIOCQHTTP`、`QQOFFICIAL`、`QQOFFICIAL_WEBHOOK`、`TELEGRAM`、`WECOM`、`WECOM_AI_BOT`、`LARK`、`DINGTALK`、`DISCORD`、`SLACK`、`KOOK`、`VOCECHAT`、`WEIXIN_OFFICIAL_ACCOUNT`、`SATORI`、`MISSKEY`、`LINE`、`MATRIX`、`WEIXIN_OC`、`MATTERMOST`、`WEBCHAT`、`ALL`。

#### 管理员指令

```python
@filter.permission_type(filter.PermissionType.ADMIN)
@filter.command("test")
async def test(self, event: AstrMessageEvent):
    pass
```

仅管理员才能使用 `test` 指令。

### 多个过滤器

支持同时使用多个过滤器，只需要在函数上添加多个装饰器即可。过滤器使用 `AND` 逻辑。也就是说，只有所有的过滤器都通过了，才会执行函数。

```python
@filter.command("helloworld")
@filter.event_message_type(filter.EventMessageType.PRIVATE_MESSAGE)
async def helloworld(self, event: AstrMessageEvent):
    yield event.plain_result("你好！")
```

### 事件钩子

> [!TIP]
> 事件钩子不支持与上面的 @filter.command, @filter.command_group, @filter.event_message_type, @filter.platform_adapter_type, @filter.permission_type 一起使用。

#### Bot 初始化完成时

> v3.4.34 后

```python
from astrbot.api.event import filter, AstrMessageEvent


@filter.on_astrbot_loaded()
async def on_astrbot_loaded(self):
    print("AstrBot 初始化完成")
```

#### 等待 LLM 请求时

在 AstrBot 准备调用 LLM 但还未获取会话锁时，会触发 `on_waiting_llm_request` 钩子。

这个钩子适合用于发送"正在等待请求..."等用户反馈提示，亦或是在锁外及时获取LLM请求而不用等到锁被释放。

```python
from astrbot.api.event import filter, AstrMessageEvent


@filter.on_waiting_llm_request()
async def on_waiting_llm(self, event: AstrMessageEvent):
    await event.send(event.plain_result("🤔 正在等待请求..."))
```

> 这里不能使用 yield 来发送消息。如需发送，请直接使用 `event.send()` 方法。

#### LLM 请求时

> 这里不能使用 yield 来发送消息。如需发送，请直接使用 `event.send()` 方法。

AstrBot 在调用模型前触发 `on_llm_request`。插件可以读取或修改本次请求的 `ProviderRequest`。对于稳定的系统指令，建议在每次需要它的请求中声明一个具名段落（Section）。

```python
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.provider import ProviderRequest


@filter.on_llm_request()
async def set_style(self, event: AstrMessageEvent, req: ProviderRequest) -> None:
    req.set_system_section("style", "请使用短段落。")
```

AstrBot 按钩子的执行顺序追加新段落，不提供单独的排序参数。同一插件再次设置同名段落时，内容会在原位置更新。不同插件可以使用相同的名称，`req.remove_system_section("style")` 只会移除当前插件自己的段落。

读取 `req.system_prompt` 可以看到此前各个处理器修改后的完整文本。例如，前一个插件通过 `+=` 追加了一段文字，当前插件再添加 Section 时，这段文字仍然保留。直接赋值或追加的文本仅对本次请求生效。原生 Agent 的会话提示词历史只保存显式声明的 Section。

首次调用时，Core 保存具名指令的快照。后续请求会重新收集当前启用的插件声明，未再次声明的段落会撤销。更新人格或撤销指令后，Core 会重新生成完整提示词。请勿在具名段落中写入密钥和一次性的私密信息。

插件更新段落时，原生 Agent 可以保留原有的提示词前缀，将变更放在对应轮次的用户消息开头，用 `<system-reminder>` 包裹。提醒具有用户消息的优先级，只出现在发给模型的请求中，会话中保存的用户原文保持不变。上下文压缩后，Core 会根据当前段落重新生成完整提示词。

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

#### LLM 流式输出时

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

每段正文或推理的首个增量立即发出。后续增量达到数量上限或等待窗口到期时就发出。切换正文与推理、切换消息片段或结束时会先发出剩余内容。单个增量超过 1,024 个字符时直接发出。

| `batching` | 每批正文增量上限 | 每批推理增量上限 | 等待窗口 |
| --- | ---: | ---: | ---: |
| `light` | 3 | 5 | 25 ms |
| `moderate`（默认） | 9 | 15 | 60 ms |
| `heavy` | 30 | 50 | 200 ms |

需要及时更新界面时可选 `light`，只需定期统计输出时可选 `heavy`。每个钩子可以独立选择，省略参数等同于 `batching="moderate"`。

非流式请求和插件直接调用模型不会触发此钩子。流结束时不会再发送一次完整回复。各观察者独立按序处理，队列满时或模型请求结束时会等待处理完成。只需要最终回复时可使用 `on_llm_response`。

#### LLM 请求完成时

在 LLM 请求完成后，会触发 `on_llm_response` 钩子。

可以获取到 `ProviderResponse` 对象，可以对其进行修改。

```python
from astrbot.api.event import filter, AstrMessageEvent
from astrbot.api.provider import LLMResponse


@filter.on_llm_response()
async def on_llm_resp(
    self, event: AstrMessageEvent, resp: LLMResponse
):  # 请注意有三个参数
    print(resp)
```

> 这里不能使用 yield 来发送消息。如需发送，请直接使用 `event.send()` 方法。

#### Agent 开始运行时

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

> 这里不能使用 yield 来发送消息。如需发送，请直接使用 `event.send()` 方法。

#### LLM 工具调用前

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
    print(tool.name, tool_args)
```

> 这里不能使用 yield 来发送消息。如需发送，请直接使用 `event.send()` 方法。

#### LLM 工具调用后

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
    print(tool.name, tool_args, tool_result)
```

> 这里不能使用 yield 来发送消息。如需发送，请直接使用 `event.send()` 方法。

#### Agent 运行完成时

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
        print(resp.completion_text)
```

> 此处发送消息请使用 `event.send()`，不支持 `yield`。停止事件不会跳过后续清理处理函数。

#### 发送消息前

在发送消息前，会触发 `on_decorating_result` 钩子。

可以在这里实现一些消息的装饰，比如转语音、转图片、加前缀等等

```python
from astrbot.api.event import filter, AstrMessageEvent
import astrbot.api.message_components as Comp


@filter.on_decorating_result()
async def on_decorating_result(self, event: AstrMessageEvent):
    result = event.get_result()
    chain = result.chain
    print(chain)  # 打印消息链
    chain.append(Comp.Plain("!"))  # 在消息链的最后添加一个感叹号
```

> 这里不能使用 yield 来发送消息。这个钩子只是用来装饰 event.get_result().chain 的。如需发送，请直接使用 `event.send()` 方法。

#### 发送消息后

在发送消息给消息平台后，会触发 `after_message_sent` 钩子。

```python
from astrbot.api.event import filter, AstrMessageEvent


@filter.after_message_sent()
async def after_message_sent(self, event: AstrMessageEvent):
    pass
```

> 这里不能使用 yield 来发送消息。如需发送，请直接使用 `event.send()` 方法。

在 OneBot v11（aiocqhttp）上，可在这个钩子中用 `ids = event.get_extra("_sent_message_ids", [])` 读取回复 ID。列表按顺序累积同一事件中协议端返回的整数 ID。需要保存当前结果时，用 `ids.copy()` 复制列表。

直接调用 `await event.send(...)` 后也能读取列表，但调用本身不会触发钩子。`self.context.send_message()` 主动发送的消息不计入列表。

如果后续分段发送失败，之前取得的 ID 仍会保留。若本轮回复中没有一次 `event.send()` 正常返回，框架不会触发这个钩子。

### 优先级

指令、事件监听器、事件钩子可以设置优先级，先于其他指令、监听器、钩子执行。默认优先级是 `0`。

```python
@filter.command("helloworld", priority=1)
async def helloworld(self, event: AstrMessageEvent):
    yield event.plain_result("Hello!")
```

## 控制事件传播

```python{6}
@filter.command("check_ok")
async def check_ok(self, event: AstrMessageEvent):
    ok = self.check()  # 自己的逻辑
    if not ok:
        yield event.plain_result("检查失败")
        event.stop_event()  # 停止事件传播
```

当事件停止传播，后续所有步骤将不会被执行。

假设有一个插件 A，A 终止事件传播之后所有后续操作都不会执行，比如执行其它插件的 handler、请求 LLM。
