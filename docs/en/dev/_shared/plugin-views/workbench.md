<!-- #region notes -->
A workbench page can open from a message or from the **+** menu. A message provides view data, while a page opened from the menu can call the plugin Web API.

<span id="register-a-resident-page"></span>

## Register both entry points {#launcher}

Add the following fields to the top level of the [minimal example](../simple.md)'s `metadata.yaml`. To allow only message-based access, change `target` to `chat_workbench`.

```yaml
views:
  - name: notes
    target: chat_workbench_with_launcher
    title: Notes
```

<span id="open-from-a-message-or-tool"></span>

## Open a note from a command

In `main.py`, return a named view. The tab uses `title` as its label and `text` as the fallback.
<!-- #endregion notes -->

<!-- #region preview -->
Register a `preview` view and return `event.view_result()` from a tool. Set the tab label with `title`; the message retains a reopening entry. Hosts without a workbench, such as thread panels, render the view inside the message.

Run this example separately. Replace the `views` declaration in `metadata.yaml` with this one.

```yaml
views:
  - name: preview
    target: chat_workbench
    title: Preview
```

`main.py`:
<!-- #endregion preview -->

<!-- #region preview-ui -->
Display the returned data in `views/preview/index.html` and an adjacent `app.js`:

```html
<!doctype html>
<html>
  <head><meta charset="utf-8" /><title>Notes</title></head>
  <body>
    <pre id="content"></pre>
    <script type="module" src="./app.js"></script>
  </body>
</html>
```

```javascript
const bridge = window.AstrBotPluginView;
await bridge.ready();
bridge.view.subscribe(({ data }) => {
  document.getElementById("content").textContent = data.content;
});
```

After the tool runs, the workbench displays a **Notes** tab with the returned text. For callbacks, declare `actions` and use `bridge.view.action()` as shown in [Interactive message component](./chat-message.md).
<!-- #endregion preview-ui -->

<!-- #region frontend -->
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

The message keeps a link to reopen the view. Thread panels without a workbench show it inline. To handle actions, declare `actions` and call `bridge.view.action()` as in [Interactive message component](./chat-message.md). Opening a view from **+** creates at most one tab per session.

- Views opened by messages or tools receive a snapshot in `context.view`. Read-only previews need only `bridge.view.subscribe()`.
- Views opened from **+** receive the current `sessionId` and can use plugin Web APIs, file transfers and SSE.

If your backend provides a `usage` endpoint, listen for session changes in a view opened from **+**.

```javascript
const bridge = window.AstrBotPluginView;
await bridge.ready();
bridge.onContext(({ sessionId }) => {
  // Fetch session-specific aggregates from your authenticated plugin API.
  if (sessionId) bridge.apiGet("usage", { session_id: sessionId });
});
```

The plugin backend must validate session ownership against `request.username`; a client-supplied session ID is not authorization. Guard asynchronous requests against stale responses after a session switch. All targets share theme CSS tokens and `onContext()`.

## Fill or send a chat message from a resident view

These methods are available only to resident `chat_workbench_with_launcher` views without `context.view`. Bind them to user actions:

```javascript
await bridge.chat.fill("Please revise this passage.");
await bridge.chat.send("Please summarize my selection.");
```

`fill` appends text to the current draft and focuses the composer. `send` sends directly to the current session while preserving the existing draft and staged attachments. Sending is rejected if there is no session, the session changed, or generation is already running. The promise settles when the send request is accepted, rather than after the bot finishes replying.

For agent-assisted document editing, record the user's selection and revision in the plugin backend. Let the tool accept a selection ID and replacement text, and enforce the edit range in code. After saving, use plugin SSE to notify the resident view to reload the document while protecting unsaved local edits.

## Local preference storage

Tab lists, active tabs, and open/hidden state are stored in the browser per user and session. Switching sessions restores the corresponding workbench; reloading does not reopen closed tabs. Persist plugin business data in the plugin backend.

See the [shared Bridge API](./bridge.md) for themes, file transfers, and SSE, and [backend Web APIs](./web-api.md) for authentication and data access.

## Example in use

![Resident context-usage workbench with token estimates by source (Chinese UI)](/images/plugin-views/context-workbench.jpg)

Download the [In-Process context-usage example plugin](/examples/astrbot_plugin_context_workbench.zip). Open a ChatUI session, click the workbench **+**, and select **上下文用量 (Context usage)** from **New workbench**. No tool call is needed. The page receives the current `sessionId` through the bridge context and shows token estimates for system instructions, tool definitions, conversation, and tool results.

Send a message, then click **Refresh** to see the latest request breakdown. Sources not yet observed appear as unknown. Counts are estimates, not the model's billed token usage. See [Add a resident entry](#launcher) for registration.
<!-- #endregion frontend -->
