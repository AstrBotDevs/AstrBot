<!-- #region card -->
Interactive message components embed an HTML view in a ChatUI message. The plugin can update that view in place when a user interacts with it.

<script setup>
import ReadingViewDemo from "../../../../../.vitepress/theme/components/ReadingViewDemo.vue"
</script>

<ReadingViewDemo lang="en" />

Download the [In-Process reading-list example plugin](/examples/astrbot_plugin_reading_view.zip) and send `/reading` in ChatUI to use the real card, or ask the model to call `open_reading_list`. The smaller counter example below explains registration and callbacks.

<span id="declare-an-action"></span>

## Register and create the component

Start with the [minimal example](../simple.md) and add the view files to your plugin directory.

```text
astrbot_plugin_hello/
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
    actions: ["counter:increment"]
```

Use the same action ID in the manifest, Python decorator and frontend. AstrBot checks for the entry file and action handlers at load time.

## Create and update a card
<!-- #endregion card -->

<!-- #region frontend -->
Supply `name` and nonempty fallback `text` to create a new card. Omit `name` in an action handler to replace the entire current snapshot with `data`. The host supplies `view.data`. The client submits only `amount`, which the plugin validates as an integer from 1 to 10.

<span id="submit-the-action"></span>

## Display data and submit an action {#frontend}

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
bridge.onContext(({ locale }) => { document.documentElement.lang = locale })
button.disabled = false
button.onclick = async () => {
  button.disabled = true
  error.textContent = ""
  try {
    await bridge.view.action("counter:increment", { amount: 1 })
  } catch (err) {
    error.textContent = err.message
  } finally {
    button.disabled = false
  }
}
```

Reload the plugin, send `/counter` and click **+1** twice. The card should show `2`. Sending the command again creates a separate card starting at `0`.

All targets use the same [Bridge](./bridge.md). Await `bridge.ready()` for context. `bridge.view.subscribe()` immediately supplies a snapshot and reports snapshot changes; it returns an unsubscribe function. Use the common `bridge.onContext()` for theme and locale updates. `bridge.view.action()` can only invoke actions declared on the current view, and supplies instance, revision, and request identifiers automatically. Its Promise settles after callback execution and state commit; if the callback triggers a model response, that response continues streaming into the chat stream without waiting for completion. Errors include `message` and may include `code`.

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
| `source_message_id` | Source message ID, possibly absent before persistence |
| `view.id`, `view.name` | Instance ID and registered name |
| `view.version` | Data/action contract version |
| `view.revision` | Persisted data revision |
| `view.data` | Backend-loaded snapshot, not supplied by the action request |

Treat `view.data` as a read-only snapshot. Include all fields you want to keep in the replacement. The view state is limited to 1 MiB and action input to 64 KiB. Both must be JSON-compatible.
<!-- #endregion frontend -->

<!-- #region history -->
## Persistence and boundaries

- Main chat, standalone chat, and threads share the card renderer. Reloading restores data without executing the original command, tool, or callback.
- A card instance stays bound to the first message that stores it. Sending it to another conversation uses the text fallback. AstrBot backups include card state and action receipts.
- Increment `version` for incompatible contracts. Older incompatible cards fall back to text; there is no automatic migration. Successful data replacement increments `revision`.
- The backend checks session ownership, source message, plugin availability, session plugin configuration, and declared actions. Plugins must still enforce business permissions.
- Concurrent actions reserve execution for the same instance serially. Stale revisions return `REVISION_CONFLICT`; the bridge synchronizes the latest snapshot before reporting the error. Completed duplicate requests replay their outcome; reusing an ID with different input fails.
- Use `interaction_id` for external business idempotency. An unknown outcome is never automatically executed again. The first version does not recover interrupted callbacks, archive old bundles, push background task updates, or route button events. Model generation uses the existing run lifecycle and is not automatically restarted after process failure.
- Session deletion removes its view records. Removed or edited-away source messages can no longer authorize a card.

The `chat` scope covers `GET /api/v1/chat/views/{view_id}`, `POST .../actions`, and `GET .../actions/{interaction_id}`. Frontend plugins should use the bridge for authentication.
<!-- #endregion history -->
