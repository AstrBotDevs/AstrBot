import pytest
from websockets.exceptions import InvalidProxy, InvalidURI

from astrbot.core.platform.sources.misskey import misskey_api
from astrbot.core.provider.sources import volcengine_tts


@pytest.mark.asyncio
async def test_volcengine_tts_debug_logs_omit_headers_and_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    secret_key = "volc-secret-token-123"
    messages: list[str] = []
    monkeypatch.setattr(volcengine_tts.logger, "debug", messages.append)

    def _stop_before_network(*args: object, **kwargs: object) -> None:
        raise RuntimeError("stop-before-network")

    monkeypatch.setattr(volcengine_tts.aiohttp, "ClientSession", _stop_before_network)

    provider = volcengine_tts.ProviderVolcengineTTS(
        {"api_key": secret_key, "appid": "app-1"}, {}
    )
    with pytest.raises(Exception, match="stop-before-network"):
        await provider.get_audio("hello")

    assert messages
    assert all(secret_key not in msg for msg in messages)


@pytest.mark.asyncio
async def test_misskey_ws_error_logs_redact_access_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    token = "misskey-secret-token-456"
    messages: list[str] = []
    monkeypatch.setattr(misskey_api.logger, "error", messages.append)

    async def _fail_invalid_uri(uri: str, *args: object, **kwargs: object) -> None:
        raise InvalidURI(uri, "bad uri")

    monkeypatch.setattr(misskey_api.websockets, "connect", _fail_invalid_uri)

    client = misskey_api.StreamingClient("https://misskey.example", token)
    result = await client.connect()

    assert result is False
    assert len(messages) == 1
    assert "bad uri" in messages[0]
    assert "[REDACTED]" in messages[0]
    assert token not in messages[0]

    messages.clear()

    async def _fail_invalid_proxy(*args: object, **kwargs: object) -> None:
        raise InvalidProxy(
            "http://alice:secret@proxy.example:8080/bad",
            "path is meaningless",
        )

    monkeypatch.setattr(misskey_api.websockets, "connect", _fail_invalid_proxy)

    result = await client.connect()

    assert result is False
    assert len(messages) == 1
    assert "InvalidProxy" in messages[0]
    assert "path is meaningless" in messages[0]
    for sensitive in ("alice", "secret", "proxy.example", "8080"):
        assert sensitive not in messages[0]
