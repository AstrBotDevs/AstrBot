# Plugin Configuration

<!--@include: ../../_shared/plugin-config.md#intro-->

This example uses a local installation. Reading your own configuration requires no extra permissions. For a remote WebSocket Runner, the host manages configuration. Adding a schema only in the remote directory does not create a form on the host.

<!--@include: ../../_shared/plugin-config.md#schema-->

Replace `main.py` with the code below. The type parameter on `Star` describes the configuration the plugin receives. This example uses string fields and allows `None` if no values arrive.

```python
from astrbot_plugin import MessageEvent, Star, on


class HelloPlugin(Star[dict[str, str] | None]):
    @on.command("greet")
    async def greet(self, event: MessageEvent):
        greeting = (self.config or {}).get("greeting", "Hello!")
        return event.plain_result(greeting)
```

<!--@include: ../../_shared/plugin-config.md#controls-->

<!--@include: ../../_shared/plugin-config.md#update-->

`self.config` and `self.context.config` refer to the same values. Handlers can read the latest value directly. The Runner replaces the configuration before calling `@lifecycle.config_changed`. To refresh cached data, import `lifecycle` from `astrbot_plugin` and add this method to `HelloPlugin`.

```python
@lifecycle.config_changed
async def refresh(
    self, event: lifecycle.ConfigChangedEvent[dict[str, str] | None]
) -> None:
    if event.previous != event.current:
        self.logger.info("Greeting configuration updated")
```

Editing the dictionary in memory does not persist changes on the host. Save configuration in the WebUI and use [plugin storage](./storage.md) to persist runtime state.

See [plugin lifecycle](./hooks.md#lifecycle) for startup and shutdown callbacks.
