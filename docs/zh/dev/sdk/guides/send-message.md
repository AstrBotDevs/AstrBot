# 发送消息

| 想做什么 | 调用方式 | 额外权限 |
| --- | --- | --- |
| 回复当前指令或消息 | `return event.plain_result("OK")` | 无 |
| 在处理完成前立即反馈 | `await event.reply("Working…")` | `message.send` |
| 从后台任务向指定会话发送通知 | `await self.context.messages.send(umo, "Done")` | `message.send` |

## 回复文本和图片

把 `menu.png` 放在[最小实例](./simple.md)的 `main.py` 旁边，替换代码并重载插件。发送 `/menu`，插件会把文字和图片组合成一条回复。如果图片缺失，它会请求引用原消息并回复一段文字，引用效果取决于平台支持。

```python
from pathlib import Path

from astrbot_plugin import MessageEvent, Star, on
from astrbot_plugin.message_components import Image, Plain


class Main(Star):
    @on.command("menu")
    async def menu(self, event: MessageEvent):
        path = Path(__file__).with_name("menu.png")
        if not path.is_file():
            return event.plain_result("Menu unavailable.", quote=True)
        return event.chain_result([Plain("Menu"), Image.from_file(path)])
```

- 只发图片时，可以 `return event.image_result(path)`。图片来源可以是 HTTP(S) 地址、本地路径、字节数据或 `AssetRef`。本地文件和字节数据由 SDK 自动上传。
- 处理器需要分多次回复时，用 `yield` 逐条提交结果。每次下游处理完成后，处理器才会继续执行。
- 转发当前事件收到的图片时，可以复用它的 `source`。入站资源引用随事件结束失效，需要跨事件使用时请先[留存副本](https://astrbotdevs.github.io/astrbot-plugin-sdk/ref/assets/)。

## 即时回复和主动发送

将下面的声明合并到 `metadata.yaml`。这个独立的 `main.py` 示例用 `/notifytest` 检查两条发送路径，因此会收到两条不同的消息。

```yaml
capabilities:
  required:
    - id: message.send
```

```python
from astrbot_plugin import MessageEvent, Star, UMO, on


class Main(Star):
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

更多用法见[消息与附件](https://astrbotdevs.github.io/astrbot-plugin-sdk/ref/components/)、[消息发送](https://astrbotdevs.github.io/astrbot-plugin-sdk/ref/messages/)和[消息交互组件](./plugin-views/chat-message.md)。
