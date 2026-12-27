import base64
import json
import wave
from pathlib import Path

import httpx
import pytest
import pytest_asyncio

from astrbot.core.provider.sources.dashscope_stt import ProviderDashScopeSTT

SAMPLE = Path(__file__).resolve().parents[1] / "samples" / "stt_health_check.wav"


@pytest_asyncio.fixture
async def provider():
    instance = ProviderDashScopeSTT(
        {
            "api_key": "test-key",
            "api_base": "https://workspace.example/compatible-mode/v1/",
            "custom_headers": {"X-Route": "test", "authorization": "wrong"},
        },
        {},
    )
    try:
        yield instance
    finally:
        await instance.terminate()


@pytest.mark.asyncio
async def test_dashscope_stt_sends_inline_audio_to_chat_completions(provider):
    def transcribe(request: httpx.Request):
        assert request.method == "POST"
        assert (
            request.url
            == "https://workspace.example/compatible-mode/v1/chat/completions"
        )
        assert request.headers["Authorization"] == "Bearer test-key"
        assert request.headers["X-Route"] == "test"
        body = json.loads(request.content)
        assert body["model"] == "qwen3-asr-flash"
        (message,) = body["messages"]
        assert message["role"] == "user"
        (part,) = message["content"]
        assert part["type"] == "input_audio"
        prefix, encoded = part["input_audio"]["data"].split(",", 1)
        assert prefix == "data:audio/wav;base64"
        assert base64.b64decode(encoded, validate=True) == SAMPLE.read_bytes()
        return httpx.Response(
            200, json={"choices": [{"message": {"content": "  你好\n"}}]}
        )

    await provider.client.aclose()
    provider.client = httpx.AsyncClient(
        transport=httpx.MockTransport(transcribe), headers=provider.client.headers
    )
    assert await provider.get_text(str(SAMPLE)) == "你好"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status", "body", "error"),
    [
        (401, {"error": "private response"}, "HTTP 401"),
        (200, {"choices": []}, "Invalid DashScope STT response"),
        (200, {"choices": [{"message": {"content": None}}]}, "Expected text"),
    ],
)
async def test_dashscope_stt_rejects_errors_without_echoing_audio_or_keys(
    provider, status, body, error
):
    await provider.client.aclose()
    provider.client = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _: httpx.Response(status, json=body))
    )
    with pytest.raises(RuntimeError, match=error) as exc:
        await provider.get_text(str(SAMPLE))
    assert "private response" not in str(exc.value)
    assert "test-key" not in str(exc.value)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("rate", "seconds", "limit"), [(16000, 250, "10 MB"), (8000, 301, "5 minutes")]
)
async def test_dashscope_stt_checks_encoded_size_and_duration_before_upload(
    provider, tmp_path, rate, seconds, limit
):
    path = tmp_path / "long.wav"
    with wave.open(str(path), "wb") as audio:
        audio.setnchannels(1)
        audio.setsampwidth(2)
        audio.setframerate(rate)
        audio.writeframes(bytes(rate * 2 * seconds))

    with pytest.raises(ValueError, match=limit):
        await provider.get_text(str(path))
    assert path.is_file()
