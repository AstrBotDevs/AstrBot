# Platform and plugin information

In-Process plugins can access Core objects. Platform-specific interfaces may change. Prefer the [message APIs](./send-message.md) for portable replies.

<!--@include: ../../_shared/other.md#source-->

```python
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.star import Star


class HelloPlugin(Star):
    @filter.command("platform")
    async def platform(self, event: AstrMessageEvent):
        yield event.plain_result(event.get_platform_name())
```

`event.get_platform_id()` identifies the platform instance. Use `event.unified_msg_origin`, which includes this ID, for [proactive messages](./send-message.md#proactive).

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

`self.context.get_all_stars()` returns the loaded `StarMetadata` entries. For one plugin, call `self.context.get_registered_star("astrbot_plugin_hello")` with the metadata `name`. It returns `None` if the plugin is absent.

## Get the current AstrBot version {#version}

Use `get_astrbot_version()` for logs, status commands or diagnostics.

```python
from astrbot.api.util import get_astrbot_version

version = get_astrbot_version()  # e.g. "4.30.4"
```

The function returns the AstrBot Core version as a PEP 440 string without a leading `v` prefix; pre-release builds include their usual tag, for example `4.30.0-beta.1`. The WebUI version is not included.

<span id="get-a-platform-instance"></span>

## Get a platform instance {#client}

Look up the current adapter by its instance ID inside a handler. The pre-v4.0 `get_platform()` method is deprecated.

```python
platform = self.context.get_platform_inst(event.get_platform_id())
```

### List all loaded platforms

```python
platforms = self.context.platform_manager.get_insts()
```

### Call the OneBot v11 API

Some adapters expose a native client on `event.bot`. Check the adapter type first. Add this method to your plugin class to look up the nickname of the signed-in OneBot v11 account.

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
