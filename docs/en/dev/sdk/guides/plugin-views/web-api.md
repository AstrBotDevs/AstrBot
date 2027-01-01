# Backend Web APIs

[Standalone plugin pages](./plugin-page.md) and [workbench pages](./workbench.md) opened from **+** can call the plugin's Python backend. Components created from messages interact through [`@on.ui_action`](./chat-message.md).

<!--@include: ../../../_shared/plugin-views/web-api.md#routes-->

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


class HelloPlugin(Star):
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

Use `self.context.web.route(path, methods=("GET",), description="")` in the [startup callback](../hooks.md#lifecycle). Use `<name>` for one segment or `<path:name>` at the end to capture a path including slashes.

<!--@include: ../../../_shared/plugin-views/web-api.md#frontend-->

The host strips credentials such as Cookie and Authorization headers before forwarding requests to the Runner.

## Request object

The handler receives an `astrbot_plugin.web.WebRequest` instance as its first argument.

| API | Description |
| --- | --- |
| `request.method` | HTTP method, such as `GET` or `POST` |
| `request.path` | Current Dashboard API path |
| `request.username` | Current Dashboard username, possibly `None` |
| `request.headers` | Request headers |
| `request.client_host` | Client address |
| `request.path_params` | Dynamic route parameters |
| `request.query` | Query parameters with `get()` and `getlist()` |
| `await request.body()` | Raw request body bytes |
| `await request.json()` | Parse JSON, returning `None` for an empty or invalid body |
| `await request.text()` | Decode text using UTF-8 by default |
| `request.stream()` | Iterate asynchronously over chunks of the request body |

`bridge.upload()` sends a `multipart/form-data` body with a `file` field. The SDK’s `WebRequest` exposes the raw body. Use a multipart parser with `request.headers.get("content-type")` and `request.stream()` to read uploads. Check file size and type and generate the filename on the server before saving.

## Responses

Recommended response helpers:

```python
from astrbot_plugin.web import (
    error_response,
    file_response,
    json_response,
    stream_response,
)
```

<!--@include: ../../../_shared/plugin-views/web-api.md#responses-->

You can also return a `dict`, a `list` or a `(body, status_code)` tuple. The SDK serializes dictionaries and lists as JSON.

All four helpers accept `headers`. Set `status_code` to override the default of 200 for `json_response` and `stream_response` or 400 for `error_response`. Files and streams accept `content_type`. Pass a sync or async iterable to `stream_response`, which defaults to `text/event-stream`.

For plain text or redirects, import `WebResponse` from `astrbot_plugin.web` and use `WebResponse.text(text, status=200)` or `WebResponse.redirect(url, status=302)`. See [JS Bridge](./bridge.md) for frontend calls.
