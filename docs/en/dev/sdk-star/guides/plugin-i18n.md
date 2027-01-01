# Plugin internationalization

<!--@include: ../../_shared/plugin-i18n.md#reply-->

Pass `event.umo`, an SDK `UMO` object, to select the session. The host grants `session.locale` by default.

```python
from astrbot_plugin import MessageEvent, Star, on


class HelloPlugin(Star):
    @on.command("greet")
    async def greet(self, event: MessageEvent):
        locale = await self.context.get_locale(event.umo)
        greeting = "Hello!" if locale == "en-US" else "你好！"
        return event.plain_result(greeting)
```

<!--@include: ../../_shared/plugin-i18n.md#translations-->
