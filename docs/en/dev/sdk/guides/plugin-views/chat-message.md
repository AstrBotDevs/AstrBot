# Interactive message component

Send `/counter` in ChatUI to create a card. Each click on **+1** reads the stored count and updates the same card.

## Declare an action

Keep the `main:Main` entry point from the [minimal example](../simple.md). Add these fields to `metadata.yaml`. Use the same action ID in the manifest, the Python decorator and the frontend. The host checks for the view entry file and handlers for declared actions when loading the plugin.

```yaml
views:
  - name: counter
    target: chat_message
    actions:
      - "counter:increment"
```

## Create and update a card

Replace `main.py` with the following code. This command and the plugin's view action handler need no additional permissions.

```python
from astrbot_plugin import MessageEvent, Star, on


class Main(Star):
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
        count = action.view.data.get("count")
        if type(count) is int:
            return event.view_result(data={"count": count + 1})
```

- To create a card, supply `name` and nonempty `text`. Platforms without interactive components display the fallback text.
- To update a card from an action handler, pass only `data` and omit `name`. This replaces the entire snapshot, so include every field you want to keep. The encoded JSON object can be at most 1 MiB.
- `action.view.data` is the snapshot stored by the host. `action.data` comes from the client. Check the input and the user's permissions before acting on it. The example always adds one, so the client supplies neither the count nor the increment.

## Submit the action

Create `views/counter/index.html`.

```html
<!doctype html>
<html lang="en">
  <head><meta charset="utf-8"><title>Counter</title></head>
  <body>
    <output id="count"></output>
    <button id="increment" disabled>+1</button>
    <p id="error" role="alert"></p>
    <script type="module" src="./app.js"></script>
  </body>
</html>
```

Save this code as `views/counter/app.js`. The subscription receives the current snapshot immediately and renders each subsequent update.

```js
const bridge = window.AstrBotPluginView
const button = document.querySelector("#increment")
const error = document.querySelector("#error")

await bridge.ready()
bridge.view.subscribe(({ data }) => {
  document.querySelector("#count").textContent = String(data.count)
})
button.disabled = false
button.onclick = async () => {
  button.disabled = true
  error.textContent = ""
  try {
    await bridge.view.action("counter:increment")
  } catch (err) {
    error.textContent = err.message
  } finally {
    button.disabled = false
  }
}
```

Reload the plugin, send `/counter` and click **+1** twice. The card should show `2`. Sending the command again creates a separate card starting at `0`.

For actions that create orders or other external records, use `action.interaction_id` as an idempotency key. Each new click has a new ID.
