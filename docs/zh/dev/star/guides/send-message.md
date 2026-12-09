# 消息的发送

> **选型速查**：
> - 在消息处理器（`@filter.command` 等）或 `@filter.llm_tool` 中回复当前消息：使用 `yield event.plain_result(...)` / `image_result(...)` / `chain_result(...)`。
> - 在**不支持 `yield` 的事件钩子**（如 `on_llm_request`、`on_agent_done`）或 `@session_waiter` 回调中回复当前消息：使用 `await event.send(MessageChain(...))`。
> - 在定时任务、后台协程中向指定会话主动推送：使用 `await self.context.send_message(umo, MessageChain(...))`。

## 被动消息

被动消息指的是机器人被动回复消息。

```python
@filter.command("helloworld")
async def helloworld(self, event: AstrMessageEvent):
    yield event.plain_result("Hello!")
    yield event.plain_result("你好！")

    yield event.image_result("path/to/image.jpg")  # 须传 str，不可传 pathlib.Path
    yield event.image_result(
        "https://example.com/image.jpg"
    )  # 发送 URL 图片，务必以 http 或 https 开头
```

> [!WARNING]
> **切勿直接 `yield MessageChain(...)`**：消息管线只投递 `MessageEventResult`，直接 `yield MessageChain` 会被静默丢弃；请始终 `yield event.plain_result(...)` / `event.image_result(...)` / `event.chain_result([...])` / `event.make_result()...`。此外 `event.image_result()` 仅接受本地路径字符串或 `http(s)://` URL（不可传 `Path`、`file://` 或 `base64://`）；`await event.send(...)` 必须传入 `MessageChain`（不可传裸 `str`）。

## 主动消息

主动消息指的是机器人主动推送消息。某些平台可能不支持主动消息发送。

如果是一些定时任务或者不想立即发送消息，可以使用 `event.unified_msg_origin` 得到一个字符串并将其存储，然后在想发送消息的时候使用 `self.context.send_message(unified_msg_origin, chains)` 来发送消息。

```python
from astrbot.api.event import MessageChain


@filter.command("helloworld")
async def helloworld(self, event: AstrMessageEvent):
    umo = event.unified_msg_origin
    message_chain = MessageChain().message("Hello!").file_image("path/to/image.jpg")
    sent = await self.context.send_message(umo, message_chain)
    # sent 为 bool：仅表示是否找到匹配运行中的平台适配器；send_message 跳过回复装饰管线
```

通过这个特性，你可以将 unified_msg_origin 存储起来，然后在需要的时候发送消息。

> [!TIP]
> 关于 unified_msg_origin。
> unified_msg_origin 是一个字符串，记录了一个会话的唯一 ID，AstrBot 能够据此找到属于哪个消息平台的哪个会话。这样就能够实现在 `send_message` 的时候，发送消息到正确的会话。有关 MessageChain，请参见接下来的一节。

> [!WARNING]
> unified_msg_origin 中包含了 `session_id`，而群消息的 `session_id` 会随**隔离对话**（`platform_settings.unique_session`）的开启而改变格式。长期存储 unified_msg_origin 前，请确认插件是否依赖它跨隔离对话开关保持稳定；需要以群为单位定位时，改用 `event.get_group_id()`。详细格式见[处理消息事件](./listen-message-event.md)。上述改写仅对支持隔离的渠道生效。
> `event.get_group_id()` 仅用于识别群，**不能**作为 `Context.send_message` 的发送目标；该参数必须是 `unified_msg_origin` 或 `MessageSession` 对象，传入裸群号会抛出 `ValueError`。

## 富媒体消息

AstrBot 支持发送富媒体消息，比如图片、语音、视频等。使用 `MessageChain` 来构建消息。

```python
import astrbot.api.message_components as Comp


@filter.command("helloworld")
async def helloworld(self, event: AstrMessageEvent):
    chain = [
        Comp.At(qq=event.get_sender_id()),  # At 消息发送者
        Comp.Plain("来看这个图："),
        Comp.Image.fromURL("https://example.com/image.jpg"),  # 从 URL 发送图片
        Comp.Image.fromFileSystem("path/to/image.jpg"),  # 从本地文件目录发送图片
        Comp.Plain("这是一个图片。"),
    ]
    yield event.chain_result(chain)
```

上面构建了一个 `message chain`，也就是消息链，最终会发送一条包含了图片和文字的消息，并且保留顺序。

> [!TIP]
> 在 aiocqhttp 消息适配器中，对于 `plain` 类型的消息，在发送中会使用 `strip()` 方法去除空格及换行符，可以在消息前后添加零宽空格 `\u200b` 以解决这个问题。

类似地，

**引用回复 `Reply`**

```python
# 发送引用回复（必须搭配非空 Plain 或媒体段，单独 yield Reply 会被视为空消息丢弃）
yield event.chain_result([
    Comp.Reply(id=event.message_obj.message_id),
    Comp.Plain("收到你的消息了！"),
])

# 读取入站消息中的引用内容
for seg in event.get_messages():
    if isinstance(seg, Comp.Reply):
        quoted_text = seg.message_str or ""
        quoted_sender = seg.sender_id
```

**文件 `File`**

`File` 没有 `from*` 工厂方法且 `name` 为必填参数；发送远程文件**必须传 `url=` 而非 `file=`**；在异步处理器中读取入站文件请调用 `await seg.get_file()`（同步 `.file` 属性会拒绝阻塞事件循环并返回 `""`）：

```python
# 发送本地文件 / 远程文件
local_file = Comp.File(name="report.txt", file="path/to/report.txt")
remote_file = Comp.File(name="report.pdf", url="https://example.com/report.pdf")

# 异步处理器中下载入站文件，并登记在事件结束后自动删除临时文件
local_path = await file_seg.get_file()
if local_path:
    event.track_temporary_local_file(local_path)
```

> [!TIP]
> **入站临时文件与后台任务**：框架会在事件处理结束的 `finally` 块中自动删除已登记的入站媒体临时文件。若你要把下载后的本地路径交给后台 `asyncio.create_task()` 异步处理，请先调用 `event.untrack_temporary_local_file(path)`（`>= v4.28.1`）取消自动删除，并在后台任务完成后自行清理。

**语音 `Record`**

```python
# 支持 fromFileSystem / fromURL / fromBase64（无 fromBytes/fromIO）
# 注意：RespondStage 发送语音时会自动将 Record 与其他消息段拆开独立发送
rec = Comp.Record.fromFileSystem("path/to/record.wav")
rec_url = Comp.Record.fromURL("https://example.com/voice.mp3")
```

**视频 `Video`**

```python
# 支持 fromFileSystem / fromURL / fromBase64（无 fromBytes / fromIO / convert_to_base64）
video_local = Comp.Video.fromFileSystem(path="path/to/video.mp4")
video_remote = Comp.Video.fromURL(url="https://example.com/video.mp4")
```

> [!NOTE]
> `Image` / `Record` / `Video` / `File` 的 `register_to_file_service()` 要求先在配置中设置 `callback_api_base`，否则会抛异常；`convert_to_file_path()` 会在 `data/temp/` 落盘临时文件，如需自动清理请配合 `event.track_temporary_local_file()`。

## 交互按钮（`>= v4.29.4`）

使用 `ActionRow` 包装 `Button`，并通过 `@filter.button_action("按钮 ID")` 接收点击。下面的方法可以添加到现有的 `Star` 插件类中。

按钮动作和样式分别通过 `Button.CallbackAction`、`Button.UrlAction` 和 `Button.Style` 创建；`ActionRow` 是独立的消息组件。

目前的平台支持情况：

| 支持方式 | 平台 |
| --- | --- |
| 回调按钮和链接按钮 | QQ 官方机器人、Telegram、飞书（Lark）、钉钉、Discord、Slack、LINE、KOOK、Satori、企业微信（含微信客服）、企业微信 AI Bot、WebChat |
| 回调按钮，URL 动作显示为普通链接 | Mattermost |
| 文字或链接回退，不触发按钮回调 | OneBot v11（aiocqhttp）、Misskey、微信公众号、微信个人号（weixin_oc） |

Satori 的按钮支持取决于所连接的平台和客户端。Mattermost 的回调按钮需要配置可由 Mattermost 服务访问的回调地址。对于使用文字回退的平台，建议设置 `fallback_text`，说明可用的文字指令。

```python
from astrbot.api.event import AstrMessageEvent, filter
import astrbot.api.message_components as Comp


@filter.command("buttons")
async def buttons(self, event: AstrMessageEvent):
    yield event.chain_result([
        Comp.Plain("请选择操作："),
        Comp.ActionRow(
            buttons=[
                Comp.Button(
                    id="my_plugin:confirm",
                    label="确认",
                    action=Comp.Button.CallbackAction(data={"item_id": 42}),
                    style=Comp.Button.Style.PRIMARY,
                ),
                Comp.Button(
                    id="my_plugin:docs",
                    label="文档",
                    action=Comp.Button.UrlAction(url="https://docs.astrbot.app"),
                ),
            ],
            action_timeout=60,
            fallback_text="当前平台不支持按钮，请使用文字指令。",
        ),
    ])


@filter.button_action("my_plugin:confirm")
async def confirm(self, event: AstrMessageEvent):
    interaction = event.get_button_interaction()
    if interaction is None:
        return
    yield event.plain_result(f"已确认项目：{interaction.data['item_id']}")
```

- `action_timeout` 是这一行回调按钮的有效期，单位为秒，必须是有限正数；默认 `None`，表示不限时。从这行按钮首次渲染发送时开始计时，同一行共享截止时间。复用同一个 `ActionRow` 实例不会刷新有效期；要重新计时，请创建新的实例。
- 截止时间会随回调数据持久化，重启不会重置。到期后的点击会提示“按钮已过期，请重新发起操作。 / This button has expired. Please start again.”，不会执行插件处理器。Telegram 使用弹窗，Discord 和 Slack 使用仅点击者可见的回复，其余平台通过消息回复（企业微信 AI Bot 更新卡片）。重复点击仍会提示。已经受理的操作可以继续执行，按钮可能仍显示在原消息中。
- `Button.Style` 可选值：`DEFAULT`、`PRIMARY`、`SUCCESS`、`DANGER`。
- `Button.CallbackAction.data` 须为严格 JSON 兼容值（不允许 `NaN`/`Inf`/`set`/`bytes`），点击后通过 `interaction.data` 读取（可能为 `None`）。`ButtonInteraction` 字段包括：`action_id: str`、`data: Any | None`、`interaction_id: str`、`source_message_id: str | None`、`callback_data: str | None`。建议给 `Button.id` 加插件名前缀。
- `Button.UrlAction` 只打开链接，不触发插件回调，也不受 `action_timeout` 限制。`fallback_text` 用于不支持按钮的平台，不是过期提示。
- `@filter.button_action()` 不指定 ID 时匹配所有按钮回调。按钮点击事件在管线中相互隔离，**只**会触发 `@filter.button_action`，不会进入普通消息监听器或默认 LLM。
- **切勿单独 `yield event.chain_result([Comp.ActionRow(...)])`**：`RespondStage` 校验非空消息链时不会将 `ActionRow`、`Button`、`AtAll` 或 `Reply` 视为有效内容，务必搭配至少一个非空 `Comp.Plain(...)` 或媒体组件。

## 发送视频消息

```python
from astrbot.api.event import filter, AstrMessageEvent


@filter.command("test")
async def test(self, event: AstrMessageEvent):
    from astrbot.api.message_components import Video

    # fromFileSystem 需要用户的协议端和机器人端处于一个系统中。
    video = Video.fromFileSystem(path="test.mp4")
    # 更通用
    video = Video.fromURL(url="https://example.com/video.mp4")
    yield event.chain_result([video])
```

![发送视频消息](https://files.astrbot.app/docs/source/images/plugin/db93a2bb-671c-4332-b8ba-9a91c35623c2.png)

## `MessageChain` 链式构建与平台控制

`MessageChain` 支持链式拼接消息段并附带发送元信息：

```python
from astrbot.api.event import MessageChain

# 主动推送（context.send_message / event.send）
chain = (
    MessageChain()
    .at("Alice", "123456")            # >= v3.5.1
    .message(" 请查看报告")
    .file_image("path/to/report.png")
    .use_markdown(False)              # >= v4.24.2；v4.30.0 起 QQ 官方主动消息默认 Markdown，可借此强制纯文本
)
await self.context.send_message(event.unified_msg_origin, chain)

# 被动回复控制文转图（use_t2i 仅对 yield 的 MessageEventResult 生效，且需文本超过字数阈值）
yield event.make_result().message("一段较长的报告正文...").use_t2i(False)
```

常用链式方法：`message()`、`at()`、`at_all()`、`url_image()`、`file_image()`、`base64_image()`（须传纯 Base64 字符串，不要带 `base64://` 或 `data:image/...;base64,` 前缀）、`use_t2i()`（被 `event.send()` 与 `context.send_message()` 忽略；短文本强制出图请直接用 `await self.text_to_image()`）、`use_markdown()`、`derive()`（始终返回普通 `MessageChain`，且 `chain=None` 产生空链）、`squash_plain()`（链为空时返回 `None`）、`get_plain_text()`（各 `Plain` 段以空格 `" "` 拼接）。（`MessageChain.error()` 已废弃，请改用 `message()`。）

## 流式输出、表情回应与输入中状态

### 流式输出（`>= v3.5.3`）

生成器每次须 `yield` 包含**增量文本**的 `MessageChain`（不可 yield 裸 `str` 或累计全文）；在原生流式平台上可产出 `MessageChain(type="break")` 强制分段。

- 在非流式适配器上：`use_fallback=False` 会将所有增量缓冲后合并为**单条消息**发送；`use_fallback=True` 则按句号等标点实时分段发送。
- 如果通过 `MessageEventResult.set_async_stream(gen())` 走被动回复流式输出，**必须同时设置** `.set_result_content_type(ResultContentType.STREAMING_RESULT)`。

```python
from astrbot.api.event import MessageChain, ResultContentType
import astrbot.api.message_components as Comp


async def stream_gen():
    for delta in ["你好，", "这是流式回复。"]:
        yield MessageChain([Comp.Plain(delta)])


# 方式一：直接发送流式消息
await event.send_streaming(stream_gen(), use_fallback=True)

# 方式二：通过 MessageEventResult 被动流式返回
yield (
    event.make_result()
    .set_async_stream(stream_gen())
    .set_result_content_type(ResultContentType.STREAMING_RESULT)
)
```

### 表情回应与输入中状态

- **表情回应**（`>= v4.3.0`）：`await event.react(emoji)`。仅 `discord`、`telegram`、`lark` 实现了原生表情回应——注意 **`lark`（飞书）必须传飞书 `emoji_type` 枚举名（如 `"THUMBSUP"`、`"SMILE"`），传入 Unicode `"👍"` 会报接口错误**。其余 17 个平台会降级为发送一条普通文本消息并抑制默认 LLM。
- **输入中状态**：`await event.send_typing()`（`>= v4.16.0`，仅 `telegram` / `webchat` / `weixin_oc` 实现）/ `await event.stop_typing()`（`>= v4.22.2`，仅 `weixin_oc` 实现），其余平台静默跳过。

## 发送群合并转发消息

> 大多数平台都不支持此种消息类型，当前适配情况：OneBot v11

单节点可使用 `Node`，多节点可使用 `Nodes`（`>= v3.4.31`）：

```py
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.message_components import Image, Node, Nodes, Plain


@filter.command("test")
async def test(self, event: AstrMessageEvent):
    nodes = Nodes(
        nodes=[
            Node(
                uin="905617992",
                name="Soulter",
                content=[Plain("hi"), Image.fromFileSystem("test.jpg")],
            ),
            Node(
                uin="905617992",
                name="Soulter",
                content=[Plain("第二条转发内容")],
            ),
        ]
    )
    yield event.chain_result([nodes])
```

![发送群合并转发消息](https://files.astrbot.app/docs/source/images/plugin/image-4.png)
