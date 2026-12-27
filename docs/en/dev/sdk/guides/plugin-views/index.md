# Plugin views

First decide where users will open your HTML interface. The entry point determines how the view communicates with Python.

| User action | `views[].target` | Interaction |
| --- | --- | --- |
| Open a [standalone page](/en/dev/sdk/guides/plugin-views/plugin-page.md) in WebUI | `plugin_page` | [Web API](/en/dev/sdk/guides/plugin-views/web-api.md) |
| Use an [interactive component](/en/dev/sdk/guides/plugin-views/chat-message.md) inside a ChatUI message | `chat_message` | `@on.ui_action` |
| Open a [workbench page](/en/dev/sdk/guides/plugin-views/workbench.md) from a message | `chat_workbench` | `@on.ui_action` |
| Open [the same page](/en/dev/sdk/guides/plugin-views/workbench.md#launcher) from the workbench **+** menu or a message | `chat_workbench_with_launcher` | Web API from **+**, view actions from a message |

## Add a view

Start with the [minimal example](/en/dev/sdk/guides/simple.md). Declare `views` at the top level of `metadata.yaml`. Each view loads from `views/<name>/index.html`. Pick a name unique within the plugin using ASCII letters, digits, underscores and hyphens. Reload the plugin after adding, removing or renaming views.

Follow the [standalone page](/en/dev/sdk/guides/plugin-views/plugin-page.md) guide to send a request to your backend, or build a [counter](/en/dev/sdk/guides/plugin-views/chat-message.md) to let users click a button inside a message. Both use the [shared Bridge API](/en/dev/sdk/guides/plugin-views/bridge.md) injected by the host. Opening the HTML file directly in a browser cannot exercise those APIs.

If users only need to change a few options, consider [plugin configuration](/en/dev/sdk/guides/plugin-config.md).
