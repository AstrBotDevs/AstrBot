# Interactive message component

> [!NOTE]
> AstrBot includes a card renderer in ChatUI.

Plugins can create HTML cards from commands, message handlers, UI callbacks, or local LLM tools. Creation is not limited to tool calls. Declare each card in `metadata.yaml`, then yield or return `event.view_result()`.

<script setup>
import ReadingViewDemo from "../../../../../.vitepress/theme/components/ReadingViewDemo.vue"
</script>

<ReadingViewDemo lang="en" />

Download the [reading-list example plugin](/examples/astrbot_plugin_reading_view.zip) and send `/reading` in ChatUI to use the real card, or ask the model to call `open_reading_list`. The smaller counter example below explains registration and callbacks.


Cards run in a restricted iframe and bundle assets with the plugin; user interactions return to Python through `filter.ui_action`. `filter.ui_action` currently handles **view actions only**. Existing buttons continue to use `filter.button_action` and `ButtonInteraction`.
## Register and create the component

Directory layout:

```text
astrbot_plugin_view_demo/
├── metadata.yaml
├── main.py
└── views/
    └── counter/
        ├── index.html
        └── app.js
```

Add to `metadata.yaml`:

```yaml
views:
  - name: counter
    target: chat_message
    title: Counter
    version: 1
    actions: ["view_demo:increment"]
```

`main.py`:

```python
from pydantic import BaseModel, ConfigDict, Field

from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.star import Star


class IncrementInput(BaseModel):
    """Validated counter input."""

    model_config = ConfigDict(extra="forbid", strict=True)
    amount: int = Field(ge=1, le=10)


class ViewDemo(Star):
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

    @filter.ui_action("view_demo:increment")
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

Keep the usual plugin `metadata.yaml`. View `name` is unique within the plugin; the entry must be `views/<name>/index.html`, with relative scripts, styles, and assets inside that directory, and paths or symlinks must not escape the plugin directory.

Providing `name` creates a new card each time, including from a UI callback. Omitting `name` replaces the current interaction's card data and requires a UI event (ordinary events cannot omit `name`). Creation requires nonempty `text` as a fallback for platforms without card support or when loading fails.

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

## Display data and submit an action {#frontend}

Use this `index.html` with an adjacent `app.js`:

```html
<!doctype html>
<html lang="en">
  <head><meta charset="utf-8" /><title>Counter</title></head>
  <body>
    <p id="count"></p>
    <button id="increment" type="button">Add one</button>
    <p id="error" role="alert"></p>
    <script type="module" src="./app.js"></script>
  </body>
</html>
```

```javascript
const bridge = window.AstrBotPluginView;
await bridge.ready();
const view = bridge.view;
const button = document.querySelector("#increment");
const error = document.querySelector("#error");

view.subscribe(({ data }) => {
  document.querySelector("#count").textContent = String(data.count);
});
bridge.onContext(({ locale }) => {
  document.documentElement.lang = locale;
});

button.onclick = async () => {
  button.disabled = true;
  error.textContent = "";
  try {
    await view.action("view_demo:increment", { amount: 1 });
  } catch (failure) {
    error.textContent = failure.message;
  } finally {
    button.disabled = false;
  }
};
```

All targets use the same `/api/plugin/page/bridge-sdk.js`. Await `bridge.ready()` for context. `bridge.view.subscribe()` immediately supplies a snapshot and reports snapshot changes; it returns an unsubscribe function. Use the common `bridge.onContext()` for theme and locale updates. `bridge.view.action()` can only invoke actions declared on the current view, and supplies instance, revision, and request identifiers automatically. Its Promise settles after callback execution and state commit; if the callback triggers a model response, that response continues streaming into the chat stream without waiting for completion. Errors have `code` and `message` fields.

The bridge injects `--astrbot-color-*` CSS tokens and updates `data-theme` automatically. See [Following user-selected colors](./bridge.md#following-user-selected-colors) for the token list. Theme changes do not start generation or change the card revision. 

```css
body { color: var(--astrbot-color-text); background: transparent; }
button { color: var(--astrbot-color-primary); border-color: var(--astrbot-color-border); }
```

Bundled Vue or React applications can also be used. Cards run in a sandbox without access to the parent DOM, dashboard credentials, management APIs, or iframe local storage.

## Interaction contract

`event.get_ui_interaction()` returns a `UIInteraction`, or `None` for ordinary messages and buttons:

| Field | Meaning |
| --- | --- |
| `action_id` | Business action name |
| `interaction_id` | Stable identifier for this submission |
| `data` | Untrusted input to validate in the plugin |
| `source` | Currently `view` |
| `source_message_id` | Source message ID, possibly absent before persistence |
| `view.id`, `view.name` | Instance ID and registered name |
| `view.version` | Data/action contract version |
| `view.revision` | Persisted data revision |
| `view.data` | Backend-loaded snapshot, not supplied by the action request |

Actor and conversation information remains on `AstrMessageEvent`. Treat `view.data` as read-only; yield `event.view_result(data=...)` to replace it. Display data is limited to one MiB and action input to 64 KiB. Both must be JSON-compatible.

Handlers can also yield `event.plain_result(...)` or `event.chain_result(...)`, or explicitly request a model response with `event.request_llm(prompt=...)` (and can also create another card when `name` is provided). A handler chain can update its source card once and request the model once. These results are staged until successful callback completion; already sent messages and external side effects cannot be rolled back. Callbacks have a 120-second execution budget. An ID-less `@filter.ui_action()` receives only the owning plugin's view actions and does not receive other plugins' or button events. Actions are checked against available handlers when the plugin loads.

## Persistence and boundaries

- Main chat, standalone chat, and threads share the card renderer. Reloading restores data without executing the original command, tool, or callback.
- A card instance stays bound to the first message that stores it. Sending it to another conversation uses the text fallback. AstrBot backups include card state and action receipts.
- Increment `version` for incompatible contracts. Older incompatible cards fall back to text; there is no automatic migration. Successful data replacement increments `revision`.
- The backend checks session ownership, source message, plugin availability, session plugin configuration, and declared actions. Plugins must still enforce business permissions.
- Concurrent actions reserve execution for the same instance serially. Stale revisions return `REVISION_CONFLICT`; the SDK synchronizes the latest snapshot before reporting the error. Completed duplicate requests replay their outcome; reusing an ID with different input fails.
- Use `interaction_id` for external business idempotency. An unknown outcome is never automatically executed again. The first version does not recover interrupted callbacks, archive old bundles, push background task updates, or route button events. Model generation uses the existing run lifecycle and is not automatically restarted after process failure.
- Session deletion removes its view records. Removed or edited-away source messages can no longer authorize a card.

The `chat` scope covers `GET /api/v1/chat/views/{view_id}`, `POST .../actions`, and `GET .../actions/{interaction_id}`. Frontend plugins should use the SDK rather than manage authentication themselves.
