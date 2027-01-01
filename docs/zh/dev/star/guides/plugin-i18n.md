# 插件国际化

<!--@include: ../../_shared/plugin-i18n.md#reply-->

传入 `event.unified_msg_origin` 指定会话。旧的 `self.context.locale(...)` 已改为下面的异步接口。

```python
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.star import Star


class HelloPlugin(Star):
    @filter.command("greet")
    async def greet(self, event: AstrMessageEvent):
        locale = await self.context.get_locale(event.unified_msg_origin)
        greeting = "Hello!" if locale == "en-US" else "你好！"
        yield event.plain_result(greeting)
```

<!--@include: ../../_shared/plugin-i18n.md#translations-->
