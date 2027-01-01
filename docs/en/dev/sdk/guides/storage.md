# Plugin storage

The `storage.kv` permission is granted by default. Leave `metadata.yaml` unchanged.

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

`event.umo` identifies the current chat. Members who share that chat can read the same word. For a separate word per sender, use `f"word:{event.umo}:{event.message.sender.id}"` in all three methods.

<!--@include: ../../_shared/storage.md#methods-->

<!--@include: ../../_shared/storage.md#files-->

```python
import asyncio

path = self.context.data_dir / "report.txt"
await asyncio.to_thread(path.write_text, "Ready", encoding="utf-8")
```

`self.context.storage.data_dir` and `self.context.data_dir` point to the same directory. It lives on the Runner machine, which can be remote. Clearing the key-value store on the host leaves these files intact.
