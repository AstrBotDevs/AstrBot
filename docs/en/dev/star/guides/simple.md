# Minimal Example

A minimal AstrBot plugin consists of `metadata.yaml` and `main.py`. Subclassing `Star` inside `main.py` automatically registers the plugin (since `v3.5.20`, the `@register` decorator is deprecated and unnecessary).

## Minimal Runnable `main.py`

```python
from astrbot.api import AstrBotConfig, logger
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.star import Context, Star


class MyPlugin(Star):
    def __init__(self, context: Context, config: AstrBotConfig | None = None):
        super().__init__(context)
        self.config = config

    async def initialize(self) -> None:
        """Called asynchronously when the plugin is activated."""
        self.logger.info("MyPlugin initialized")

    @filter.command("helloworld")
    async def helloworld(self, event: AstrMessageEvent):
        """Say hello to the sender."""
        user_name = event.get_sender_name()
        logger.info("Triggered helloworld command")
        yield event.plain_result(f"Hello, {user_name}!")

    async def terminate(self) -> None:
        """Called asynchronously when the plugin is disabled, reloaded, or unloaded."""
        self.logger.info("MyPlugin terminated")
```

## Core Concepts & Lifecycle

| Concept | Role |
| --- | --- |
| `Star` | Base class for all plugins; provides `self.context`, `self.logger`, `self.name`, KV storage, and image rendering helpers |
| `Context` | Gateway to AstrBot Core APIs (LLM, Agent, conversations, config, platform adapters, Web APIs) |
| `AstrMessageEvent` | Incoming message/interaction event with sender/group metadata, reply helpers, and propagation controls (`event.message_obj` holds the raw `AstrBotMessage`) |
| `initialize()` / `terminate()` | Async lifecycle hooks. Create background tasks with `asyncio.create_task()` in `initialize()` and cancel them in `terminate()` (avoid deprecated `context.register_task()` / `__del__()`) |
| `self.logger` / `astrbot.api.logger` | Per-plugin routed logger (`>= v4.26.8`) that supports independent log levels in the WebUI |

> [!TIP]
> - All handlers must be methods on the `Star` subclass. Message handlers take `(self, event: AstrMessageEvent)` as their first two arguments.
> - The plugin entry file must be named `main.py`. Larger logic can live in helper modules imported by `main.py`.
> - When `_conf_schema.json` exists in the plugin directory, AstrBot passes `AstrBotConfig` as the second argument to `__init__(self, context, config)`.

> [!WARNING]
> **Two Important Lifecycle Caveats**:
> 1. **Define `terminate()` directly on your concrete `Star` subclass**: AstrBot looks up `terminate` in `star_cls_type.__dict__` (not via inheritance/MRO), so an inherited `terminate()` on a custom base class or mixin is silently skipped. Also never define both `__del__()` and `terminate()`—`__del__` takes precedence and skips `terminate()`.
> 2. **Cold-boot vs hot-reload startup order**: During cold boot, `Star.__init__()` and `Star.initialize()` run **before** providers and platform adapters initialize (`context.get_all_providers()` and `context.platform_manager.get_insts()` are empty). Conversely, `@filter.on_astrbot_loaded()` runs after cold boot finishes but **never fires on hot-reload**. Make startup logic that needs providers/platforms idempotent across both paths, or resolve them lazily inside handlers:
>
> ```python
> class MyPlugin(Star):
>     async def initialize(self) -> None:
>         if self.context.platform_manager.get_insts():
>             await self._setup_after_boot()  # hot-reload path
>
>     @filter.on_astrbot_loaded()
>     async def on_boot(self) -> None:
>         await self._setup_after_boot()  # cold-boot path (keep idempotent)
> ```

## Next Steps

- Commands, filters, and lifecycle hooks: [Listen to Message Events](./listen-message-event.md)
- Rich media, proactive messages, and buttons: [Send Messages](./send-message.md)
- WebUI configuration forms: [Plugin Configuration](./plugin-config.md)
- Full public API signatures and introduced versions: [Plugin API & Version Reference](./api-reference.md)
