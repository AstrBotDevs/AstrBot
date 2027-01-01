# 平台和插件信息

SDK 插件在 Runner 中执行。它能读取事件携带的平台信息，通过已授权的服务访问 Host。平台客户端和其他插件的 Python 实例留在 Core 进程内。

<!--@include: ../../_shared/other.md#source-->

```python
from astrbot_plugin import MessageEvent, Star, on


class HelloPlugin(Star):
    @on.command("platform")
    async def platform(self, event: MessageEvent) -> str:
        return event.platform.type
```

`event.platform.id` 是平台实例 ID。[主动发送](./send-message.md#proactive)时，使用包含该 ID 的 `event.umo`。

<!--@include: ../../_shared/other.md#plugins-->

先在 [`metadata.yaml`](./plugin-metadata.md#capabilities) 中申请 `plugin.inspect`。

```yaml
capabilities:
  required:
    - id: plugin.inspect
```

```python
from astrbot_plugin import Star, on


class HelloPlugin(Star):
    @on.command("plugin_count")
    async def count_plugins(self) -> str:
        plugins = await self.context.plugins.list()
        return str(sum(plugin.activated for plugin in plugins))
```

查询单个插件时，用 `await self.context.plugins.get("author/name")`。找不到时返回 `None`。

## 获取当前 AstrBot 版本 {#version}

`self.context.astrbot_version` 是 Runner 与 Core 握手时收到的 Core 版本。独立加载插件时可能为 `None`。

## 获取消息平台实例 {#client}

SDK 不提供平台原生客户端和 `event.bot`。如果你需要对不同平台采取不同的回复方式，可以先判断 `event.platform.type`，再通过 [`event.chain_result()`](./send-message.md#media) 组合该平台支持的消息段。
