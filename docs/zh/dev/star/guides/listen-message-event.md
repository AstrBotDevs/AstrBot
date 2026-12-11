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

AstrBot 会自动帮你解析指令的参数。如果需要把前面参数之后剩余的全部文本（含空格）作为一个参数接收，可使用 `GreedyStr`：

```python
from astrbot.core.star.filter.command import GreedyStr


@filter.command("add")
async def add(self, event: AstrMessageEvent, a: int, b: int):
    # /add 1 2 -> 结果是: 3
    yield event.plain_result(f"Wow! The answer is {a + b}!")


@filter.command("echo", alias={"say"})
async def echo(
    self,
    event: AstrMessageEvent,
    count: int,
    loud: bool = False,
    text: GreedyStr,
):
    # 注意：GreedyStr 必须在最后且不要设置默认值；bool 参数务必给默认值
    yield event.plain_result((text.upper() if loud else text) * count)
```

> [!WARNING]
> **指令参数解析注意点**：
> - **`GreedyStr` 不可设默认值**：必须放在最后一个参数且不要写成 `text: GreedyStr = ""`，否则会静默失效；无尾随参数时会收到 `""`，且空白和换行会先折叠为单个空格。
> - **`bool` 参数必须提供默认值**：不设默认值的 `flag: bool` 会用 `bool(raw_str)` 转换，导致 `"false"` 也被解析为 `True`；提供 `flag: bool = False` 才会正确解析 `"true"`/`"yes"`/`"1"` 与 `"false"`/`"no"`/`"0"`。
> - **必填参数必须带类型注解**：省略注解（如 `async def cmd(self, event, arg)`）会抛 `TypeError`；默认值为 `None`（如 `arg: str | None = None`）时，纯数字参数串会被自动转为 `int`。
> - **不要在同一个方法上叠加两个 `@filter.command(...)`**：多个装饰器按 AND 逻辑求值，永远无法匹配；多触发词请使用 `alias={"a", "b"}`。

## 指令组

指令组可以帮助你组织指令。

```python
@filter.command_group("math")
def math(self):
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
def math(self):
    pass


@math.group("calc")  # 请注意，这里是 group，而不是 command_group
def calc(self):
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

> [!WARNING]
> **指令组叠加装饰器顺序**：
> - `@filter.custom_filter(MyGroupFilter)` 必须放在 `@filter.command_group(...)` **上方**；子指令的 `@group.custom_filter(MySubFilter)` 必须放在 `@group.command(...)` **上方**（放下方会被静默忽略）。
> - `@filter.permission_type(...)` **不可放在 `@filter.command_group(...)` 上方**（会在导入期抛 `AttributeError`），请挂在具体的 `@group.command(...)` 子指令上。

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

`EventMessageType` 是一个 `enum.Flag` 位标志枚举，支持按位或 `|` 组合；包含 `GROUP_MESSAGE`（群聊）、`PRIVATE_MESSAGE`（私聊）、`OTHER_MESSAGE`（其他）与 `ALL`（全部）。

#### 消息平台

```python
@filter.platform_adapter_type(
    filter.PlatformAdapterType.AIOCQHTTP | filter.PlatformAdapterType.QQOFFICIAL
)
async def on_aiocqhttp(self, event: AstrMessageEvent):
    """只接收 AIOCQHTTP 和 QQOFFICIAL 的消息"""
    yield event.plain_result("收到了一条信息")
```

当前版本下，`PlatformAdapterType` 支持以下 20 个内置枚举平台值：`AIOCQHTTP`、`QQOFFICIAL`、`QQOFFICIAL_WEBHOOK`、`TELEGRAM`、`WECOM`、`WECOM_AI_BOT`、`LARK`、`DINGTALK`、`DISCORD`、`SLACK`、`KOOK`、`VOCECHAT`、`WEIXIN_OFFICIAL_ACCOUNT`、`SATORI`、`MISSKEY`、`LINE`、`MATRIX`、`WEIXIN_OC`、`MATTERMOST`、`WEBCHAT`、`ALL`。

> [!NOTE]
> `@filter.platform_adapter_type(...)` 仅支持上述内置枚举适配器；如果传入第三方自定义平台适配器名称，过滤器会恒返回 `False`。如需匹配自定义适配器，请在处理器或 `CustomFilter` 中判断 `event.get_platform_name()`。

#### 权限过滤

```python
@filter.permission_type(filter.PermissionType.ADMIN, raise_error=True)
@filter.command("test")
async def test(self, event: AstrMessageEvent):
    yield event.plain_result("仅管理员可执行")
```

`PermissionType` 支持以下级别（传入 `raise_error=False` 时无权限会静默跳过而不回复提示）：

- `PermissionType.ADMIN`：仅 AstrBot 全局管理员（`admins_id`）可用
- `PermissionType.MEMBER`：普通成员与管理员均可用
- `PermissionType.GROUP_ADMIN`（`>= v4.28.1`）：群聊中要求为 AstrBot 全局管理员，私聊放行（**不是**检查 QQ/Discord/Telegram 平台本身的群管理员身份）
- `PermissionType.SHARED_GROUP_ADMIN`（`>= v4.28.1`）：群聊且未启用会话隔离时要求为 AstrBot 全局管理员，私聊或已隔离会话放行

> [!WARNING]
> **切勿用 `|` 组合多个 `PermissionType`**（例如 `PermissionType.ADMIN | PermissionType.GROUP_ADMIN`）：底层过滤器使用 `==` 比较并在未命中分支时放行，组合标志会导致所有用户都能通过鉴权。

#### 正则表达式匹配

使用 `@filter.regex()` 匹配消息文本（`v4.19.3` 起采用 `re.search`，`v4.23.5` 起支持传入编译后的 `re.Pattern`）：

```python
import re


@filter.regex(r"^天气\s+(.+)$")
async def on_weather(self, event: AstrMessageEvent):
    match = re.search(r"^天气\s+(.+)$", event.message_str.strip())
    city = match.group(1) if match else ""
    yield event.plain_result(f"收到查询：{city}")
```

> [!NOTE]
> `@filter.regex()` 匹配的是已剥离唤醒前缀（`wake_prefix`）后的 `event.get_message_str().strip()`，且**不会**将正则捕获组自动注入处理器参数，需在方法内再次调用 `re.search()` 提取。

#### 自定义过滤算子（`>= v3.4.28`）

继承 `filter.CustomFilter` 并实现 `filter(self, event, cfg) -> bool`，支持使用 `&`（与）和 `|`（或）组合多个自定义过滤器：

```python
from astrbot.api import AstrBotConfig
from astrbot.api.event import AstrMessageEvent, filter


class VipOnlyFilter(filter.CustomFilter):
    def filter(self, event: AstrMessageEvent, cfg: AstrBotConfig) -> bool:
        return event.get_sender_id() in {"10001", "10002"}


@filter.custom_filter(VipOnlyFilter)  # 单个过滤器传类，不要传 VipOnlyFilter() 实例
# 两个无参过滤器可直接组合类：@filter.custom_filter(FilterA & FilterB)
# 串联 3 个及以上过滤器（或带参过滤器）请全部实例化：@filter.custom_filter(FilterA() & FilterB() & FilterC())
@filter.command("vip")
async def vip_cmd(self, event: AstrMessageEvent):
    yield event.plain_result("VIP 专属指令")
```

> [!NOTE]
> 传入单个 `CustomFilter()` 实例会抛出 `TypeError`；但组合 3 个及以上过滤器时，请将每个操作数实例化（`FilterA() & FilterB() & FilterC()`）。另外 `CustomFilter` 上的 `raise_error` 参数当前不生效，返回 `False` 始终静默跳过。

### 多个过滤器

支持同时使用多个过滤器，只需要在函数上添加多个装饰器即可。过滤器使用 `AND` 逻辑。也就是说，只有所有的过滤器都通过了，才会执行函数。

```python
@filter.command("helloworld")
@filter.event_message_type(filter.EventMessageType.PRIVATE_MESSAGE)
async def helloworld(self, event: AstrMessageEvent):
    yield event.plain_result("你好！")
```

### 事件钩子

> [!WARNING]
> - 事件钩子**不支持**与 `@filter.command` / `@filter.command_group` / `@filter.event_message_type` / `@filter.platform_adapter_type` / `@filter.permission_type` 叠加使用。
> - **钩子函数体内严禁出现任何 `yield` 语句**（即使放在不可达分支中也会令 Python 把它编译为异步生成器，导致运行时 `AssertionError`）。如需发消息请调用 `await event.send(...)` 或 `await self.context.send_message(...)`。

#### Bot 初始化完成时

> v3.4.35 起可用（仅冷启动触发，热重载或运行时安装插件不会触发）

```python
from astrbot.api.event import filter


@filter.on_astrbot_loaded()
async def on_astrbot_loaded(self):
    self.logger.info("AstrBot 初始化完成")
```

#### 平台适配器加载完成时

> v4.1.0 起可用（**每个**平台适配器实例启动或重载时都会触发一次，内部逻辑请保持幂等）

```python
@filter.on_platform_loaded()
async def on_platform_loaded(self):
    self.logger.info("消息平台加载完成")
```

#### 插件加载 / 卸载与异常钩子

> `on_plugin_error` 自 `v4.17.5` 起可用；`on_plugin_loaded` / `on_plugin_unloaded` 自 `v4.18.2` 起可用。

```python
from astrbot.core.star import StarMetadata


@filter.on_plugin_loaded()
async def on_plugin_loaded(self, metadata: StarMetadata):
    # 注意：未启用的插件也会触发此钩子，此时 metadata.activated 为 False 且 star_cls 为 None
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
    # 仅捕获 AdapterMessageEvent 消息处理器异常（不含钩子、llm_tool、initialize/terminate 与后台任务）
    self.logger.error("Plugin %s.%s failed: %s", plugin_name, handler_name, error)
    # 调用 event.stop_event() 可屏蔽默认报错回显，改由插件自行处理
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

> 这里不能使用 yield 来发送消息。如需发送，请直接使用 `event.send()` 方法。在 `on_waiting_llm_request` 或 `on_llm_request` 中调用 `event.stop_event()` 可以取消本次 LLM 请求。

#### LLM 请求时

> 这里不能使用 yield 来发送消息。如需发送，请直接使用 `event.send()` 方法。

在 AstrBot 默认的执行流程中，在调用 LLM 前，会触发 `on_llm_request` 钩子。

可以获取到 `ProviderRequest` 对象，可以对其进行修改。

ProviderRequest 对象包含了 LLM 请求的所有信息，包括请求的文本、系统提示等。

```python
from astrbot.api.event import filter, AstrMessageEvent
from astrbot.api.provider import ProviderRequest


@filter.on_llm_request()
async def my_custom_hook_1(
    self, event: AstrMessageEvent, req: ProviderRequest
):  # 请注意有三个参数
    print(req)  # 打印请求的文本
    req.system_prompt += "自定义 system_prompt"  # 如果有其他替代方法，不建议使用此种方式来追加每轮对话都会改变的提示词，否则会破坏缓存，大大增加价格（约增加 7-20 倍的价格）。
    # 如需追加每轮变化的动态上下文，请使用下方介绍的 req.extra_user_content_parts.append(TextPart(...))
```

> [!WARNING]
> **关于提示词的追加**
>
> `req.system_prompt += ...` 适合追加稳定、长期有效的角色设定或全局规则。不建议把每轮都会变化的内容追加到 `system_prompt`，例如当前时间、好感度、状态栏、短期记忆片段、检索摘要等。这类写法会让系统提示词在每轮请求中变化，容易破坏模型服务端的提示词缓存，显著增加请求成本和首 token 延迟。
>
> 对于每轮都会变化、内容量中小的提示词，优先通过 `req.extra_user_content_parts` 追加。它会作为额外的用户消息内容块放在本轮用户输入之后，更适合承载"当前时间""角色好感度""本轮相关记忆片段"等动态上下文：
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
> 如果追加的内容只希望参与本轮 LLM 请求，不希望被持久化到会话历史中，可以调用 `.mark_as_temp()` 标记为临时内容（`>= v4.24.2`）：
>
> ```python
> req.extra_user_content_parts.append(
>     TextPart(text="<runtime_hint>这段提示只在本轮请求中生效。</runtime_hint>").mark_as_temp()
> )
> ```
>
> 对于长期记忆、知识库、外部系统查询等内容量较大或不一定每轮都需要的信息，不建议全部塞进提示词。可以优先注册为 `llm_tool`，让模型在需要时调用；也可以先在插件中检索出本轮真正相关的少量摘要，再放入 `extra_user_content_parts`。

#### LLM 请求完成时

在 LLM 请求完成后，会触发 `on_llm_response` 钩子。

可以获取到 `LLMResponse` 对象，可以对其进行修改。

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

> 适用于 AstrBot 版本 `>= v4.12.2`（`v4.30.0` 起 MCP 工具统一采用 `mcp__<server>__<tool>` 命名）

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

> 这里不能使用 yield 来发送消息。如需发送，请直接使用 `event.send()` 方法。注意 `on_using_llm_tool` 可用于日志、埋点或原地修改 `tool_args`，但**无法阻止工具执行**（调用 `event.stop_event()` 或抛异常均会被忽略）。

#### LLM 工具调用后

> 适用于 AstrBot 版本 `>= v4.12.2`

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
    if result is None:
        return  # 高优先级钩子可能已清空结果
    chain = result.chain
    print(chain)  # 打印消息链
    chain.append(Comp.Plain("!"))  # 在消息链的最后添加一个感叹号
```

> 这里不能使用 yield 来发送消息。这个钩子只作用于被动 `yield` 回复（不触发于 `event.send()` / `context.send_message()`，流式回复仅在结束时触发）。如需发送，请直接使用 `event.send()` 方法。

#### 发送消息后

在非流式被动回复发送到消息平台后，会触发 `after_message_sent` 钩子（流式回复、直接 `event.send()` / `context.send_message()` 与被跳过的空消息链不会触发；此时 `event.get_result()` 仍可读取）。

```python
from astrbot.api.event import filter, AstrMessageEvent


@filter.after_message_sent()
async def after_message_sent(self, event: AstrMessageEvent):
    pass
```

> 这里不能使用 yield 来发送消息。如需发送，请直接使用 `event.send()` 方法。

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
        event.stop_event()  # 务必先 yield 回复，再停止事件传播
```

> [!WARNING]
> **切勿在 `yield` 之前调用 `event.stop_event()`，也切勿写成 `yield event.plain_result("检查失败").stop_event()`**！管线在发现 `event.is_stopped()` 为真后会直接中断后续的装饰与发送阶段，导致该条回复被静默丢弃。

当事件停止传播，后续所有步骤将不会被执行。

如果只想阻止 AstrBot 默认的 LLM 请求链路，但允许其他插件继续处理：

- 任意一次 `yield` 回复或 `await event.send(...)` 都会自动标记已发送操作，从而抑制默认 LLM。
- 如果处理器本身**不发送任何回复**但又不想触发默认 LLM，可调用 `event.should_call_llm(True)`（`>= v3.4.31`；注意布尔语义反转——`True` 表示**禁止**默认 LLM，`False` 为默认允许）或 `event.stop_event()`。

> [!TIP]
> 查看全部 16 类事件钩子签名、过滤器与 `AstrMessageEvent` 方法，请见[插件 API 与版本速查](./api-reference.md)。
