# 平台和插件信息

进程内插件可以访问 Core 进程中的对象。平台原生接口可能随版本变化，通用回复请优先使用[消息 API](./send-message.md)。

<!--@include: ../../_shared/other.md#source-->

```python
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.star import Star


class HelloPlugin(Star):
    @filter.command("platform")
    async def platform(self, event: AstrMessageEvent):
        yield event.plain_result(event.get_platform_name())
```

`event.get_platform_id()` 是平台实例 ID。[主动发送](./send-message.md#proactive)时，使用包含该 ID 的 `event.unified_msg_origin`。

<span id="获取载入的所有插件"></span>

<!--@include: ../../_shared/other.md#plugins-->

```python
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.star import Star


class HelloPlugin(Star):
    @filter.command("plugin_count")
    async def count_plugins(self, event: AstrMessageEvent):
        plugins = self.context.get_all_stars()
        yield event.plain_result(str(sum(plugin.activated for plugin in plugins)))
```

`self.context.get_all_stars()` 返回已加载的 `StarMetadata` 列表。查询单个插件时，用 `self.context.get_registered_star("astrbot_plugin_hello")`，参数是元数据中的 `name`，找不到时返回 `None`。

## 获取当前 AstrBot 版本 {#version}

通过 `get_astrbot_version()` 获取当前运行的 Core 版本，用于日志、状态指令或诊断信息。

```python
from astrbot.api.util import get_astrbot_version

version = get_astrbot_version()  # 例如 "4.30.4"
```

该函数返回 AstrBot Core 的版本字符串，格式为 PEP 440，不带 `v` 前缀；预发布版本会包含对应的标签，例如 `4.30.0-beta.1`。它不包含 WebUI 版本。

<span id="获取消息平台实例"></span>

## 获取消息平台实例 {#client}

在处理器中通过平台实例 ID 获取当前适配器。v4.0 之前的 `get_platform()` 已弃用。

```python
platform = self.context.get_platform_inst(event.get_platform_id())
```

### 获取加载的所有平台

```python
platforms = self.context.platform_manager.get_insts()
```

### 调用 OneBot v11 协议端 API

部分适配器通过 `event.bot` 提供原生客户端。先检查适配器类型。例如，下面的方法放在插件类中，可以查询 OneBot v11 登录账号的昵称。

```python
@filter.command("bot_name")
async def bot_name(self, event: AstrMessageEvent):
    if event.get_platform_name() != "aiocqhttp":
        return
    from astrbot.core.platform.sources.aiocqhttp.aiocqhttp_message_event import (
        AiocqhttpMessageEvent,
    )

    if isinstance(event, AiocqhttpMessageEvent):
        info = await event.bot.call_action("get_login_info")
        yield event.plain_result(info["nickname"])
```
