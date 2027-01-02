import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer
from qqbot import APIError, Client
from qqofficial_helpers import signed_request

from astrbot.api.platform import AstrBotMessage, MessageType, PlatformMetadata
from astrbot.core.platform.sources.qqofficial.qqofficial_message_event import (
    QQOfficialMessageEvent,
)
from astrbot.core.platform.sources.qqofficial.qqofficial_platform_adapter import (
    QQOfficialPlatformAdapter,
)
from astrbot.core.platform.sources.qqofficial_webhook.qo_webhook_adapter import (
    QQOfficialWebhookPlatformAdapter,
)
from astrbot.core.platform.sources.qqofficial_webhook.qo_webhook_server import (
    QQOfficialWebhook,
)

AVATAR_URL = "https://thirdqq.qlogo.cn/bqqthird?key=avatar-key&s=640"


@pytest.mark.asyncio
@pytest.mark.parametrize("transport", ["websocket", "webhook"])
@pytest.mark.parametrize(
    ("event_name", "author_fields", "nickname", "group_nickname", "avatar"),
    [
        (
            "C2C_MESSAGE_CREATE",
            {"username": "Personal Name", "avatar": AVATAR_URL},
            "Personal Name",
            None,
            AVATAR_URL,
        ),
        ("C2C_MESSAGE_CREATE", {}, "", None, None),
        (
            "GROUP_MESSAGE_CREATE",
            {
                "username": "Personal Name",
                "member_nickname": "Group Name",
                "avatar": AVATAR_URL,
            },
            "Group Name",
            "Group Name",
            AVATAR_URL,
        ),
        (
            "GROUP_AT_MESSAGE_CREATE",
            {"member_nickname": "Group Name", "avatar": AVATAR_URL},
            "Group Name",
            "Group Name",
            AVATAR_URL,
        ),
        (
            "GROUP_MESSAGE_CREATE",
            {"username": "Legacy Name"},
            "Legacy Name",
            None,
            None,
        ),
        ("GROUP_AT_MESSAGE_CREATE", {}, "", None, None),
        (
            "GROUP_MESSAGE_CREATE",
            {"username": None, "member_nickname": "", "avatar": None},
            "",
            None,
            None,
        ),
    ],
)
async def test_qq_sender_profiles_on_inbound_events(
    transport, event_name, author_fields, nickname, group_nickname, avatar, monkeypatch
):
    is_group = event_name != "C2C_MESSAGE_CREATE"
    sender_id = "member-1" if is_group else "user-1"
    group_id = "group-1" if is_group else ""
    author_id_field = "member_openid" if is_group else "user_openid"
    payload = {
        "op": 0,
        "s": 1,
        "t": event_name,
        "id": "event-1",
        "d": {
            "id": "message-1",
            "content": "hello",
            "author": {author_id_field: sender_id, **author_fields},
        },
    }
    if is_group:
        payload["d"]["group_openid"] = group_id
    payload["d"]["author"]["union_openid"] = "union-1"
    payload["d"]["message_scene"] = {"ext": ["msg_idx=ref"]}

    config = {
        "id": "qq-test",
        "appid": "123",
        "secret": "secret",
        "enable_group_c2c": True,
        "enable_guild_direct_message": False,
    }
    queue = asyncio.Queue()
    request = AsyncMock(return_value={"group_name": "QQ Group"})
    if transport == "webhook":
        adapter = QQOfficialWebhookPlatformAdapter(config, {}, queue)
        adapter.webhook_helper = QQOfficialWebhook(config, adapter.client)
        monkeypatch.setattr(adapter.client.groups, "get", request)
        callback = signed_request(config["secret"], payload)
        assert await adapter.webhook_callback(callback) == {"op": 12, "d": 0}
    else:
        adapter = QQOfficialPlatformAdapter(config, {}, queue)
        monkeypatch.setattr(adapter.client.groups, "get", request)
        await adapter.client.dispatch(payload)

    event = await asyncio.wait_for(queue.get(), timeout=2)
    assert event.get_extra("union_openid") == "union-1"
    assert event.get_extra("message_scene") == payload["d"]["message_scene"]
    assert event.get_sender_name() == nickname
    assert event.get_sender_group_nickname() == group_nickname
    assert event.get_extra("sender_avatar") == avatar
    assert event.get_sender_id() == sender_id
    assert event.get_group_id() == group_id
    assert event.get_session_id() == (group_id or sender_id)
    if is_group:
        assert event.message_obj.group.group_avatar is None
        request.assert_awaited_once()
        request.assert_awaited_once_with(group_id)
    else:
        request.assert_not_awaited()

    request.reset_mock()
    profile = {
        "username": "Profile Name",
        "avatar": AVATAR_URL,
        "allow_proactive_msg": False,
        "union_openid": "union-user-1",
    }
    request.return_value = profile
    monkeypatch.setattr(adapter.client.users, "get", request)
    assert await event.get_user_info("user-1") == profile
    request.assert_awaited_once()
    request.assert_awaited_once_with("user-1")
    await adapter.client.close()


@pytest.mark.asyncio
async def test_user_info_lookup_decodes_json_with_charset_through_sdk():
    profile = {"username": "Profile Name", "allow_proactive_msg": False}

    async def token(_request):
        return web.json_response({"access_token": "local-test", "expires_in": 3600})

    async def get_profile(_request):
        assert _request.headers["Authorization"] == "QQBot local-test"
        return web.Response(
            body=json.dumps(profile).encode("utf-8"),
            headers={"Content-Type": "application/json; charset=utf-8"},
        )

    app = web.Application()
    app.router.add_post("/app/getAppAccessToken", token)
    app.router.add_get("/v2/users/user-1/info", get_profile)
    async with (
        TestServer(app) as server,
        Client("123", "secret", base_url=str(server.make_url("/"))) as bot,
    ):
        message = AstrBotMessage()
        message.type = MessageType.FRIEND_MESSAGE
        message.raw_message = None
        event = QQOfficialMessageEvent(
            "",
            message,
            PlatformMetadata(name="qq_official", description="test", id="qq-test"),
            "user-1",
            bot,
        )

        assert await event.get_user_info("user-1") == profile


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("user_openid", "response"),
    [
        ("", None),
        ("user-1", APIError("No friend relationship", status=403)),
        ("user-1", TimeoutError()),
        ("user-1", "invalid response"),
        ("user-1", "[]"),
        ("user-1", '{"message": "invalid response"}'),
        ("user-1", {}),
        ("user-1", {"message": "invalid response"}),
        ("user-1", None),
    ],
)
async def test_user_info_lookup_returns_none_when_unavailable(user_openid, response):
    request = AsyncMock()
    if isinstance(response, Exception):
        request.side_effect = response
    else:
        request.return_value = response
    message = AstrBotMessage()
    message.type = MessageType.FRIEND_MESSAGE
    message.raw_message = None
    event = QQOfficialMessageEvent(
        "",
        message,
        PlatformMetadata(name="qq_official", description="test", id="qq-test"),
        "user-1",
        SimpleNamespace(users=SimpleNamespace(get=request)),
    )

    assert await event.get_user_info(user_openid) is None
    assert request.await_count == int(bool(user_openid))
