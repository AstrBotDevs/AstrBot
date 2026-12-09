# 插件存储

> **选型速查**：小体量状态（开关、计数器、用户绑定）优先用 `Star` 内置异步 KV 存储（`>= v4.9.2`）；文件、SQLite 数据库或缓存请存放在 `StarTools.get_data_dir()`（`>= v3.5.3`）。**禁止把运行时数据写入插件源码目录**，否则更新或重装插件时会被覆盖。

## 简单 KV 存储（`>= v4.9.2`）

`Star` 基类内置了按插件隔离的异步键值存储，底层持久化在 SQLite JSON 列中，支持 `int`、`float`、`str`、`bool`、`dict`、`list`、`None`。自 `v4.26.2` 起，卸载插件时会自动清理该插件的 KV 数据。

```python
import base64
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.star import Context, Star


class MyPlugin(Star):
    def __init__(self, context: Context):
        super().__init__(context)

    @filter.command("hello")
    async def hello(self, event: AstrMessageEvent):
        """KV 存储示例"""
        await self.put_kv_data("greeted", True)
        greeted = await self.get_kv_data("greeted", False)  # default 为必填参数
        # 二进制数据请先编码为 Base64 字符串再写入
        await self.put_kv_data("blob", base64.b64encode(b"raw").decode("ascii"))
        await self.delete_kv_data("greeted")
        yield event.plain_result(f"greeted={greeted}")
```

> [!WARNING]
> - `get_kv_data(key, default)` 的第二个参数 `default` **没有默认值**，省略（如 `await self.get_kv_data("k")`）会抛出 `TypeError`。
> - 不要直接向 `put_kv_data()` 传入 `bytes`，底层 JSON 序列化会抛出 `TypeError: Object of type bytes is not JSON serializable`；同时 `dict` 的键在重新读取后会全部变为 `str`。
> - 若显式写入 `await self.put_kv_data("k", None)`，后续 `get_kv_data("k", "fallback")` 会返回 `None` 而不是 `"fallback"`。

## 存储文件与数据库（`data/plugin_data/{plugin_name}/`）

### 推荐方式：`StarTools.get_data_dir()`（`>= v3.5.3`）

`StarTools.get_data_dir()` 会自动识别调用方插件名并确保目录已创建，返回 `pathlib.Path` 绝对路径：

```python
from astrbot.api.star import Context, Star, StarTools


class MyPlugin(Star):
    def __init__(self, context: Context):
        super().__init__(context)
        self.data_dir = StarTools.get_data_dir()  # Path(".../data/plugin_data/<plugin_name>")
        self.db_path = self.data_dir / "state.db"
```

> [!WARNING]
> **子模块调用注意点**：省略参数调用 `StarTools.get_data_dir()` 时，框架仅根据调用帧模块名在 `star_map` 中反查插件（只包含定义 `Star` 子类的 `main.py`）。如果在辅助子模块（如 `db.py`、`utils.py`）或模块导入阶段直接无参调用，会抛出 `RuntimeError`。请从 `main.py` 传入 `self.data_dir`，或显式传入插件名 `StarTools.get_data_dir("astrbot_plugin_example")`。

### 备选方式：`get_astrbot_data_path()` 与 `get_astrbot_plugin_data_path()`

两者均返回 `str`（不是 `Path`），并遵循 `ASTRBOT_ROOT` 环境变量与桌面端目录规则（切勿在代码中硬编码 `"./data"`）。`astrbot.api.util` 导出自 `v4.30.0`：

```python
from pathlib import Path

from astrbot.api.util import get_astrbot_data_path, get_astrbot_plugin_data_path

data_root = Path(get_astrbot_data_path())
plugin_data_path = Path(get_astrbot_plugin_data_path()) / "astrbot_plugin_example"
plugin_data_path.mkdir(parents=True, exist_ok=True)
```

> [!NOTE]
> `StarTools.get_data_dir()` 使用 `metadata.yaml` 中原始 `name` 的大小写，而 `self.name` 会自动转为小写。在区分大小写的 Linux 文件系统上，建议统一使用 `StarTools.get_data_dir()`（并保持 `metadata.yaml` 中 `name` 全小写），避免目录不一致。
