import json
from unittest.mock import Mock

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from qqbot import Client, verify_signature
from qqofficial_helpers import sign, signed_request

from astrbot.core.platform.sources.qqofficial_webhook.qo_webhook_server import (
    QQOfficialWebhook,
)


class FakeRequest:
    def __init__(self, body: bytes, headers: dict[str, str] | None = None) -> None:
        self._body = body
        self.headers = headers or {}

    async def get_data(self) -> bytes:
        return self._body


def test_qq_webhook_signature_verification_accepts_valid_signature():
    secret = "test-secret"
    timestamp = "1710000000"
    body = b'{"op":12,"d":0}'
    signature = sign(secret, timestamp, body)

    assert verify_signature(secret, timestamp, signature, body)


def test_qq_webhook_signature_verification_rejects_tampered_body():
    secret = "test-secret"
    timestamp = "1710000000"
    body = b'{"op":12,"d":0}'
    signature = sign(secret, timestamp, body)

    assert not verify_signature(
        secret,
        timestamp,
        signature,
        b'{"op":12,"d":1}',
    )


@pytest.mark.asyncio
async def test_qq_webhook_callback_rejects_missing_signature():
    webhook = QQOfficialWebhook({}, Client("123", "test-secret"))

    result = await webhook.handle_callback(FakeRequest(b'{"op":12,"d":0}'))

    assert result == ({"error": "Invalid signature"}, 401)


@pytest.mark.asyncio
async def test_qq_webhook_callback_accepts_unsigned_validation():
    secret = "test-secret"
    event_ts = "1710000000"
    plain_token = "plain-token"
    body = json.dumps(
        {"op": 13, "d": {"event_ts": event_ts, "plain_token": plain_token}},
        separators=(",", ":"),
    ).encode("utf-8")
    webhook = QQOfficialWebhook({}, Client("123", secret))

    result = await webhook.handle_callback(FakeRequest(body))

    assert result == {
        "plain_token": plain_token,
        "signature": sign(secret, event_ts, plain_token.encode()),
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "payload",
    [
        None,
        "not-a-dict",
        {},
        {"event_ts": 1710000000, "plain_token": "plain-token"},
        {"event_ts": "1710000000", "plain_token": '{"op":0,"t":"C2C_MESSAGE_CREATE"}'},
        {"event_ts": '1710000000{"op":0}', "plain_token": "plain-token"},
        {"event_ts": "1710000000\n", "plain_token": "plain-token"},
        {"event_ts": "1710000000", "plain_token": "plain-token\n"},
        {"event_ts": "1710000000", "plain_token": "a" * 129},
        {"event_ts": "1" * 17, "plain_token": "plain-token"},
    ],
)
async def test_qq_webhook_validation_rejects_invalid_payloads(monkeypatch, payload):
    key = Mock()
    monkeypatch.setattr(Ed25519PrivateKey, "from_private_bytes", Mock(return_value=key))
    webhook = QQOfficialWebhook({}, Client("123", "test-secret"))
    body = json.dumps({"op": 13, "d": payload}, separators=(",", ":")).encode("utf-8")

    result = await webhook.handle_callback(FakeRequest(body))

    key.sign.assert_not_called()
    assert result == ({"error": "Invalid validation payload"}, 400)


@pytest.mark.asyncio
async def test_qq_webhook_callback_delivers_unknown_event_once_without_login():
    payload = {
        "op": 0,
        "t": "UNKNOWN_EVENT",
        "id": "event-id",
        "d": {"id": "message-id"},
    }
    async with Client("123", "test-secret") as client:
        received = []
        webhook = QQOfficialWebhook({}, client)

        @client.on("*")
        async def handle(event):
            assert event.client is client
            received.append(event.raw)

        for _ in range(2):
            result = await webhook.handle_callback(
                signed_request("test-secret", payload)
            )
            assert result == {"op": 12, "d": 0}
        assert received == [payload]


@pytest.mark.asyncio
async def test_standalone_webhook_to_astrbot_queue_preserves_raw_body_and_dedup():
    import asyncio

    import httpx

    from astrbot.core.platform.sources.qqofficial_webhook.qo_webhook_adapter import (
        QQOfficialWebhookPlatformAdapter,
    )

    queue = asyncio.Queue()
    config = {"id": "qq-test", "appid": "123", "secret": "test-secret"}
    platform = QQOfficialWebhookPlatformAdapter(config, {}, queue)
    webhook = QQOfficialWebhook(config, platform.client)
    payload = {
        "op": 0,
        "id": "event",
        "t": "C2C_MESSAGE_CREATE",
        "d": {
            "id": "message",
            "content": "你好",
            "author": {"user_openid": "user"},
            "message_scene": {"ext": ["msg_idx=REFIDX_1"]},
        },
    }
    request = signed_request(config["secret"], payload)
    body = await request.get_data()
    async with (
        platform.client,
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=webhook.server.app),
            base_url="http://test",
        ) as client,
    ):
        path = "/astrbot-qo-webhook/callback"
        invalid = await client.post(path, content=body + b" ", headers=request.headers)
        assert invalid.status_code == 401
        assert queue.empty()
        for _ in range(2):
            response = await client.post(path, content=body, headers=request.headers)
            assert response.status_code == 200 and response.json() == {"op": 12, "d": 0}
        assert queue.qsize() == 1
        event = queue.get_nowait()
        assert event.message_str == "你好"
        assert event.get_sender_id() == "user"
        assert event.bot is platform.client
        assert event.message_obj.raw_message.reference_id == "REFIDX_1"
