# Backend Web APIs

[Standalone plugin pages](./plugin-page.md) and [workbench pages](./workbench.md) opened from **+** can call the plugin's Python backend. Components created from messages interact through [`@on.ui_action`](./chat-message.md).

## Register routes

Merge this permission into `metadata.yaml`. If you make it optional, check `self.context.capabilities.has("web.route")` before registering routes and skip registration if the host denied it.

```yaml
capabilities:
  required:
    - id: web.route
```

Register routes in the `@lifecycle.startup` method in `main.py`. The Runner reports them during the handshake. GET is the default. The handler receives the `<item_id>` path segment as a keyword argument of the same name.

```python
from astrbot_plugin import Star, lifecycle
from astrbot_plugin.web import WebRequest, error_response


class Main(Star):
    @lifecycle.startup
    async def start(self):
        prefix = f"/{self.context.plugin.name}"

        @self.context.web.route(f"{prefix}/items/<item_id>")
        async def get_item(request: WebRequest, item_id: str):
            page = request.query.get("page", 1, type=int)
            return {"id": item_id, "page": page}

        @self.context.web.route(f"{prefix}/preview", methods=("POST",))
        async def preview(request: WebRequest):
            body = await request.json()
            if not isinstance(body, dict) or not isinstance(body.get("text"), str):
                return error_response("Expected a text field", status_code=400)
            return {"characters": len(body["text"])}
```

## Call the routes from a view

Run the following code in the view's module script. The registered route includes the `/<plugin_name>/` prefix. The frontend passes only the remaining relative path. Supply query parameters as the second argument to `apiGet`.

```js
const bridge = window.AstrBotPluginView
await bridge.ready()

try {
  const item = await bridge.apiGet("items/42", { page: 2 })
  const preview = await bridge.apiPost("preview", { text: "Hello" })
  console.log(item.id, item.page, preview.characters) // "42", 2, 5
} catch (error) {
  console.error(error.message)
}
```

The SDK serializes returned dictionaries as JSON. If a successful response contains a non-null `data` field, the bridge returns its value. Otherwise, it returns the whole response body. HTTP errors and `status: "error"` reject the promise.

## Identity and permissions

`request.username` identifies the signed-in user. Before serving restricted data, verify the identity is present and authorized to access that resource. A user or session ID supplied by the frontend alone cannot establish authorization. The host strips credentials such as Cookie and Authorization headers before forwarding requests to the Runner.

See [Web routes](https://astrbotdevs.github.io/astrbot-plugin-sdk/ref/web/) and [HTTP requests and responses](https://astrbotdevs.github.io/astrbot-plugin-sdk/ref/http/) for more examples.
