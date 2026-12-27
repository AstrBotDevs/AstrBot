# 平台和插件信息

SDK 插件在 Runner 中执行。它能读取事件携带的平台信息，通过已授权的服务访问 Host。平台客户端和其他插件的 Python 实例留在 Core 进程内。

## 识别消息来源

用以下代码替换[最小实例](./simple.md)的 `main.py`。发送 `/platform` 会得到当前平台的适配器类型。若要区分同一适配器下的不同实例，请读取 `event.platform.id`。

```python
from astrbot_plugin import MessageEvent, Star, on


class Main(Star):
    @on.command("platform")
    async def platform(self, event: MessageEvent) -> str:
        return event.platform.type
```

[发送消息](./send-message.md)时用 `event.umo` 指定会话。需要操作特定平台的原生客户端时，请先检查 SDK 是否提供对应服务。依赖 `event.bot` 的插件可继续使用 [In-Process 接口](../../star/guides/other.md)。

## 查询已安装插件

向 `metadata.yaml` 添加以下权限，再把 `main.py` 换成下面的示例。

```yaml
capabilities:
  required:
    - id: plugin.inspect
```

```python
from astrbot_plugin import Star, on


class Main(Star):
    @on.command("plugin_count")
    async def count_plugins(self) -> str:
        plugins = await self.context.plugins.list()
        return str(sum(plugin.activated for plugin in plugins))
```

发送 `/plugin_count` 会得到已启用的插件数量。查询单个插件时，用 `await self.context.plugins.get("author/name")`，找不到时返回 `None`。要调用其他插件的功能，请看[插件间服务调用](./plugin-services.md)。
