"""Test both adapter entry points with the same QQ gateway payload."""

import json
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from qqbot import Client

from astrbot.core.platform.sources.qqofficial_webhook.qo_webhook_server import (
    QQOfficialWebhook,
)


def sign(secret: str, timestamp: str, body: bytes) -> str:
    seed = (secret.encode() * 32)[:32]
    return (
        Ed25519PrivateKey.from_private_bytes(seed).sign(timestamp.encode() + body).hex()
    )


def signed_request(secret: str, payload: dict):
    body = json.dumps(payload).encode()
    timestamp = str(int(time.time()))
    return SimpleNamespace(
        get_data=AsyncMock(return_value=body),
        headers={
            "X-Signature-Timestamp": timestamp,
            "X-Signature-Ed25519": sign(secret, timestamp, body),
        },
    )


async def deliver(client: Client, payload: dict, *, webhook: bool) -> None:
    if webhook:
        response = await QQOfficialWebhook({}, client).handle_callback(
            signed_request("secret", payload)
        )
        assert response == {"op": 12, "d": 0}
    else:
        await client.dispatch(payload)
