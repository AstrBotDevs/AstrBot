# 消息交互组件

<!--@include: ../../../_shared/plugin-views/chat-message.md#card-->

用以下代码替换 `main.py`。命令和本插件的视图操作处理器都无需申请额外权限。

```python
from astrbot_plugin import MessageEvent, Star, on


class HelloPlugin(Star):
    @on.command("counter")
    async def counter(self, event: MessageEvent):
        return event.view_result(
            name="counter", data={"count": 0}, text="Count: 0"
        )

    @on.ui_action("counter:increment")
    async def increment(self, event: MessageEvent):
        action = event.get_ui_interaction()
        if action is None or action.view.name != "counter":
            return
        if not isinstance(action.data, dict) or set(action.data) != {"amount"}:
            return
        amount = action.data["amount"]
        if type(amount) is not int or not 1 <= amount <= 10:
            return
        count = action.view.data.get("count")
        if type(count) is int:
            return event.view_result(data={"count": count + amount})
```

`@on.ui_action` 处理视图操作，普通按钮请用 `@on.button_action`。如果省略操作 ID，`@on.ui_action()` 会接收本插件的所有视图操作。

::: details 从工具创建卡片

要让模型打开同一张卡片，先按[工具指南](../ai/tools.md)申请 `llm.tool.register`，在文件顶部添加 `from astrbot_plugin.tools import ToolCallContext`，再把以下方法加入 `HelloPlugin`。

```python
@on.tool(name="open_counter", description="Open an interactive counter.")
async def open_counter(self, call: ToolCallContext):
    if call.event is None:
        return "Open this tool in a chat session."
    return call.event.view_result(
        name="counter", data={"count": 0}, text="Count: 0"
    )
```

:::

<!--@include: ../../../_shared/plugin-views/chat-message.md#frontend-->

通过 `MessageEvent` 读取操作者、会话和平台。

<!--@include: ../../../_shared/plugin-views/chat-message.md#history-->
