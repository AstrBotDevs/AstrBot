# Backend Web APIs

[Standalone plugin pages](./plugin-page.md) and [workbench pages](./workbench.md) opened from **+** can call the plugin's Python backend. Components created from messages interact through [`@filter.ui_action`](./chat-message.md).

<!--@include: ../../../_shared/plugin-views/web-api.md#routes-->

Register each endpoint with `context.register_web_api(route, view_handler, methods, desc)`. Set `PLUGIN_NAME` to the `name` from `metadata.yaml`.

```python
from astrbot.api.star import Context, Star
from astrbot.api.web import error_response, json_response, request

PLUGIN_NAME = "astrbot_plugin_hello"


class HelloPlugin(Star):
    def __init__(self, context: Context):
        super().__init__(context)
        prefix = f"/{PLUGIN_NAME}"
        context.register_web_api(
            f"{prefix}/items/<item_id>", self.get_item, ["GET"], "Get item"
        )
        context.register_web_api(
            f"{prefix}/preview", self.preview, ["POST"], "Preview text"
        )

    async def get_item(self, item_id: str):
        page = request.query.get("page", 1, type=int)
        return json_response({"id": item_id, "page": page})

    async def preview(self):
        body = await request.json()
        if not isinstance(body, dict) or not isinstance(body.get("text"), str):
            return error_response("Expected a text field", status_code=400)
        return json_response({"characters": len(body["text"])})
```

<!--@include: ../../../_shared/plugin-views/web-api.md#frontend-->

## Request object

Recommended import:

```python
from astrbot.api.web import request
```

`request` is a context proxy for the current request and is only available while a plugin Web API handler is running. Common fields and methods:

| API | Description |
| --- | --- |
| `request.method` | HTTP method, such as `GET` or `POST` |
| `request.path` | Current Dashboard API path |
| `request.plugin_name` | Plugin name parsed from the extension path |
| `request.username` | Current Dashboard username, possibly `None` |
| `request.headers` | Request headers |
| `request.cookies` | Request cookies |
| `request.content_type` | Request Content-Type |
| `request.client_host` | Client address |
| `request.path_params` | Dynamic route parameters |
| `request.query` | Query parameters with `get()` and `getlist()` |
| `await request.body()` | Raw request body bytes |
| `await request.json(default={})` | JSON body, returning default on parse failure |
| `await request.form()` | Form fields without uploaded files |
| `await request.files()` | Uploaded files |

Query example:

```python
limit = request.query.get("limit", 20, type=int)
tags = request.query.getlist("tag")
```

JSON example:

```python
payload = await request.json(default={})
enabled = bool(payload.get("enabled"))
```

Upload example:

```python
from pathlib import Path
from uuid import uuid4

# Before AstrBot v4.30.0:
# from astrbot.core.utils.astrbot_path import get_astrbot_plugin_data_path
from astrbot.api.util import get_astrbot_plugin_data_path
from astrbot.api.web import PluginUploadFile, error_response, json_response, request


async def import_file(self):
    form = await request.form()
    files = await request.files()
    upload: PluginUploadFile | None = files.get("file")
    if not isinstance(upload, PluginUploadFile):
        return error_response("missing file")

    target_dir = (
        Path(get_astrbot_plugin_data_path())
        / (request.plugin_name or "unknown_plugin")
        / "imports"
    )
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / uuid4().hex
    await upload.save(target)
    return json_response(
        {
            "filename": upload.filename,
            "content_type": upload.content_type,
            "tag": form.get("tag"),
        }
    )
```

`request.form()` and `request.files()` cache the parsed multipart data, so calling both in the same handler is fine.

## Responses

Recommended response helpers:

```python
from astrbot.api.web import (
    error_response,
    file_response,
    json_response,
    stream_response,
)
```

<!--@include: ../../../_shared/plugin-views/web-api.md#responses-->

Returning a `dict`, `list`, `(body, status_code)`, or a lower-level Response object still works. New plugins should prefer `astrbot.api.web` helpers so plugin code remains decoupled from the Dashboard's internal web framework.

## Quart compatibility

For backward compatibility, handlers registered through `context.register_web_api()` still run inside a Quart-compatible request context. Existing plugins can continue to use:

```python
from quart import jsonify, request
```

New plugins and new documentation should use:

```python
from astrbot.api.web import json_response, request
```

Do not mix the two `request` proxies in the same handler. Migrate one handler at a time.
