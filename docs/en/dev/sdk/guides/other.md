# Platform and plugin information

SDK plugins run in a Runner. They can read platform information from events and use authorized Host services. Platform clients and other plugins' Python instances stay in the Core process.

<!--@include: ../../_shared/other.md#source-->

```python
from astrbot_plugin import MessageEvent, Star, on


class HelloPlugin(Star):
    @on.command("platform")
    async def platform(self, event: MessageEvent) -> str:
        return event.platform.type
```

`event.platform.id` identifies the platform instance. Use `event.umo`, which includes this ID, for [proactive messages](./send-message.md#proactive).

<!--@include: ../../_shared/other.md#plugins-->

First request `plugin.inspect` in [`metadata.yaml`](./plugin-metadata.md#capabilities).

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

For a single plugin use `await self.context.plugins.get("author/name")`. It returns `None` if no matching plugin exists.

## Get the current AstrBot version {#version}

`self.context.astrbot_version` is the Core version sent during the Runner handshake. It may be `None` when the plugin loads in isolation.

## Get a platform instance {#client}

The SDK does not expose native platform clients or `event.bot`. To tailor a reply to an adapter, read `event.platform.type` and use [`event.chain_result()`](./send-message.md#media) to combine supported segments.
