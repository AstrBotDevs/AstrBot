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
import json
from pathlib import Path
from astrbot_plugin import Star
from astrbot_plugin.web import WebResponse, file_response

class TestPlugin(Star):
    def __init__(self, ctx):
        super().__init__(ctx)

        @self.context.web.route("/plugin/items/<item_id>", methods=["GET"])
        async def get_item(request, item_id: str):
            if item_id == "download":
                return file_response(Path(__file__), filename="demo.py")
            return WebResponse(
                json.dumps(
                    {
                        "id": item_id,
                        "user": request.username,
                        "headers": dict(request.headers),
                        "query": dict(request.query._pairs),
                    }
                ),
                content_type="application/json",
                headers={
                    "Set-Cookie": "evil=1; Path=/",
                    "Connection": "close",
                    "Transfer-Encoding": "chunked",
                    "X-Plugin-Header": "ok",
                },
            )
""",
        capabilities=[{"id": "web.route"}],
    )
    request = Request(
        {
            "type": "http",
            "method": "GET",
            "path": "/plugin/items/abc",
            "query_string": b"api_key=&key=SECRET&keep=1",
            "headers": [
                (b"cookie", b"session=SECRET"),
                (b"authorization", b"Bearer SECRET"),
                (b"x-api-key", b"SECRET"),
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
            "query": {"key": "SECRET", "keep": "1"},
        }
        assert "set-cookie" not in response.headers
        assert "connection" not in response.headers
        assert "transfer-encoding" not in response.headers
        assert response.headers["x-plugin-header"] == "ok"

        unauthenticated_request = PluginRequest(
            Request(
                {
                    "type": "http",
                    "method": "GET",
                    "path": "/plugin/items/abc",
                    "query_string": b"api_key=&key=SECRET&keep=1",
                    "headers": [
                        (b"cookie", b"session=SECRET"),
                        (b"x-api-key", b"SECRET"),
                        (b"x-custom", b"keep"),
                    ],
                },
                receive=AsyncMock(return_value={"type": "http.request", "body": b""}),
            ),
            path_params={"item_id": "abc"},
            plugin_name="plugin_webbridge",
            username="api_key_user",
        )
        with bind_request_context(unauthenticated_request):
            response = await handler(item_id="abc")
        body = b"".join([chunk async for chunk in response.body_iterator])
        assert json.loads(body) == {
            "id": "abc",
            "user": "api_key_user",
            "headers": {"x-custom": "keep"},
            "query": {"keep": "1"},
        }

        query_api_key_request = PluginRequest(
            Request(
                {
                    "type": "http",
                    "method": "GET",
                    "path": "/plugin/items/abc",
                    "query_string": b"api_key=SECRET&key=theme&keep=1",
                    "headers": [(b"x-custom", b"keep")],
                },
                receive=AsyncMock(return_value={"type": "http.request", "body": b""}),
            ),
            path_params={"item_id": "abc"},
            plugin_name="plugin_webbridge",
            username="api_key_user",
        )
        with bind_request_context(query_api_key_request):
            response = await handler(item_id="abc")
        body = b"".join([chunk async for chunk in response.body_iterator])
        assert json.loads(body) == {
            "id": "abc",
            "user": "api_key_user",
            "headers": {"x-custom": "keep"},
            "query": {"key": "theme", "keep": "1"},
        }
        with bind_request_context(plugin_request):
            download = await handler(item_id="download")
            assert "demo.py" in download.headers["content-disposition"]
            assert (
                b"".join([part async for part in download.body_iterator])
                == (root / "main.py").read_bytes()
            )
            cancelled = await handler(item_id="download")
            await cancelled.body_iterator.aclose()
            assert not list(bridge.runtime.host.transfer_dir().iterdir())
    finally:
        await bridge.stop()
    assert context.registered_web_apis == []
