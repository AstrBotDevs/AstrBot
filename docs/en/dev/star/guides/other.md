# Platform and plugin information

In-Process plugins can access objects in the Core process. These platform-specific interfaces may change. Prefer the [message APIs](./send-message.md) for portable replies.

## Identify the message source

In a handler, use `event.get_platform_id()` to identify the configured platform instance. The following method belongs inside the plugin class in the [minimal example](./simple.md).

```python
@filter.command("platform")
async def platform(self, event: AstrMessageEvent):
    yield event.plain_result(event.get_platform_id())
```

Some adapters expose a client on `event.bot`. Check the platform type before accessing any adapter-specific methods. Other adapters may implement different operations.

## Inspect installed plugins

Use `self.context.get_all_stars()` to read plugin metadata. If you need to call another plugin, use [inter-plugin services](./plugin-services.md).

```python
@filter.command("plugin_count")
async def count_plugins(self, event: AstrMessageEvent):
    plugins = self.context.get_all_stars()
    yield event.plain_result(str(len(plugins)))
```
