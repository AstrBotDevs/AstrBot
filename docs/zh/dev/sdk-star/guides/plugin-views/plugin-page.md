# 独立插件页面

<!--@include: ../../../_shared/plugin-views/plugin-page.md#page-->

此示例需要 `web.route`。请将以下[权限](../plugin-metadata.md#capabilities)合并到 `metadata.yaml`。只展示静态内容时可省略这项权限和后端路由。

```yaml
capabilities:
  required:
    - id: web.route
```

在 `main.py` 的启动方法中注册 GET 路由。`self.context.plugin.name` 取自插件清单，和前端请求的插件名前缀一致。

```python
from astrbot_plugin import Star, lifecycle
from astrbot_plugin.web import WebRequest


class HelloPlugin(Star):
    @lifecycle.startup
    async def start(self):
        @self.context.web.route(f"/{self.context.plugin.name}/ping")
        async def ping(request: WebRequest):
            limit = request.query.get("limit", 20, type=int)
            return {"message": "pong", "limit": limit, "username": request.username}
```

<!--@include: ../../../_shared/plugin-views/plugin-page.md#frontend-->
