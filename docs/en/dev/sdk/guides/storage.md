# Plugin storage

Keep short text, preferences and progress in the key-value store provided by the AstrBot host. Use `self.context.storage` with the default `storage.kv` permission. Keys must be strings and values must be JSON-compatible.

## Remember a word per chat

Replace `main.py` in the [minimal example](./simple.md) with the following code. Send `/remember moon` and then `/recall` to get `moon`. Reload the plugin and try again. The word persists. Use `/forget` to delete the current chat's entry.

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

All chats share one key space for the plugin. The example includes `event.umo` in the key, so members of the same group share a word. For a separate word per group member, use `f"word:{event.umo}:{event.message.sender.id}"` in all three methods.

## Inspect and clean up entries

| Method | Behavior |
| --- | --- |
| `await storage.get(key, default)` | Returns the default only if the key is missing. A stored `None` stays `None` |
| `await storage.has(key)` | Checks whether the key exists |
| `await storage.keys()` and `await storage.count()` | List keys in ascending order or count them |
| `async for key, value in storage.iter_items()` | Reads batches in ascending key order without loading every value at once |

Here `storage` stands for `self.context.storage`. Calling `await storage.clear()` deletes this plugin's entries across **all chats**. To reset one chat, delete its key as in the example.

## Write local files

Use `self.context.data_dir` for large files and caches. In an async method, move blocking file operations to a thread.

```python
import asyncio

path = self.context.data_dir / "report.txt"
await asyncio.to_thread(path.write_text, "Ready", encoding="utf-8")
```

This directory lives on the Runner machine. For a remote Runner the files stay on the remote machine. Clearing the host's key-value store leaves them intact. For settings that administrators edit in the WebUI, use [plugin configuration](./plugin-config.md).

[Storage API reference](https://astrbotdevs.github.io/astrbot-plugin-sdk/ref/storage/)
