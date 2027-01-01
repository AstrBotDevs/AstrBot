# Interactive message component

<!--@include: ../../../_shared/plugin-views/chat-message.md#card-->

Replace `main.py` with the following code. This command and the plugin's view action handler need no additional permissions.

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

Use `@on.ui_action` for view actions and `@on.button_action` for ordinary buttons. Omit the ID in `@on.ui_action()` to handle all view actions for this plugin.

::: details Create a card from a tool

To let a model open the same card, request `llm.tool.register` as shown in the [tool guide](../ai/tools.md), import `ToolCallContext` from `astrbot_plugin.tools` at the top of the file and add the following method to `HelloPlugin`.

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

Read the actor, session and platform from `MessageEvent`.

<!--@include: ../../../_shared/plugin-views/chat-message.md#history-->
