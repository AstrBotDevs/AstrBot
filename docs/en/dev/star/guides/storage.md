# Plugin storage

<span id="simple-kv-storage"></span>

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

`event.unified_msg_origin` identifies the current chat. Members who share that chat can read the same word. For a separate word per sender, use `f"word:{event.unified_msg_origin}:{event.get_sender_id()}"` in all three methods.

<!--@include: ../../_shared/storage.md#methods-->

Plugins share a `Context`. Access `self.context.storage` within your plugin's scope, such as in `initialize()` or a message handler. To use the store in another callback, save `self.storage = self.context.storage` in `initialize()`. The saved handle stays bound to your plugin.

The existing `self.get_kv_data(key, default)`, `self.put_kv_data(key, value)`, and `self.delete_kv_data(key)` methods, available since AstrBot v4.9.2, share the same data with `self.context.storage`. No migration is needed.

<span id="large-file-storage-convention"></span>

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

The directory is `data/plugin_data/<plugin_name>/`. Before v4.30.0, import `get_astrbot_data_path` from `astrbot.core.utils.astrbot_path` and append the `plugin_data` and plugin name directories. Before v4.9.2, supply the plugin name explicitly.
