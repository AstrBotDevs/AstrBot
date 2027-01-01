# 插件存储

`storage.kv` 权限默认授予，无需修改 `metadata.yaml`。

<!--@include: ../../_shared/storage.md#intro-->

```python
from astrbot_plugin import MessageEvent, Star, on


class HelloPlugin(Star):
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

`event.umo` 标识当前消息会话。共用同一个会话的成员可以读取同一个单词。如果希望每人单独保存一个单词，在三个方法中都改用 `f"word:{event.umo}:{event.message.sender.id}"`。

<!--@include: ../../_shared/storage.md#methods-->

<!--@include: ../../_shared/storage.md#files-->

```python
import asyncio

path = self.context.data_dir / "report.txt"
await asyncio.to_thread(path.write_text, "Ready", encoding="utf-8")
```

`self.context.storage.data_dir` 和 `self.context.data_dir` 指向同一目录，位于 Runner 所在机器上。使用远程 Runner 时，文件留在远程机器上。清空主机键值存储不会删除这些文件。
