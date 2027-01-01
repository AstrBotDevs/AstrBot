# 后端 Web API

[独立插件页面](./plugin-page.md)和从「＋」打开的[工作台](./workbench.md)可以请求插件的 Python 后端。消息创建的组件通过 [`@on.ui_action`](./chat-message.md) 交互。

<!--@include: ../../../_shared/plugin-views/web-api.md#routes-->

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

在[启动回调](../hooks.md#lifecycle)中使用 `self.context.web.route(path, methods=("GET",), description="")`。`<name>` 匹配单段路径，`<path:name>` 匹配包含斜杠的剩余路径，只能放在末尾。

<!--@include: ../../../_shared/plugin-views/web-api.md#frontend-->

宿主会在向 Runner 转发请求前移除 Cookie 和 Authorization 等凭据。

## 请求对象

处理器的第一个参数是 `astrbot_plugin.web.WebRequest` 实例。

| API | 说明 |
| --- | --- |
| `request.method` | HTTP 方法，例如 `GET`、`POST` |
| `request.path` | 当前 Dashboard API 路径 |
| `request.username` | 当前 Dashboard 用户名，可能为 `None` |
| `request.headers` | 请求头 |
| `request.client_host` | 客户端地址 |
| `request.path_params` | 路由动态参数字典 |
| `request.query` | query 参数，支持 `get()` 和 `getlist()` |
| `await request.body()` | 原始请求体 bytes |
| `await request.json()` | 解析 JSON。请求体为空或 JSON 无效时返回 `None` |
| `await request.text()` | 读取文本，默认使用 UTF-8 解码 |
| `request.stream()` | 异步迭代请求体的字节块 |

`bridge.upload()` 发送 `multipart/form-data`，字段名为 `file`。SDK 的 `WebRequest` 提供原始请求体。请使用 `request.headers.get("content-type")` 和 `request.stream()` 配合 multipart 解析库读取上传内容。检查文件大小和类型后再保存，并由服务端生成文件名。

## 响应对象

推荐从 `astrbot_plugin.web` 导入响应 helper：

```python
from astrbot_plugin.web import (
    error_response,
    file_response,
    json_response,
    stream_response,
)
```

<!--@include: ../../../_shared/plugin-views/web-api.md#responses-->

也可直接返回 `dict`、`list` 或 `(body, status_code)`。SDK 会将字典和列表序列化为 JSON。

以上四个函数都接受 `headers`。`json_response` 和 `stream_response` 默认返回 200，`error_response` 默认返回 400，可用 `status_code` 修改。文件和流可通过 `content_type` 指定类型。`stream_response` 接受同步或异步可迭代对象，默认类型是 `text/event-stream`。

需要纯文本或重定向时，从 `astrbot_plugin.web` 导入 `WebResponse`，使用 `WebResponse.text(text, status=200)` 或 `WebResponse.redirect(url, status=302)`。前端调用方式见 [JS Bridge](./bridge.md)。
