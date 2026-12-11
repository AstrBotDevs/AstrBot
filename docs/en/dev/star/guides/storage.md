# Plugin Storage

> **Quick choice**: Use `Star` built-in async KV storage (`>= v4.9.2`) for lightweight state (flags, counters, bindings). Store files, SQLite databases, or caches in `StarTools.get_data_dir()` (`>= v3.5.3`). **Never persist runtime data inside the plugin's source directory**, as plugin updates will overwrite it.

## Simple KV Storage (`>= v4.9.2`)

`Star` provides per-plugin isolated async key-value methods backed by a SQLite JSON column supporting `int`, `float`, `str`, `bool`, `dict`, `list`, and `None`. Since `v4.26.2`, KV data is automatically removed when the plugin is uninstalled.

```python
import base64
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.star import Context, Star


class MyPlugin(Star):
    def __init__(self, context: Context):
        super().__init__(context)

    @filter.command("hello")
    async def hello(self, event: AstrMessageEvent):
        """KV storage example."""
        await self.put_kv_data("greeted", True)
        greeted = await self.get_kv_data("greeted", False)  # `default` is required
        # Base64-encode binary payloads before storing
        await self.put_kv_data("blob", base64.b64encode(b"raw").decode("ascii"))
        await self.delete_kv_data("greeted")
        yield event.plain_result(f"greeted={greeted}")
```

> [!WARNING]
> - `get_kv_data(key, default)` has **no default value** for `default`; calling `await self.get_kv_data("k")` raises `TypeError`.
> - Do not pass raw `bytes` to `put_kv_data()`—the SQLite JSON serializer raises `TypeError: Object of type bytes is not JSON serializable`. Dictionary keys are also coerced to `str` on reload.
> - Explicitly storing `await self.put_kv_data("k", None)` causes `get_kv_data("k", "fallback")` to return `None`, not `"fallback"`.

## Storing Files & Databases (`data/plugin_data/{plugin_name}/`)

### Recommended: `StarTools.get_data_dir()` (`>= v3.5.3`)

`StarTools.get_data_dir()` automatically resolves the caller plugin's name, creates the directory if needed, and returns an absolute `pathlib.Path`:

```python
from astrbot.api.star import Context, Star, StarTools


class MyPlugin(Star):
    def __init__(self, context: Context):
        super().__init__(context)
        self.data_dir = StarTools.get_data_dir()  # Path(".../data/plugin_data/<plugin_name>")
        self.db_path = self.data_dir / "state.db"
```

> [!WARNING]
> **Calling from helper submodules**: When `plugin_name` is omitted, `StarTools.get_data_dir()` inspects the caller's module name against `star_map`, which only contains the main module defining your `Star` subclass (`main.py`). Calling `StarTools.get_data_dir()` with no arguments from a helper module (`db.py`, `utils.py`) or at import time raises `RuntimeError`. Pass `self.data_dir` from `main.py` or pass the plugin name explicitly: `StarTools.get_data_dir("astrbot_plugin_example")`.

### Alternative: `get_astrbot_data_path()` & `get_astrbot_plugin_data_path()`

Both return `str` (not `Path`) and honor `ASTRBOT_ROOT` and desktop data directory rules (never hardcode `"./data"`). Exported from `astrbot.api.util` since `v4.30.0`:

```python
from pathlib import Path

from astrbot.api.util import get_astrbot_data_path, get_astrbot_plugin_data_path

data_root = Path(get_astrbot_data_path())
plugin_data_path = Path(get_astrbot_plugin_data_path()) / "astrbot_plugin_example"
plugin_data_path.mkdir(parents=True, exist_ok=True)
```

> [!NOTE]
> `StarTools.get_data_dir()` preserves the raw casing of `name` in `metadata.yaml`, whereas `self.name` is lowercased. On case-sensitive Linux filesystems, prefer `StarTools.get_data_dir()` consistently (and keep `metadata.yaml` `name` lowercase).
