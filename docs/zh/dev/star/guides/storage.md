# 插件存储

## 简单 KV 存储

进程内插件和 SDK 插件都通过 `self.context.storage` 持久化键值对。Core 按插件 ID 隔离数据，同一插件的所有会话共享这份数据。切换运行方式时，只要插件 ID 不变，就能继续读写原来的数据。

SDK 通过默认授予的 `storage.kv` 权限调用 Core。要按会话保存状态，可以把 SDK 的 `event.umo` 或下面进程内示例中的 `event.unified_msg_origin` 放进键名。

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
        yield event.plain_result("欢迎回来！" if greeted else "你好！")
```

| 方法 | 行为 |
| --- | --- |
| `await storage.get(key, default=None)` | 读取值。只有键不存在时才返回 `default`。 |
| `await storage.set(key, value)` | 用字符串作为键，写入或覆盖一个 JSON 值。 |
| `await storage.delete(key)` | 删除指定的键值对。 |
| `await storage.has(key)` | 判断键是否存在。已存入 `None` 的键仍返回 `True`。 |
| `await storage.clear()` | 清空当前插件的全部 KV 数据，涵盖所有会话。 |
| `await storage.keys()` | 返回按键名升序排列的字符串列表。 |
| `async for key, value in storage.iter_items()` | 按键名升序遍历键值对，按需读取下一页。 |
| `await storage.count()` | 返回键值对总数。 |

SDK 每页发起一次 RPC，提前退出循环就不会请求下一页。需要完整列表时，可将 `await storage.items()` 改为 `[item async for item in storage.iter_items()]`。

多个进程内插件共享 `Context`。请在插件作用域内获取 `self.context.storage`，例如在 `initialize()` 或消息处理器中。需要在其他回调中访问时，可以在 `initialize()` 中保存 `self.storage = self.context.storage`，回调中直接使用这个已绑定到当前插件的对象。

从 AstrBot v4.9.2 开始提供的 `self.get_kv_data(key, default)`、`self.put_kv_data(key, value)` 和 `self.delete_kv_data(key)` 与 `self.context.storage` 共用同一份数据，无需迁移。

## 存储大文件规范

SDK 插件使用 `self.context.data_dir` 存储文件。`storage.clear()` 不会删除其中的文件。

进程内插件请将大文件存储于 `data/plugin_data/{plugin_name}/` 目录下。

你可以通过以下代码获取插件数据目录：

```py
from pathlib import Path
# AstrBot v4.30.0 之前的导入方式：
# from astrbot.core.utils.astrbot_path import get_astrbot_data_path
from astrbot.api.util import get_astrbot_data_path

plugin_data_path = (
    Path(get_astrbot_data_path()) / "plugin_data" / self.name
)  # self.name 为插件名称，在 v4.9.2 及以上版本可用，低于此版本请自行指定插件名称
```
