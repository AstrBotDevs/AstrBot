# 后端 Web API

[独立插件页面](./plugin-page.md)和从「＋」打开的[工作台](./workbench.md)可以请求插件的 Python 后端。消息创建的组件通过 [`@filter.ui_action`](./chat-message.md) 交互。

<!--@include: ../../../_shared/plugin-views/web-api.md#routes-->

使用 `context.register_web_api(route, view_handler, methods, desc)` 注册接口。将 `PLUGIN_NAME` 替换为 `metadata.yaml` 中的 `name`。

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

## 请求对象

推荐导入：

```python
from astrbot.api.web import request
```

`request` 是当前请求的上下文代理，只能在插件 Web API handler 执行期间访问。常用字段和方法：

| API | 说明 |
| --- | --- |
| `request.method` | HTTP 方法，例如 `GET`、`POST` |
| `request.path` | 当前 Dashboard API 路径 |
| `request.plugin_name` | 从扩展路径解析出的插件名 |
| `request.username` | 当前 Dashboard 用户名，可能为 `None` |
| `request.headers` | 请求头 |
| `request.cookies` | 请求 cookies |
| `request.content_type` | 请求 Content-Type |
| `request.client_host` | 客户端地址 |
| `request.path_params` | 路由动态参数字典 |
| `request.query` | query 参数，支持 `get()` 和 `getlist()` |
| `await request.body()` | 原始请求体 bytes |
| `await request.json(default={})` | JSON 请求体，解析失败返回 default |
| `await request.form()` | 表单字段，不含上传文件 |
| `await request.files()` | 上传文件 |

query 参数使用示例：

```python
limit = request.query.get("limit", 20, type=int)
tags = request.query.getlist("tag")
```

JSON 请求体使用示例：

```python
payload = await request.json(default={})
enabled = bool(payload.get("enabled"))
```

文件上传使用示例：

```python
from pathlib import Path
from uuid import uuid4

# AstrBot v4.30.0 之前的导入方式：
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

`request.form()` 和 `request.files()` 会缓存解析结果，可以在同一个 handler 中各调用一次。

## 响应对象

推荐从 `astrbot.api.web` 导入响应 helper：

```python
from astrbot.api.web import (
    error_response,
    file_response,
    json_response,
    stream_response,
)
```

<!--@include: ../../../_shared/plugin-views/web-api.md#responses-->

直接返回 `dict`、`list`、`(body, status_code)` 或底层 Response 对象仍然可用；文档和新插件推荐优先使用 `astrbot.api.web` helper，让插件代码和 Dashboard 内部框架解耦。

## Quart 兼容

为了兼容旧插件，通过 `context.register_web_api()` 注册的 handler 仍会进入 Quart 兼容请求上下文。旧代码可以继续使用：

```python
from quart import jsonify, request
```

新插件和新文档推荐使用：

```python
from astrbot.api.web import json_response, request
```

不要在同一个 handler 中混用两个 `request` 代理，迁移时按 handler 逐步替换即可。
