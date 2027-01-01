# 发送消息

| 想做什么 | 调用方式 | 额外权限 |
| --- | --- | --- |
| 回复当前指令或消息 | `return event.plain_result("OK")` | 无 |
| 在处理完成前立即反馈 | `await event.reply("Working…")` | `message.send` |
| 从后台任务向指定会话发送通知 | `await self.context.messages.send(umo, "Done")` | `message.send` |

<!--@include: ../../_shared/send-message.md#reply-->

```python
from pathlib import Path

from astrbot_plugin import MessageEvent, Star, on
from astrbot_plugin.message_components import Image, Plain


class HelloPlugin(Star):
    @on.command("menu")
    async def menu(self, event: MessageEvent):
        path = Path(__file__).with_name("menu.png")
        if not path.is_file():
            return event.plain_result("Menu unavailable.", quote=True)
        return event.chain_result([Plain("Menu"), Image.from_file(path)])
```

`quote=True` 请求平台引用原消息，实际效果取决于平台支持。

- 只发图片时，可以 `return event.image_result(path)`。图片来源可以是 HTTP(S) 地址、本地路径、字节数据或 `AssetRef`。本地文件和字节数据由 SDK 自动上传。
- 处理器需要分多次回复时，用 `yield` 逐条提交结果。每次下游处理完成后，处理器才会继续执行。
- 转发当前事件收到的图片时，可以复用它的 `source`。入站资源引用随事件结束失效，需要跨事件使用时请先[留存副本](#assets)。

<!--@include: ../../_shared/send-message.md#proactive-->

先将 `message.send` 合并到 [`metadata.yaml`](./plugin-metadata.md#capabilities)，再用以下示例替换 `main.py`。

```yaml
capabilities:
  required:
    - id: message.send
```

```python
from astrbot_plugin import MessageEvent, Star, UMO, on


class HelloPlugin(Star):
    @on.command("notifytest")
    async def notify_test(self, event: MessageEvent):
        await event.reply("Sending a test notification…", quote=True)
        await self.notify(event.umo)

    async def notify(self, destination: UMO) -> None:
        await self.context.messages.send(
            umo=destination, content="Test notification received."
        )
```

`event.reply()` 直接通过当前平台事件发送，绕过回复结果流水线。仅在原事件仍在处理时使用。发完后再 `return` 或 `yield` 相同内容会让用户收到重复消息。

后台任务只需保留 `event.umo` 这样的目标会话地址。将其传给上面的 `notify` 方法，即使原事件已经结束也可以发通知。`messages.send()` 要求传入 `UMO` 对象，请保留它的结构。

`await event.reply(...)` 完成后返回 `None`。`await self.context.messages.send(...)` 返回 `SendReceipt`，当前 Core 返回的 `message_id` 可能是空字符串。找不到平台实例时，主动发送会抛出 `astrbot_plugin.errors.NotFound`。

开启或关闭隔离对话可能改变会话地址，长期保存前请先了解[消息与事件](./listen-message-event.md#event)。

<!--@include: ../../_shared/send-message.md#media-->

`event.chain_result()`、`event.reply()` 和 `self.context.messages.send()` 都接受字符串、单个消息段、消息段序列或 `astrbot_plugin.messages.MessageChain`。消息链可按顺序遍历，`chain.text` 只拼接其中的 `Plain` 文本。

```python
import astrbot_plugin.message_components as Comp

chain = [
    Comp.At(user_id=event.message.sender.id),
    Comp.Plain("Menu"),
    Comp.Image.from_url("https://example.com/menu.jpg"),
]
return event.chain_result(chain)
```

文件、语音和本地视频也可以放入消息链。

```python
Comp.File.from_file("report.txt", filename="report.txt")
Comp.Record.from_file("voice.wav")
Comp.Video.from_file("video.mp4")
```

对于 `Image`、`Record`、`Video` 和 `File`，用 `from_url()` 传入 HTTP(S) 地址，用 `from_file()` 读取 Runner 本地文件，或用 `from_bytes()` 直接传入字节。已经有主机资源时，可以直接构造 `Image(ref)`。

### 跨消息留存图片 {#assets}

要在下一条消息中使用图片，请在当前事件结束前调用 `self.context.assets.retain()`。它在主机上创建一份独立副本，返回新的 `AssetRef`。只保存原引用的 ID 无法延长原图的有效期。

沿用上面的 `message.send` 权限，将下面的代码放入 `main.py`。在支持图文混发的平台上，发送带图片的 `/keep_pic`，再在同一会话中发送 `/show_pic`。插件把副本的 ID 保存到[键值存储](./storage.md#storage-api)，每位发送者只能取回自己最近留存的图片。

```python
from datetime import timedelta

from astrbot_plugin import MessageEvent, Star, on
from astrbot_plugin.assets import AssetRef
from astrbot_plugin.errors import CapabilityDenied
from astrbot_plugin.message_components import Image


class HelloPlugin(Star):
    @on.command("keep_pic")
    async def keep_pic(self, event: MessageEvent):
        key = f"photo:{event.umo}:{event.message.sender.id}"
        for part in event.message.chain:
            if isinstance(part, Image) and isinstance(part.source, AssetRef):
                copy = await self.context.assets.retain(
                    part.source, lifetime=timedelta(minutes=10)
                )
                await self.context.storage.set(key, copy.id)
                return event.plain_result("Saved for 10 minutes.")
        return event.plain_result("Attach an image to /keep_pic.")

    @on.command("show_pic")
    async def show_pic(self, event: MessageEvent):
        key = f"photo:{event.umo}:{event.message.sender.id}"
        asset_id = await self.context.storage.get(key)
        if not asset_id:
            return event.plain_result("Send /keep_pic with an image first.")
        try:
            await event.reply(Image(AssetRef(id=asset_id)))
        except CapabilityDenied:
            return event.plain_result("Image unavailable. Please save it again.")
```

`assets.transfer` 和 `storage.kv` 默认授予。图片过期后，存储中的 ID 仍然存在，再发一次 `/keep_pic` 即可替换它。

| 资源操作 | 用法 |
| --- | --- |
| `await assets.upload(path_or_bytes)` | 从 Runner 的 `Path` 或字节创建主机资源，可传 `filename` 和 `media_type` |
| `await assets.retain(ref)` | 在主机上留存副本，原引用仍按原计划失效 |
| `await assets.download(ref)` | 下载到 Runner，返回本地 `Path`。用完后自行删除文件 |
| `await assets.release(ref)` | 提前释放插件自己的资源。释放后不要复用该引用 |
| `async with assets.temporary(path_or_bytes) as ref` | 上传一次性资源，退出代码块时自动释放 |

这里的 `assets` 是 `self.context.assets`。`upload` 和 `retain` 默认使用 `lifetime="persistent"`，请在用完后主动释放。也可以指定 `"event"`（当前事件结束时失效）、`"temporary"`（一小时）或正值 `timedelta`。

<!--@include: ../../_shared/send-message.md#buttons-->

```python
from astrbot_plugin import MessageEvent, Star, on
import astrbot_plugin.message_components as Comp


class HelloPlugin(Star):
    @on.command("buttons")
    async def buttons(self, event: MessageEvent):
        return event.chain_result([
            Comp.Plain("请选择操作："),
            Comp.ActionRow(
                buttons=(
                    Comp.Button(
                        id="my_plugin:confirm",
                        label="确认",
                        action=Comp.CallbackAction(data={"item_id": 42}),
                        style=Comp.ButtonStyle.PRIMARY,
                    ),
                    Comp.Button(
                        id="my_plugin:docs",
                        label="文档",
                        action=Comp.UrlAction(url="https://docs.astrbot.app"),
                    ),
                ),
                action_timeout=60,
                fallback_text="当前平台不支持按钮，请使用文字指令。",
            ),
        ])

    @on.button_action("my_plugin:confirm")
    async def confirm(self, event: MessageEvent):
        interaction = event.get_button_interaction()
        if interaction is None or not isinstance(interaction.data, dict):
            return
        if "item_id" not in interaction.data:
            return
        return event.plain_result(f"已确认项目：{interaction.data['item_id']}")
```

<!--@include: ../../_shared/send-message.md#behavior-->

`@on.button_action()` 不传 ID 时接收所有按钮回调。按钮回调无需申请 `message.receive`。

<!--@include: ../../_shared/send-message.md#video-->

```python
@on.command("video")
async def video(self, event: MessageEvent):
    from astrbot_plugin.message_components import Video

    clip = Video.from_url("https://example.com/video.mp4")
    return event.chain_result([clip])
```

<!--@include: ../../_shared/send-message.md#forward-->

```python
@on.command("forward")
async def forward(self, event: MessageEvent):
    from astrbot_plugin.message_components import Node, Plain

    node = Node(
        sender_id=event.message.sender.id,
        sender_name=event.message.sender.name,
        content=[Plain("hi")],
    )
    return event.chain_result([node])
```

![发送群合并转发消息](https://files.astrbot.app/docs/source/images/plugin/image-4.png)
