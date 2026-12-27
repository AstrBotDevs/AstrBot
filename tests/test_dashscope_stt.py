import base64
import json
import wave
from functools import partial
from pathlib import Path

import httpx
import pytest

from astrbot.core.provider.sources.dashscope_stt import ProviderDashScopeSTT

SAMPLE = Path(__file__).resolve().parents[1] / "samples" / "stt_health_check.wav"


@pytest.fixture
def provider_factory(monkeypatch):
    def make(handler):
        monkeypatch.setattr(
            httpx,
            "AsyncClient",
            partial(httpx.AsyncClient, transport=httpx.MockTransport(handler)),
        )
        return ProviderDashScopeSTT(
            {
                "api_key": "test-key",
                "api_base": "https://workspace.example/compatible-mode/v1/",
                "custom_headers": {"X-Route": "test", "authorization": "wrong"},
            },
            {},
        )

    return make


@pytest.mark.asyncio
async def test_dashscope_stt_sends_inline_audio_to_chat_completions(provider_factory):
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

    assert await provider_factory(transcribe).get_text(str(SAMPLE)) == "你好"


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
    provider_factory, status, body, error
):
    stt = provider_factory(lambda _: httpx.Response(status, json=body))
    with pytest.raises(RuntimeError, match=error) as exc:
        await stt.get_text(str(SAMPLE))
    assert "private response" not in str(exc.value)
    assert "test-key" not in str(exc.value)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("rate", "payload_bytes", "limit"),
    [
        # Including the 44-byte WAV header, Base64 alone fits exactly.
        # Adding the data URL prefix must put this over the limit.
        (16000, 10 * 1024 * 1024 * 3 // 4 - 44, "10 MB"),
        (8000, 8000 * 2 * 301, "5 minutes"),
    ],
)
async def test_dashscope_stt_checks_encoded_size_and_duration_before_upload(
    provider_factory, tmp_path, rate, payload_bytes, limit
):
    path = tmp_path / "long.wav"
    with wave.open(str(path), "wb") as audio:
        audio.setnchannels(1)
        audio.setsampwidth(2)
        audio.setframerate(rate)
        audio.writeframes(bytes(payload_bytes))

    stt = provider_factory(lambda _: pytest.fail("over-limit audio must not be sent"))
    with pytest.raises(ValueError, match=limit):
        await stt.get_text(str(path))
    assert path.is_file()
