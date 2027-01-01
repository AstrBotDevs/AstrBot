# Standalone plugin page

<!--@include: ../../../_shared/plugin-views/plugin-page.md#page-->

This example requires `web.route`. Merge this [permission](../plugin-metadata.md#capabilities) into `metadata.yaml`. Static pages can omit both this permission and the backend route.

```yaml
capabilities:
  required:
    - id: web.route
```

In `main.py`, register a GET route at startup. The value of `self.context.plugin.name` comes from the plugin manifest and matches the prefix WebUI adds to the request.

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
