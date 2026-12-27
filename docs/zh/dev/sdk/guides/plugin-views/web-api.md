# 后端 Web API

[独立插件页面](./plugin-page.md)和从「＋」打开的[工作台](./workbench.md)可以请求插件的 Python 后端。消息创建的组件通过 [`@on.ui_action`](./chat-message.md) 交互。

## 注册路由

将以下权限合并到 `metadata.yaml`。如果把它设为可选权限，请在注册路由前检查 `self.context.capabilities.has("web.route")`，未获授权时跳过注册。

```yaml
capabilities:
  required:
    - id: web.route
```

在 `main.py` 的 `@lifecycle.startup` 方法内注册路由，Runner 会在握手时上报。默认方法是 GET。路径中的 `<item_id>` 会作为同名关键字参数传给处理器。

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

返回字典时 SDK 会发送 JSON。成功响应中有非 `null` 的 `data` 字段时，Bridge 返回这个字段的值，否则返回整个响应体。HTTP 错误或 `status: "error"` 会让 Promise 被拒绝。

## 身份和权限

`request.username` 表示请求的登录用户。访问受限数据前，检查身份是否存在、当前用户是否有权访问该资源。插件不能仅凭前端提交的用户或会话 ID 授权。宿主转发给 Runner 的请求中会移除 Cookie 和 Authorization 等凭据。

更多用法见 [Web 路由](https://astrbotdevs.github.io/astrbot-plugin-sdk/ref/web/)和 [HTTP 请求与响应](https://astrbotdevs.github.io/astrbot-plugin-sdk/ref/http/)。
