<!-- #region routes -->
<span id="注册路由"></span>

## 路由注册

在[最小实例](../simple.md)的 `main.py` 中实现两个接口。`GET items/42?page=2` 返回条目编号和页码，`POST preview` 返回提交的文本长度。
<!-- #endregion routes -->

<!-- #region frontend -->
支持的动态片段：

- `<name>`：匹配单个路径片段。
- `<path:name>`：匹配后续多级路径。

例如，`/<插件名>/items/<item_id>` 会匹配 `/api/v1/plugins/extensions/<插件名>/items/42`，处理器通过关键字参数 `item_id` 收到字符串 `"42"`。

## 从视图请求

在视图的模块脚本中调用以下方法。注册路径包含 `/<插件名>/`，前端只传后面的相对路径。查询参数通过 `apiGet` 的第二个参数传入。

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

成功响应中有非 `null` 的 `data` 字段时，Bridge 返回这个字段的值，否则返回整个响应体。HTTP 错误或 `status: "error"` 会让 Promise 被拒绝。

## 身份和权限

`request.username` 表示登录用户，可能为 `None`。请在处理器中确认用户身份和资源访问权限。例如，读取会话内容前要核对该用户是否拥有该会话。前端提交的用户或会话 ID 本身不能证明访问权限。
<!-- #endregion frontend -->

<!-- #region responses -->
JSON 响应：

```python
return json_response({"saved": True})
```

错误响应：

```python
return error_response("invalid threshold", status_code=400)
```

将 `export_path` 指向已生成的文件，即可返回下载响应。

```python
return file_response(
    export_path,
    filename="export.json",
    content_type="application/json",
)
```

在异步处理器内返回 SSE 响应。每个事件以空行结尾。

```python
import json

async def events():
    yield f"data: {json.dumps({'state': 'started'})}\n\n"
    yield f"data: {json.dumps({'state': 'done'})}\n\n"

return stream_response(events())
```
<!-- #endregion responses -->
