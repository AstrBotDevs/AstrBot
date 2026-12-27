# Workbench page

Open a **Notes** tab in the ChatUI workbench. Users can view a note sent by a plugin or open the same page from the workbench **+** menu to see the current session ID.

## Register both entry points {#launcher}

Add the following fields to the top level of the [minimal example](../simple.md)'s `metadata.yaml`. To allow only message-based access, change `target` to `chat_workbench`.

```yaml
views:
  - name: notes
    target: chat_workbench_with_launcher
    title: Notes
```

## Open a note from a command

In `main.py`, return a named view. The tab uses `title` as its label and `text` as the fallback.

```python
from astrbot_plugin import MessageEvent, Star, on


class Main(Star):
    @on.command("notes")
    async def notes(self, event: MessageEvent):
        return event.view_result(
            name="notes",
            title="Notes",
            data={"content": "Review the draft."},
            text="Notes: Review the draft.",
        )
```

## Detect how the page opened

Create `views/notes/index.html`.

```html
<!doctype html>
<html lang="en">
  <head><meta charset="utf-8"><title>Notes</title></head>
  <body>
    <pre id="content"></pre>
    <script type="module" src="./app.js"></script>
  </body>
</html>
```

Save the following as `views/notes/app.js`. Both entry points use the same `target`. Check `context.view` to see whether a message snapshot is present.

```js
const bridge = window.AstrBotPluginView
const context = await bridge.ready()
const content = document.querySelector("#content")

if (context.view) {
  bridge.view.subscribe(({ data }) => {
    content.textContent = data.content
  })
} else {
  bridge.onContext(({ sessionId }) => {
    content.textContent = sessionId ? "Session: " + sessionId : "No active session"
  })
}
```

Reload the plugin and send `/notes` in ChatUI. The workbench should display `Review the draft.`. Then select **Notes** from the **+** menu to see the current session ID. With no active session, `sessionId` is `null`.

Use [`view.action`](./chat-message.md) for a view created by a message. A view opened from **+** can use [Web APIs](./web-api.md). In response to a user click, it can also call `bridge.chat.fill(text)` to fill the draft or `bridge.chat.send(text)` to send directly. Before serving session data, verify ownership using the signed-in identity. A client-supplied session ID proves no ownership.
