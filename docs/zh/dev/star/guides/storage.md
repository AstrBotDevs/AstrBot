# 插件存储

<span id="简单-kv-存储"></span>

<!--@include: ../../_shared/storage.md#intro-->

```python
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.star import Star


class HelloPlugin(Star):
    @filter.command("remember")
    async def remember(self, event: AstrMessageEvent, word: str):
        await self.context.storage.set(f"word:{event.unified_msg_origin}", word)
        yield event.plain_result("Saved.")

    @filter.command("recall")
    async def recall(self, event: AstrMessageEvent):
        word = await self.context.storage.get(f"word:{event.unified_msg_origin}", "No word yet.")
        yield event.plain_result(str(word))

    @filter.command("forget")
    async def forget(self, event: AstrMessageEvent):
        await self.context.storage.delete(f"word:{event.unified_msg_origin}")
        yield event.plain_result("Cleared.")
```

`event.unified_msg_origin` 标识当前消息会话。共用同一个会话的成员可以读取同一个单词。如果希望每人单独保存一个单词，在三个方法中都改用 `f"word:{event.unified_msg_origin}:{event.get_sender_id()}"`。

<!--@include: ../../_shared/storage.md#methods-->

多个插件共享 `Context`。请在插件作用域内获取 `self.context.storage`，例如在 `initialize()` 或消息处理器中。需要在其他回调中访问时，可以在 `initialize()` 中保存 `self.storage = self.context.storage`，回调中直接使用这个已绑定到当前插件的对象。

从 AstrBot v4.9.2 开始提供的 `self.get_kv_data(key, default)`、`self.put_kv_data(key, value)` 和 `self.delete_kv_data(key)` 与 `self.context.storage` 共用同一份数据，无需迁移。

<span id="存储大文件规范"></span>

<!--@include: ../../_shared/storage.md#files-->

```python
import asyncio
from pathlib import Path

from astrbot.api.util import get_astrbot_plugin_data_path

directory = Path(get_astrbot_plugin_data_path()) / self.name
await asyncio.to_thread(directory.mkdir, parents=True, exist_ok=True)
path = directory / "report.txt"
await asyncio.to_thread(path.write_text, "Ready", encoding="utf-8")
```

这里的目录为 `data/plugin_data/<插件名>/`。在 v4.30.0 之前可从 `astrbot.core.utils.astrbot_path` 导入 `get_astrbot_data_path`，再拼接 `plugin_data` 和插件名这两级目录。v4.9.2 之前请手动指定插件名。
