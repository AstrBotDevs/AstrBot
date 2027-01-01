<!-- #region page -->
Standalone plugin pages open from the WebUI sidebar. They can call the plugin Web API or display static content.

## Create the view files {#directory-layout}

Place the page assets under `views/status/`. Use only ASCII letters, digits, underscores, and hyphens in view names. When the plugin loads, AstrBot scans for `views/<view_name>/index.html` and registers entries absent from `metadata.yaml` as standalone pages. Reload the plugin after adding, removing, or renaming a page.

Start with the [minimal example](../simple.md) and add `views/status/` to the plugin directory.

```text
astrbot_plugin_hello/
├─ metadata.yaml
├─ main.py
└─ views/
   └─ status/
      ├─ index.html
      └─ app.js
```

Use simple directory names for `view_name`, such as `settings` or `status`. Do not use an empty name, `.`, `..`, a name starting with `.`, or a name containing `/` or `\`.

Users open views from the plugin detail page in the WebUI.

The default target for metadata declarations is `plugin_page`; this target does not use `event.view_result()` or declare `actions`.

<span id="declare-the-page-and-permission"></span>

## Register the page and endpoint {#register-the-page}

Add a `views` entry to the top level of [`metadata.yaml`](../plugin-metadata.md#views).

```yaml
views:
  - name: status
    target: plugin_page
    title: Status
```

`name` matches the directory under `views/`. The WebUI sidebar uses the [translated view title](./bridge.md#view-metadata-and-internationalization) first, then `views[].title`. Without either title, the sidebar shows the directory name, such as `status`, including for an auto-discovered page. `display_name` sets the display name of the plugin itself.

The sidebar either groups views by plugin or lists them flat. Grouped mode shows one group per plugin containing all of its views in `pages` order; flat mode lists every view of every plugin in plugin order, and appends the plugin display name to a view title that repeats across plugins, such as `Settings (Meme Manager)`. When the display names repeat as well, the view directory and the plugin id are appended so every entry stays distinguishable.

The optional `icon` is a PNG, WebP, or SVG path relative to the plugin root. Bundle the file with your plugin, for example alongside the view's `index.html`. Multiple views can share an icon. The sidebar uses the view icon first and falls back to the plugin's root `logo.png` and then to the default puzzle icon if an image is missing or fails to load. When grouped by plugin, the group header uses the plugin logo with the puzzle as a fallback. Use self-contained SVG images.

For example, place the icon at `views/status/icon.svg` and add `icon: views/status/icon.svg` at the same level as `title`.

### Register the endpoint
<!-- #endregion page -->

<!-- #region frontend -->
<span id="add-the-frontend"></span>

## Call the endpoint {#frontend}

Create `views/status/index.html` in the plugin directory and load the module script with a relative URL.

```html
<!doctype html>
<html lang="en">
  <head><meta charset="utf-8"><title>Status</title></head>
  <body>
    <button id="ping" disabled>Ping</button>
    <pre id="result"></pre>
    <script type="module" src="./app.js"></script>
  </body>
</html>
```

In `views/status/app.js`, wait for the [bridge](./bridge.md) to initialize. Pass just `ping` to the bridge. WebUI supplies the plugin name.

```js
const bridge = window.AstrBotPluginView
const button = document.querySelector("#ping")
const result = document.querySelector("#result")

await bridge.ready()
button.disabled = false
button.onclick = async () => {
  button.disabled = true
  try {
    const reply = await bridge.apiGet("ping", { limit: 20 })
    result.textContent = JSON.stringify(reply, null, 2)
  } catch (error) {
    result.textContent = error.message
  } finally {
    button.disabled = false
  }
}
```

Reload the plugin, open **Status** on the plugin details page in WebUI and click **Ping**. Look for `"message": "pong"` and `"limit": 20` in the response. If the route cannot be found, check the [Web API path rules](./web-api.md).

## Example in use

![Meme Manager's standalone meme management page (Chinese UI)](/images/plugin-views/meme-manager.jpg)

[Meme Manager](https://github.com/anka-afk/astrbot_plugin_meme_manager) provides a standalone page for browsing, categorizing, and managing memes. Install the plugin, then open **Extensions → 表情包管理器 (Meme Manager)** in the WebUI. The page reads and writes data through plugin Web APIs without creating a chat message.
<!-- #endregion frontend -->
