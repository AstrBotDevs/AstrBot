# 发送消息

| 想做什么 | 调用方式 |
| --- | --- |
| 回复当前指令或消息 | `yield event.plain_result("OK")` |
| 在处理完成前立即反馈 | `await event.send(event.plain_result("Working…"))` |
| 从后台任务向指定会话发送通知 | `await self.context.send_message(umo, chain)` |

<span id="被动消息"></span>

<!--@include: ../../_shared/send-message.md#reply-->

```python
from pathlib import Path

from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.star import Star
from astrbot.api.message_components import Image, Plain


class HelloPlugin(Star):
    @filter.command("menu")
    async def menu(self, event: AstrMessageEvent):
        path = Path(__file__).with_name("menu.png")
        if not path.is_file():
            yield event.plain_result("Menu unavailable.")
            return
        yield event.chain_result([Plain("Menu"), Image.fromFileSystem(path)])
```

只发图片时，使用 `yield event.image_result(str(path))`，也可以传入 HTTP(S) 地址。要分多次回复，在处理器中逐条 `yield`。

```python
yield event.plain_result("Hello!")
yield event.image_result("https://example.com/image.jpg")
```

<span id="主动消息"></span>

<!--@include: ../../_shared/send-message.md#proactive-->

```python
from astrbot.api.event import AstrMessageEvent, MessageChain, filter
from astrbot.api.star import Star


class HelloPlugin(Star):
    @filter.command("notifytest")
    async def notify_test(self, event: AstrMessageEvent):
        await event.send(event.plain_result("Sending a test notification…"))
        await self.notify(event.unified_msg_origin)

    async def notify(self, destination: str) -> None:
        chain = MessageChain().message("Test notification received.")
        await self.context.send_message(destination, chain)
```

后台任务可以先保存 `event.unified_msg_origin` 字符串，之后将它传给 `notify`。`send_message` 也接受 `event.session`，传入裸群号会引发 `ValueError`。若还想带上图片，在 `.message(...)` 后追加 `.file_image("menu.png")`。

开启或关闭隔离对话可能改变会话地址，长期保存前请先了解[消息与事件](./listen-message-event.md#event)。

<!--@include: ../../_shared/send-message.md#media-->

```python
import astrbot.api.message_components as Comp

chain = [
    Comp.At(qq=event.get_sender_id()),
    Comp.Plain("Menu"),
    Comp.Image.fromURL("https://example.com/menu.jpg"),
]
yield event.chain_result(chain)
```

文件、语音和本地视频也可以放入消息链。

```python
Comp.File(file="report.txt", name="report.txt")
Comp.Record(file="voice.wav", url="voice.wav")
Comp.Video.fromFileSystem(path="video.mp4")
```

> [!TIP]
> 在 aiocqhttp 消息适配器中，对于 `plain` 类型的消息，在发送中会使用 `strip()` 方法去除空格及换行符，可以在消息前后添加零宽空格 `\u200b` 以解决这个问题。

<!--@include: ../../_shared/send-message.md#buttons-->

```python
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.star import Star
import astrbot.api.message_components as Comp


class HelloPlugin(Star):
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
        if interaction is None or not isinstance(interaction.data, dict):
            return
        if "item_id" not in interaction.data:
            return
        yield event.plain_result(f"已确认项目：{interaction.data['item_id']}")
```

<!--@include: ../../_shared/send-message.md#behavior-->

`@filter.button_action()` 不传 ID 时接收所有按钮回调。复用同一个 `ActionRow` 实例不会刷新截止时间。

<!--@include: ../../_shared/send-message.md#video-->

```python
@filter.command("video")
async def video(self, event: AstrMessageEvent):
    from astrbot.api.message_components import Video

    clip = Video.fromURL("https://example.com/video.mp4")
    yield event.chain_result([clip])
```

本地视频需要协议端能读取对应文件。

<!--@include: ../../_shared/send-message.md#forward-->

```python
@filter.command("forward")
async def forward(self, event: AstrMessageEvent):
    from astrbot.api.message_components import Node, Plain

    node = Node(
        uin=event.get_sender_id(),
        name=event.get_sender_name(),
        content=[Plain("hi")],
    )
    yield event.chain_result([node])
```

![发送群合并转发消息](https://files.astrbot.app/docs/source/images/plugin/image-4.png)
