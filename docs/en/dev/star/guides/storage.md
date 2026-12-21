# Plugin Storage

## Simple KV Storage

Both in-process and SDK plugins persist key-value pairs through `self.context.storage`. Core keeps a separate store for each plugin ID across all its sessions. A plugin that switches runtimes retains its data as long as its ID stays the same.

SDK plugins use the default `storage.kv` grant to call Core. For per-session state, include `event.umo` in the key for SDK plugins or `event.unified_msg_origin` as in the in-process example below.

```py
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.star import Star


class Main(Star):
    @filter.command("hello")
    async def hello(self, event: AstrMessageEvent):
        storage = self.context.storage
        key = f"greeted:{event.unified_msg_origin}"
        greeted = await storage.get(key, False)
        await storage.set(key, True)
        yield event.plain_result("Welcome back!" if greeted else "Hello!")
```

| Method | Behavior |
| --- | --- |
| `await storage.get(key, default=None)` | Returns the stored value, or `default` only if the key is missing. |
| `await storage.set(key, value)` | Stores a JSON value under a string key, replacing any previous value. |
| `await storage.delete(key)` | Removes one key-value pair. |
| `await storage.has(key)` | Returns `True` if the key exists, even when the stored value is `None`. |
| `await storage.clear()` | Removes all key-value pairs for this plugin across all its sessions. |
| `await storage.keys()` | Returns a list of strings sorted by key in ascending order. |
| `async for key, value in storage.iter_items()` | Iterates over key-value pairs in ascending key order, fetching pages on demand. |
| `await storage.count()` | Returns the number of key-value pairs. |

The SDK makes one RPC per page. Breaking out of the loop skips subsequent pages. For a full list, replace `await storage.items()` with `[item async for item in storage.iter_items()]`.

In-process plugins share a `Context`. Access `self.context.storage` within your plugin's scope, such as in `initialize()` or a message handler. To use the store in another callback, save `self.storage = self.context.storage` in `initialize()`. The saved handle stays bound to your plugin.

The existing `self.get_kv_data(key, default)`, `self.put_kv_data(key, value)`, and `self.delete_kv_data(key)` methods, available since AstrBot v4.9.2, share the same data with `self.context.storage`. No migration is needed.

## Large File Storage Convention

SDK plugins store files in `self.context.data_dir`. Calling `storage.clear()` leaves these files intact.

In-process plugins should store large files under `data/plugin_data/{plugin_name}/`.

You can fetch the plugin data directory with:

```py
from pathlib import Path
# Before AstrBot v4.30.0:
# from astrbot.core.utils.astrbot_path import get_astrbot_data_path
from astrbot.api.util import get_astrbot_data_path

plugin_data_path = (
    Path(get_astrbot_data_path()) / "plugin_data" / self.name
)  # self.name is the plugin name; available in v4.9.2 and above. For lower versions, specify the plugin name yourself.
```
