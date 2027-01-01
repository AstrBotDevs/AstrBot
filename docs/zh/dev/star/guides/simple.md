# 最小实例

<!--@include: ../../_shared/simple.md#intro-->

```python
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.star import Star


class HelloPlugin(Star):
    @filter.command("hello")
    async def hello(self, event: AstrMessageEvent, name: str = ""):
        """Greet the supplied name or the sender."""
        yield event.plain_result(f"Hello, {name or event.get_sender_name()}!")
```

在 WebUI 的**插件**页重载插件。

<!--@include: ../../_shared/simple.md#verify-->

1. **加载**　AstrBot 在 `main.py` 中加载继承 `Star` 的 `HelloPlugin`。如果需要自定义 `__init__`，请接收 `context: Context` 并调用 `super().__init__(context)`。
2. **匹配**　`@filter.command("hello")` 注册指令名。处理方法前两个参数是 `self` 和 `event`，之后的 `name` 接收用户输入的参数。省略时使用默认值。方法的文档字符串会作为指令说明。
3. **回复**　`event` 是 `AstrMessageEvent` 对象，可以通过 `event.message_str` 读取文本、`event.message_obj` 读取消息对象。用 `yield` 将结果交给 AstrBot [发送消息](./send-message.md)。

## 调用服务 {#services}

`Star` 提供 `self.context` 和 `self.logger`。后续示例中的 `ctx` 表示 `self.context`，可以通过它[调用模型](./ai/models.md)和[访问插件服务](./plugin-services.md)。示例中省略了类定义的处理方法都应放在插件类内。

可以用 `self.logger.info("Handling /hello")` 记录运行信息。如果插件持有连接或后台任务，请在类内定义异步方法 `async def terminate(self)`，在插件停用或卸载时释放资源。
