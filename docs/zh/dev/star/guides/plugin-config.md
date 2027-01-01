# 插件配置

<!--@include: ../../_shared/plugin-config.md#intro-->

<!--@include: ../../_shared/plugin-config.md#schema-->

在 `main.py` 中接收并读取配置：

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

`AstrBotConfig` 可像字典一样读取和修改。需要从插件中保存修改时，调用 `save_config()`：

```python
self.config["greeting"] = "欢迎回来！"
self.config.save_config()
```
