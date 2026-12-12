import asyncio
import time

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from astrbot.core.platform.sources.weixin_oc.login_registration import (
    DEFAULT_WEIXIN_OC_BASE_URL,
    normalize_weixin_oc_base_url,
    poll_weixin_oc_login_once,
    request_weixin_oc_login_qr,
    weixin_oc_login_result,
)


def test_normalize_weixin_oc_base_url_uses_default_and_strips_slash():
    assert normalize_weixin_oc_base_url("") == DEFAULT_WEIXIN_OC_BASE_URL
    assert (
        normalize_weixin_oc_base_url("https://ilinkai.weixin.qq.com/")
        == DEFAULT_WEIXIN_OC_BASE_URL
    )


def test_weixin_oc_login_result_maps_confirmed_payload():
    result = weixin_oc_login_result(
        {
            "status": "confirmed",
            "bot_token": "token",
            "ilink_bot_id": "bot-id",
            "baseurl": "https://example.com/",
            "ilink_user_id": "user-id",
        },
        default_base_url=DEFAULT_WEIXIN_OC_BASE_URL,
    )

    assert result == {
        "status": "created",
        "qr_status": "confirmed",
        "weixin_oc_token": "token",
        "weixin_oc_account_id": "bot-id",
        "weixin_oc_base_url": "https://example.com",
        "weixin_oc_user_id": "user-id",
    }


def test_weixin_oc_login_result_maps_wait_and_expired_payloads():
    assert weixin_oc_login_result(
        {"status": "wait"},
        default_base_url=DEFAULT_WEIXIN_OC_BASE_URL,
    ) == {"status": "pending", "qr_status": "wait"}

    assert weixin_oc_login_result(
        {"status": "expired"},
        default_base_url=DEFAULT_WEIXIN_OC_BASE_URL,
    ) == {"status": "expired", "qr_status": "expired", "message": "二维码已过期"}


@pytest.mark.asyncio
async def test_qr_registration_sends_version_and_preserves_pin():
    async def issue(request):
        assert request.query == {"bot_type": "3"}
        assert request.headers["iLink-App-Id"] == "bot"
        assert request.headers["iLink-App-ClientVersion"] == "132106"
        assert "Authorization" not in request.headers
        assert await request.json() == {"local_token_list": []}
        return web.json_response({"qrcode": "ticket", "qrcode_img_content": "display"})

    async def poll(request):
        assert request.query["qrcode"] == "ticket"
        assert request.headers["iLink-App-ClientVersion"] == "132106"
        assert request.headers["iLink-App-Id"] == "bot"
        assert "AuthorizationType" not in request.headers
        if "verify_code" not in request.query:
            return web.json_response({"status": "confirmed_but_need_verifycode"})
        assert request.query["verify_code"] == "0021"
        return web.json_response({"status": "confirmed", "bot_token": "test-token"})

    app = web.Application()
    app.router.add_post("/ilink/bot/get_bot_qrcode", issue)
    app.router.add_get("/ilink/bot/get_qrcode_status", poll)
    async with TestServer(app) as server:
        config = {"weixin_oc_base_url": str(server.make_url("/"))}
        qr = await request_weixin_oc_login_qr(config)
        args = {"platform_config": config, "qrcode": qr.qrcode}
        assert (await poll_weixin_oc_login_once(**args))[
            "status"
        ] == "verification_required"
        result = await poll_weixin_oc_login_once(**args, verify_code="0021")
        assert result["weixin_oc_token"] == "test-token"


@pytest.mark.asyncio
async def test_running_adapter_routes_pin_to_current_qr_challenge(monkeypatch):
    from astrbot.core.platform.sources.weixin_oc.weixin_oc_adapter import (
        OpenClawLoginSession,
        WeixinOCAdapter,
    )
    from astrbot.core.platform.sources.weixin_oc.weixin_oc_client import WeixinOCClient

    requests = []
    responses = iter(
        [
            {"status": "scaned_but_redirect", "redirect_host": "regional.example"},
            {"status": "need_verifycode"},
            {"status": "need_verifycode"},
            {"status": "binded_redirect"},
        ]
    )

    async def respond(client, method, endpoint, *, params, **kwargs):
        requests.append((client.base_url, params.copy()))
        return next(responses)

    monkeypatch.setattr(WeixinOCClient, "request_json", respond)
    adapter = WeixinOCAdapter({"id": "test-weixin"}, {}, asyncio.Queue())
    session = OpenClawLoginSession("session", "ticket", "display", time.time())
    adapter._login_session = session
    await adapter._poll_qr_status(session)
    await adapter._poll_qr_status(session)
    assert session.login_status == "verification_required"
    await adapter._poll_qr_status(session)
    assert len(requests) == 2
    assert not adapter.submit_login_code("old-session", "1234")
    assert adapter.submit_login_code("session", "0012")
    assert not adapter.submit_login_code("session", "3456")
    await adapter._poll_qr_status(session)
    assert session.code_rejected
    assert adapter.submit_login_code("session", "0013")
    await adapter._poll_qr_status(session)
    assert session.login_status == "already_bound"
    assert not adapter.token
    assert requests == [
        (DEFAULT_WEIXIN_OC_BASE_URL, {"qrcode": "ticket"}),
        ("https://regional.example", {"qrcode": "ticket"}),
        ("https://regional.example", {"qrcode": "ticket", "verify_code": "0012"}),
        ("https://regional.example", {"qrcode": "ticket", "verify_code": "0013"}),
    ]


def test_blocked_pin_and_service_errors_stop_registration():
    assert (
        weixin_oc_login_result(
            {"status": "verify_code_blocked"},
            default_base_url=DEFAULT_WEIXIN_OC_BASE_URL,
        )["status"]
        == "verification_blocked"
    )
    assert (
        weixin_oc_login_result(
            {"ret": -1}, default_base_url=DEFAULT_WEIXIN_OC_BASE_URL
        )["status"]
        == "error"
    )
