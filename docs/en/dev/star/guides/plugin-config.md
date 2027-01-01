# Plugin Configuration

<!--@include: ../../_shared/plugin-config.md#intro-->

<!--@include: ../../_shared/plugin-config.md#schema-->

Receive and read the configuration in `main.py`:

```python
from astrbot.api import AstrBotConfig
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.star import Context, Star


class HelloPlugin(Star):
    def __init__(self, context: Context, config: AstrBotConfig):
        super().__init__(context)
        self.config = config

    @filter.command("greet")
    async def greet(self, event: AstrMessageEvent):
        yield event.plain_result(self.config["greeting"])
```

<!--@include: ../../_shared/plugin-config.md#controls-->

<!--@include: ../../_shared/plugin-config.md#update-->

Read and modify `AstrBotConfig` like a dictionary. To persist changes from your plugin, call `save_config()`:

```python
self.config["greeting"] = "Welcome back!"
self.config.save_config()
```
