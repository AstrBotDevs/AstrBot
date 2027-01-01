<!-- #region routes -->
<span id="register-routes"></span>

## Route registration

Add two routes to `main.py` in the [minimal example](../simple.md). `GET items/42?page=2` returns the item ID and page number. `POST preview` returns the length of the submitted text.
<!-- #endregion routes -->

<!-- #region frontend -->
Supported dynamic segments:

- `<name>`: matches one path segment.
- `<path:name>`: matches the remaining multi-segment path.

For example, `/<plugin_name>/items/<item_id>` matches `/api/v1/plugins/extensions/<plugin_name>/items/42`. The handler receives the string `"42"` as the keyword argument `item_id`.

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

If a successful response contains a non-null `data` field, the bridge returns its value. Otherwise, it returns the whole response body. HTTP errors and `status: "error"` reject the promise.

## Identity and permissions

`request.username` identifies the signed-in user and may be `None`. Check the user’s identity and permissions before serving restricted data. For example, verify session ownership before returning a conversation. User and session IDs supplied by the client cannot establish authorization.
<!-- #endregion frontend -->

<!-- #region responses -->
JSON response:

```python
return json_response({"saved": True})
```

Error response:

```python
return error_response("invalid threshold", status_code=400)
```

Set `export_path` to a file you have prepared for download.

```python
return file_response(
    export_path,
    filename="export.json",
    content_type="application/json",
)
```

Return an SSE response inside an async handler. End each event with a blank line.

```python
import json

async def events():
    yield f"data: {json.dumps({'state': 'started'})}\n\n"
    yield f"data: {json.dumps({'state': 'done'})}\n\n"

return stream_response(events())
```
<!-- #endregion responses -->
