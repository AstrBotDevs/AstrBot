# Standalone plugin page

Use `target="plugin_page"` for settings or dashboards that do not belong to a chat message. Users open the page from the WebUI plugin entry. The page reads and saves data through plugin Web APIs.

![Meme Manager's standalone meme management page (Chinese UI)](/images/plugin-views/meme-manager.jpg)

[Meme Manager](https://github.com/anka-afk/astrbot_plugin_meme_manager) provides a standalone page for browsing, categorizing, and managing memes. Install the plugin, then open **Extensions → 表情包管理器 (Meme Manager)** in the WebUI. The page reads and writes data through plugin Web APIs without creating a chat message.

## Create the view files {#directory-layout}

Place the page assets under `views/<view_name>/`. Use only ASCII letters, digits, underscores, and hyphens in view names. When the plugin loads, AstrBot scans for `views/<view_name>/index.html` and registers entries absent from `metadata.yaml` as standalone pages. Reload the plugin after adding, removing, or renaming a page.

Start with an existing plugin. `PLUGIN_NAME` must match `name` in its `metadata.yaml`.

```text
astrbot_plugin_view_demo/
├─ metadata.yaml
├─ main.py
└─ views/
   ├─ bridge-demo/
   │  ├─ index.html
   │  ├─ icon.svg
   │  └─ app.js
   └─ settings/
      └─ index.html
```

Use simple directory names for `view_name`, such as `settings` or `bridge-demo`. Do not use an empty name, `.`, `..`, a name starting with `.`, or a name containing `/` or `\`.

Users open views from the plugin detail page in the WebUI.

Undeclared directories can still be discovered as standalone pages. The default target for metadata declarations is `plugin_page`; this target does not use `event.view_result()` or declare `actions`.

## Register the page and endpoint {#register-the-page}

Plugin backend code should use `astrbot.api.web`. Avoid exposing raw FastAPI, Starlette, or Quart request objects as the public API for your plugin business logic.

Add to `metadata.yaml`:

```yaml
views:
  - name: bridge-demo
    target: plugin_page
    title: Bridge Demo
    icon: views/bridge-demo/icon.svg
```

`name` matches the directory under `views/`. The WebUI sidebar uses the [translated view title](./bridge.md#view-metadata-and-internationalization) first, then `views[].title`. Without either title, the sidebar shows the directory name, such as `bridge-demo`, including for an auto-discovered page. `display_name` sets the display name of the plugin itself.

The sidebar either groups views by plugin or lists them flat. Grouped mode shows one group per plugin containing all of its views in `pages` order; flat mode lists every view of every plugin in plugin order, and appends the plugin display name to a view title that repeats across plugins, such as `Settings (Meme Manager)`. When the display names repeat as well, the view directory and the plugin id are appended so every entry stays distinguishable.

The optional `icon` is a PNG, WebP, or SVG path relative to the plugin root. Bundle the file with your plugin, for example alongside the view's `index.html`. Multiple views can share an icon. The sidebar uses the view icon first and falls back to the plugin's root `logo.png` and then to the default puzzle icon if an image is missing or fails to load. When grouped by plugin, the group header uses the plugin logo with the puzzle as a fallback. Use self-contained SVG images.

`main.py`:

```python
from astrbot.api.star import Context, Star
from astrbot.api.web import json_response, request

PLUGIN_NAME = "astrbot_plugin_view_demo"


class MyPlugin(Star):
    def __init__(self, context: Context):
        super().__init__(context)
        context.register_web_api(
            f"/{PLUGIN_NAME}/ping",
            self.page_ping,
            ["GET"],
            "View ping",
        )

    async def page_ping(self):
        """Return a response for the view's ping request.

        Returns:
            JSON containing the message, limit, and authenticated username.
        """
        limit = request.query.get("limit", 20, type=int)
        return json_response(
            {
                "message": "pong",
                "limit": limit,
                "username": request.username,
            }
        )
```

## Call the endpoint {#frontend}

`views/bridge-demo/index.html`

```html
<!doctype html>
<html lang="en">
  <head>
    <meta charset="utf-8" />
    <title>Plugin View Demo</title>
  </head>
  <body>
    <button id="ping">Ping</button>
    <pre id="output"></pre>
    <script type="module" src="./app.js"></script>
  </body>
</html>
```

`views/bridge-demo/app.js`

```js
const bridge = window.AstrBotPluginView;
const output = document.getElementById("output");

const context = await bridge.ready();
output.textContent = JSON.stringify(context, null, 2);

document.getElementById("ping").addEventListener("click", async () => {
  const result = await bridge.apiGet("ping", { limit: 20 });
  output.textContent = JSON.stringify(result, null, 2);
});
```

Reload the plugin, open `bridge-demo`, and click **Ping**. The response should contain `message: "pong"`. The host injects the SDK automatically. See the [shared Bridge API](./bridge.md) for themes and context, and [backend Web APIs](./web-api.md) for routes, requests, and responses.
