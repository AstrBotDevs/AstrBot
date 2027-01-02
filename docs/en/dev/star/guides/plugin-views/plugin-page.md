# Standalone plugin page

<!--@include: ../../../_shared/plugin-views/plugin-page.md#page-->

In `main.py`, use `astrbot.api.web`. Set `PLUGIN_NAME` to the `name` from `metadata.yaml`.

```python
from astrbot.api.star import Context, Star
from astrbot.api.web import json_response, request

PLUGIN_NAME = "astrbot_plugin_hello"


class HelloPlugin(Star):
    def __init__(self, context: Context):
        super().__init__(context)
        context.register_web_api(
            f"/{PLUGIN_NAME}/ping",
            self.page_ping,
            ["GET"],
            "View ping",
        )

    async def page_ping(self):
        """Return a response for the view's ping request.

        Returns:
            JSON containing the message, limit, and authenticated username.
        """
        limit = request.query.get("limit", 20, type=int)
        return json_response(
            {
                "message": "pong",
                "limit": limit,
                "username": request.username,
            }
        )
```

<!--@include: ../../../_shared/plugin-views/plugin-page.md#frontend-->
