# 插件存储

短文本、偏好和进度可以存在 AstrBot 主机提供的键值存储中。插件通过 `self.context.storage` 读写数据，`storage.kv` 权限默认授予。键必须是字符串，值必须可表示为 JSON。

## 按会话记住一个单词

用下面的代码替换[最小实例](./simple.md)的 `main.py`。依次发送 `/remember moon` 和 `/recall`，会收到 `moon`。重载插件后再查一次，单词仍在。用 `/forget` 删除当前会话的记录。

```python
from astrbot_plugin import MessageEvent, Star, on


class Main(Star):
    @on.command("remember")
    async def remember(self, event: MessageEvent, word: str):
        await self.context.storage.set(f"word:{event.umo}", word)
        return event.plain_result("Saved.")

    @on.command("recall")
    async def recall(self, event: MessageEvent):
        word = await self.context.storage.get(f"word:{event.umo}", "No word yet.")
        return event.plain_result(str(word))

    @on.command("forget")
    async def forget(self, event: MessageEvent):
        await self.context.storage.delete(f"word:{event.umo}")
        return event.plain_result("Cleared.")
```

同一个插件的所有会话共用键空间。键中包含 `event.umo`，因此群里成员共享这个单词。想让每位成员在同一个群中各自保存一份，可在三个方法中都改用 `f"word:{event.umo}:{event.message.sender.id}"`。

## 查询和清理

| 方法 | 行为 |
| --- | --- |
| `await storage.get(key, default)` | 仅当键不存在时返回默认值。已经保存的 `None` 会原样返回 |
| `await storage.has(key)` | 检查键是否存在 |
| `await storage.keys()`、`await storage.count()` | 列出按升序排列的键，或查询键的数量 |
| `async for key, value in storage.iter_items()` | 按键名升序分批读取，无需一次加载全部值 |

上表中 `storage` 指 `self.context.storage`。`await storage.clear()` 会删除这个插件在**所有会话**中的键值记录。只重置一个会话时，像上例一样删除对应的键。

## 写入本地文件

大文件和缓存可以存放在 `self.context.data_dir`。在异步方法中，可把阻塞的文件操作交给线程执行。

```python
import asyncio

path = self.context.data_dir / "report.txt"
await asyncio.to_thread(path.write_text, "Ready", encoding="utf-8")
```

这个目录位于运行插件的 Runner 上。远程运行时，文件保存在远程机器上。清空主机上的键值存储不会删除这些文件。管理员在 WebUI 中填写的选项请使用[插件配置](./plugin-config.md)。

[查看存储 API](https://astrbotdevs.github.io/astrbot-plugin-sdk/ref/storage/)
