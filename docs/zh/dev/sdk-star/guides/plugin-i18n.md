# 插件国际化

<!--@include: ../../_shared/plugin-i18n.md#reply-->

传入 `event.umo`（SDK 的 `UMO` 对象）指定会话。`session.locale` 默认授予，无需额外声明。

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
