from __future__ import annotations

import json
from unittest.mock import AsyncMock, MagicMock

import pytest
from starlette.requests import Request

from astrbot.api.web import PluginRequest, bind_request_context
from tests.unit.sdk_runtime import SDKTestPlugin, write_sdk_plugin


@pytest.mark.asyncio
async def test_web_route_forwards_identity_without_dashboard_credentials(tmp_path):
    root = tmp_path / "webbridge"
    write_sdk_plugin(
        root,
        """
from astrbot_sdk import Star

class TestPlugin(Star):
    def __init__(self, ctx):
        super().__init__(ctx)

        @self.context.web.route("/plugin/items/<item_id>", methods=["GET"])
        async def get_item(request, item_id: str):
            return {"id": item_id, "user": request.username, "headers": dict(request.headers)}
""",
        capabilities=[{"id": "web.route"}],
    )
    request = Request(
        {
            "type": "http",
            "method": "GET",
            "path": "/plugin/items/abc",
            "query_string": b"",
            "headers": [
                (b"cookie", b"session=SECRET"),
                (b"authorization", b"Bearer SECRET"),
                (b"x-custom", b"keep"),
            ],
        },
        receive=AsyncMock(return_value={"type": "http.request", "body": b""}),
    )
    context = MagicMock(registered_web_apis=[])
    bridge = SDKTestPlugin(root, context)
    try:
        await bridge.start()
        ((_, handler, _, _),) = context.registered_web_apis
        plugin_request = PluginRequest(
            request,
            path_params={"item_id": "abc"},
            plugin_name="plugin_webbridge",
            username="admin",
        )
        with bind_request_context(plugin_request):
            response = await handler(item_id="abc")
        body = b"".join([chunk async for chunk in response.body_iterator])
        assert json.loads(body) == {
            "id": "abc",
            "user": "admin",
            "headers": {"x-custom": "keep"},
        }
    finally:
        await bridge.stop()
    assert context.registered_web_apis == []
