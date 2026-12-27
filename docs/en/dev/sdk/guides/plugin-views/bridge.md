# Shared Bridge API

WebUI injects `window.AstrBotPluginView` into the view iframe. This JavaScript object communicates with the host. The plugin's Python package `astrbot_plugin` runs in the Runner.

## Capabilities {#capabilities}

| Operation | Standalone page | Message card or workbench opened from a message | Workbench opened from **+** |
| --- | --- | --- | --- |
| `ready`, `onContext`, `t`, theme colors | ✓ | ✓ | ✓ |
| `view.subscribe`, `view.action` | — | ✓ | — |
| `apiGet`, `apiPost`, file transfers, SSE | ✓ | — | ✓ |
| `chat.fill`, `chat.send` | — | — | ✓ |

If you receive `UNSUPPORTED_CAPABILITY`, inspect `context.target` and `context.view`. Instances with a snapshot use [view actions](./chat-message.md). Standalone pages and resident workbench pages without a snapshot can call [plugin Web APIs](./web-api.md).

## Initialization and language changes {#bridge-api}

Load the script in `index.html` with `<script type="module" src="./app.js"></script>`. In `app.js`, wait for `ready()` before subscribing to context updates.

```js
const bridge = window.AstrBotPluginView
await bridge.ready()

const unsubscribe = bridge.onContext(({ pageTitle }) => {
  document.title = bridge.t("views.status.title", pageTitle)
})
```

`onContext` calls the handler immediately with the current context, then again on each change. In a single-page app, call the returned `unsubscribe()` when the component unmounts. `bridge.getLocale()` reads the WebUI language. Store view labels in the [plugin translation files](../plugin-i18n.md).

## Theme and assets {#light-dark-theme}

The host sets `data-theme` and CSS variables on the root element. Use these variables to follow light and dark modes and custom colors.

```css
body {
  color: var(--astrbot-color-text);
  background: var(--astrbot-color-background);
}
button {
  color: var(--astrbot-color-on-primary);
  background: var(--astrbot-color-primary);
}
```

Use relative URLs for scripts, images and styles inside the view directory. Avoid hardcoding asset tokens, reading the parent DOM or constructing requests with dashboard credentials.

## TypeScript declarations {#typescript}

Add [astrbot-plugin-view.d.ts](/types/astrbot-plugin-view.d.ts) to a source directory included by your TypeScript project for method and context types. No additional JavaScript package is required.

::: details View interface signatures

<<< ../../../../../public/types/astrbot-plugin-view.d.ts#bridge{ts}

:::
