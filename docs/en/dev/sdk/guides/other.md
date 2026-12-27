# Platform and plugin information

SDK plugins run in a Runner. They can read platform information from events and use authorized Host services. Platform clients and other plugins' Python instances stay in the Core process.

## Identify the message source

Replace `main.py` in the [minimal example](./simple.md) with the following code. Send `/platform` to see the adapter type. Use `event.platform.id` to distinguish instances of the same adapter.

```python
from astrbot_plugin import MessageEvent, Star, on


class Main(Star):
    @on.command("platform")
    async def platform(self, event: MessageEvent) -> str:
        return event.platform.type
```

Use `event.umo` to target the session when [sending messages](./send-message.md). If you need a platform-specific operation, check whether the SDK exposes it as a service. Plugins that depend on `event.bot` can continue using the [In-Process API](../../star/guides/other.md).

## Inspect installed plugins

Add this permission to `metadata.yaml`, then replace `main.py` with the example below.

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

Send `/plugin_count` to count enabled plugins. To inspect one plugin, call `await self.context.plugins.get("author/name")`. It returns `None` if no matching plugin exists. To use functionality from another plugin, see [Inter-plugin service calls](./plugin-services.md).
