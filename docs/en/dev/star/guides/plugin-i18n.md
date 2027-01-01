# Plugin internationalization

<!--@include: ../../_shared/plugin-i18n.md#reply-->

Pass `event.unified_msg_origin` to select the session. The async method below replaces `self.context.locale(...)`.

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
