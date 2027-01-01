# Interactive message component

<!--@include: ../../../_shared/plugin-views/chat-message.md#card-->

Replace `main.py` with the following code. Use `@filter.ui_action` for view actions and `@filter.button_action` for ordinary buttons.

```python
from pydantic import BaseModel, ConfigDict, Field

from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.star import Star


class IncrementInput(BaseModel):
    """Validated counter input."""

    model_config = ConfigDict(extra="forbid", strict=True)
    amount: int = Field(ge=1, le=10)


class HelloPlugin(Star):
    """Create a card directly from a command."""

    @filter.command("counter")
    async def counter(self, event: AstrMessageEvent):
        """Create a counter.

        Args:
            event: Incoming command.

        Yields:
            A new card.
        """
        yield event.view_result(
            name="counter", data={"count": 0}, text="Counter created at zero.",
        )

    @filter.ui_action("counter:increment")
    async def increment(self, event: AstrMessageEvent):
        """Update the card without invoking the model.

        Args:
            event: Authenticated UI event.

        Yields:
            The replacement card data.
        """
        interaction = event.get_ui_interaction()
        if interaction is None:
            return
        payload = IncrementInput.model_validate(interaction.data)
        yield event.view_result(
            data={"count": interaction.view.data["count"] + payload.amount},
        )
```

::: details Create a card from a local tool and integrate an adapter

A local tool can directly `return event.view_result(...)` without wrapping it in `ToolResult` or `View`:

```python
@filter.llm_tool(name="open_counter")
async def open_counter(self, event: AstrMessageEvent):
    """Open an interactive counter.

    Returns:
        A new card and a text result for the model.
    """
    return event.view_result(
        name="counter", data={"count": 0}, text="Counter created.",
    )
```

The tool's `text` enters the model context while `data` does not by default. Creating a card from an ordinary event does not invoke the model by itself. Import `ViewSpec` and `ViewResult` from `astrbot.api.interactive_ui` when you need the Python types.

AstrBot sends new cards as `InteractiveView` components. Adapters translate authenticated user actions into `UIInteraction` components. Both types are available from `astrbot.api.message_components`. Custom adapters can enable `support_ui_interaction` in their registration and event metadata after implementing card rendering and action handling for their platform. Platforms without this capability use the text fallback.

To handle a click, look up the card by ID, verify its adapter instance, session, user, and allowed action, then reserve the action in the shared store. Use the saved snapshot for `UIInteraction.view` and set the event's `ui_plugin_module` to the card's owning plugin module before dispatch.

:::

<!--@include: ../../../_shared/plugin-views/chat-message.md#frontend-->

Read the actor, session and platform from `AstrMessageEvent`. The interaction’s `source` is `view`.

Handlers can also yield `event.plain_result(...)` or `event.chain_result(...)`, or explicitly request a model response with `event.request_llm(prompt=...)` (and can also create another card when `name` is provided). A handler chain can update its source card once and request the model once. These results are staged until successful callback completion; already sent messages and external side effects cannot be rolled back. Callbacks have a 120-second execution budget. An ID-less `@filter.ui_action()` receives only the owning plugin's view actions and does not receive other plugins' or button events. Actions are checked against available handlers when the plugin loads.

<!--@include: ../../../_shared/plugin-views/chat-message.md#history-->
