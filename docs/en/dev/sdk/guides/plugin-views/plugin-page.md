# Standalone plugin page

Add a **Status** page to WebUI. When a user clicks **Ping**, the page displays `pong` from the plugin.

## Declare the page and permission

Keep the `main:Main` entry point from the [minimal example](../simple.md). Merge these fields into the top level of `metadata.yaml`. This page calls the Python backend, so it needs `web.route`. A static page can omit that permission.

```yaml
views:
  - name: status
    target: plugin_page
    title: Status
capabilities:
  required:
    - id: web.route
```

## Register the endpoint

In `main.py`, register a GET route at startup. The value of `self.context.plugin.name` comes from the plugin manifest and matches the prefix WebUI adds to the request.

```python
from astrbot_plugin import Star, lifecycle
from astrbot_plugin.web import WebRequest


class Main(Star):
    @lifecycle.startup
    async def start(self):
        @self.context.web.route(f"/{self.context.plugin.name}/ping")
        async def ping(request: WebRequest):
            return {"message": "pong", "user": request.username}
```

## Add the frontend

Create `views/status/index.html` in the plugin directory and load the module script with a relative URL.

```html
<!doctype html>
<html lang="en">
  <head><meta charset="utf-8"><title>Status</title></head>
  <body>
    <button id="ping" disabled>Ping</button>
    <output id="result"></output>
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
    const reply = await bridge.apiGet("ping")
    result.textContent = reply.message
  } catch (error) {
    result.textContent = error.message
  } finally {
    button.disabled = false
  }
}
```

Reload the plugin, check that the permission was granted, open **Status** on the plugin details page in WebUI and click **Ping**. If the route cannot be found, check the [Web API path rules](./web-api.md).
