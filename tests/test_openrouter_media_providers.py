import io
import wave
from pathlib import Path

import pytest
import pytest_asyncio
from aiohttp import web
from aiohttp.test_utils import TestServer

from astrbot.core.provider.sources.openrouter_common import (
    OPENROUTER_API_BASE,
    merge_openrouter_headers,
    normalize_openrouter_api_base,
)
from astrbot.core.provider.sources.openrouter_embedding_source import (
    OpenRouterEmbeddingProvider,
)
from astrbot.core.provider.sources.openrouter_stt_source import ProviderOpenRouterSTT
from astrbot.core.provider.sources.openrouter_tts_source import ProviderOpenRouterTTS


def _make_wav_bytes() -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(24000)
        wf.writeframes(b"\x01\x00" * 24)
    return buf.getvalue()


@pytest_asyncio.fixture
async def server_factory(monkeypatch):
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    monkeypatch.setenv("no_proxy", "127.0.0.1,localhost")
    servers: list[TestServer] = []

    async def start(handler, base_path="/api/v1"):
        app = web.Application()
        app.router.add_route("*", "/{path:.*}", handler)
        server = TestServer(app)
        await server.start_server()
        servers.append(server)
        return str(server.make_url(base_path)).rstrip("/")

    yield start
    for server in reversed(servers):
        await server.close()


def test_openrouter_api_base_normalization_and_headers():
    assert (
        normalize_openrouter_api_base("", "/audio/transcriptions")
        == OPENROUTER_API_BASE
    )
    assert (
        normalize_openrouter_api_base(
            "https://openrouter.ai/api/v1/audio/transcriptions/",
            "/audio/transcriptions",
        )
        == OPENROUTER_API_BASE
    )
    assert (
        normalize_openrouter_api_base(
            "https://openrouter.ai/api/v1/audio/speech",
            "/audio/speech",
        )
        == OPENROUTER_API_BASE
    )
    assert (
        normalize_openrouter_api_base(
            "https://openrouter.ai/api/v1/embeddings",
            "/embeddings",
        )
        == OPENROUTER_API_BASE
    )

    merged = merge_openrouter_headers(
        {"User-Agent": "astrbot/test", "http-referer": "https://custom.example"}
    )
    assert merged["http-referer"] == "https://custom.example"
    assert "HTTP-Referer" not in merged
    assert merged["X-OpenRouter-Title"] == "AstrBot"
    assert merged["X-OpenRouter-Categories"] == "general-chat,personal-agent"


@pytest.mark.asyncio
async def test_openrouter_stt_multipart_and_catalog_validation(
    tmp_path, monkeypatch, server_factory
):
    monkeypatch.setenv("ASTRBOT_ROOT", str(tmp_path))
    audio_path = tmp_path / "sample.wav"
    audio_bytes = _make_wav_bytes()
    audio_path.write_bytes(audio_bytes)

    seen_paths: list[str] = []
    seen_headers: list[dict[str, str]] = []

    async def handler(request: web.Request) -> web.Response:
        seen_paths.append(request.path)
        # Header name casing on the wire varies with the openai SDK version.
        seen_headers.append({k.lower(): v for k, v in request.headers.items()})
        if request.path == "/api/v1/audio/transcriptions/models":
            return web.json_response({"data": [{"id": "openai/whisper-large-v3"}]})
        if request.path == "/api/v1/audio/transcriptions":
            reader = await request.multipart()
            fields = {}
            while part := await reader.next():
                if part.name == "file":
                    assert part.filename == "audio.wav"
                fields[part.name] = await part.read()
            assert fields["model"] == b"openai/whisper-large-v3"
            assert fields["file"] == audio_bytes
            return web.json_response({"text": "hello openrouter"})
        return web.Response(status=404, text="not found")

    base_url = await server_factory(handler)
    provider = ProviderOpenRouterSTT(
        {
            "id": "or_stt",
            "type": "openrouter_stt",
            "api_key": "sk-or-test",
            "api_base": f"{base_url}/audio/transcriptions",
            "model": "openai/whisper-large-v3",
        },
        {},
    )
    try:
        text = await provider.get_text(str(audio_path))
        assert text == "hello openrouter"
        assert seen_paths == ["/api/v1/audio/transcriptions"]
        assert seen_headers[0]["x-openrouter-title"] == "AstrBot"

        provider.set_model("qwen/qwen3.8-omni-flash")
        with pytest.raises(ValueError, match="Chat Completion"):
            await provider.test()
    finally:
        await provider.terminate()


@pytest.mark.asyncio
async def test_openrouter_tts_auto_format_and_pcm_wav_wrap(
    tmp_path, monkeypatch, server_factory
):
    monkeypatch.setenv("ASTRBOT_ROOT", str(tmp_path))
    recorded_bodies: list[dict] = []

    async def handler(request: web.Request) -> web.Response:
        if (
            request.headers.get("Authorization") != "Bearer sk-or-test"
            or request.headers.get("X-Gateway-Key") != "test-gateway"
        ):
            return web.Response(status=401)
        if request.path == "/api/v1/audio/speech/models":
            return web.json_response(
                {
                    "data": [
                        {
                            "id": "bytedance-seed/seed-audio-1-0",
                            "output_modalities": [
                                {
                                    "type": "speech",
                                    "supported_parameters": {
                                        "response_format": {"values": ["mp3", "pcm"]}
                                    },
                                }
                            ],
                        },
                        {
                            "id": "google/gemini-2.5-flash-tts",
                            "output_modalities": [
                                {
                                    "type": "speech",
                                    "supported_parameters": {
                                        "response_format": {"values": ["pcm", "wav"]}
                                    },
                                }
                            ],
                        },
                        {
                            "id": "heygen/heygen-voice-1-turbo",
                            "output_modalities": [
                                {
                                    "type": "speech",
                                    "supported_parameters": {
                                        "response_format": {"values": ["pcm"]}
                                    },
                                }
                            ],
                        },
                    ]
                }
            )
        if request.path == "/api/v1/audio/speech":
            body = await request.json()
            recorded_bodies.append(body)
            fmt = body["response_format"]
            if fmt == "mp3":
                return web.Response(body=b"ID3mockmp3", content_type="audio/mpeg")
            if fmt == "wav":
                return web.Response(body=_make_wav_bytes(), content_type="audio/wav")
            if fmt == "pcm":
                return web.Response(body=b"\x01\x00" * 16, content_type="audio/pcm")
        return web.Response(status=404, text="not found")

    base_url = await server_factory(handler)

    mp3_provider = ProviderOpenRouterTTS(
        {
            "id": "or_tts_mp3",
            "type": "openrouter_tts",
            "api_key": "sk-or-test",
            "custom_headers": {"X-Gateway-Key": "test-gateway"},
            "api_base": f"{base_url}/audio/speech",
            "model": "bytedance-seed/seed-audio-1-0",
            "openrouter-tts-voice": "",
            "openrouter-tts-format": "auto",
            "openrouter-tts-speed": "1.25",
        },
        {},
    )
    wav_provider = ProviderOpenRouterTTS(
        {
            "id": "or_tts_wav",
            "type": "openrouter_tts",
            "api_key": "sk-or-test",
            "custom_headers": {"X-Gateway-Key": "test-gateway"},
            "api_base": base_url,
            "model": "google/gemini-2.5-flash-tts",
            "openrouter-tts-voice": "Zephyr",
            "openrouter-tts-format": "auto",
            "openrouter-tts-instructions": "cheerful",
        },
        {},
    )
    pcm_provider = ProviderOpenRouterTTS(
        {
            "id": "or_tts_pcm",
            "type": "openrouter_tts",
            "api_key": "sk-or-test",
            "custom_headers": {"X-Gateway-Key": "test-gateway"},
            "api_base": base_url,
            "model": "heygen/heygen-voice-1-turbo:free",
            "openrouter-tts-voice": "nadine",
            "openrouter-tts-format": "auto",
        },
        {},
    )
    try:
        mp3_path = Path(await mp3_provider.get_audio("hello"))
        wav_path = Path(await wav_provider.get_audio("hello"))
        pcm_wrapped_path = Path(await pcm_provider.get_audio("hello"))

        assert mp3_path.suffix == ".mp3"
        assert mp3_path.read_bytes() == b"ID3mockmp3"
        assert "voice" not in recorded_bodies[0]
        assert recorded_bodies[0]["speed"] == 1.25
        assert "instructions" not in recorded_bodies[0]

        assert wav_path.suffix == ".wav"
        assert recorded_bodies[1]["response_format"] == "wav"
        assert "speed" not in recorded_bodies[1]
        assert recorded_bodies[1]["instructions"] == "cheerful"

        assert pcm_wrapped_path.suffix == ".wav"
        assert recorded_bodies[2]["response_format"] == "pcm"
        assert recorded_bodies[2]["model"] == "heygen/heygen-voice-1-turbo:free"
        with wave.open(str(pcm_wrapped_path), "rb") as wf:
            assert (wf.getnchannels(), wf.getsampwidth(), wf.getframerate()) == (
                1,
                2,
                44100,
            )
            assert wf.readframes(wf.getnframes()) == b"\x01\x00" * 16
        await pcm_provider.test()
    finally:
        await mp3_provider.terminate()
        await wav_provider.terminate()
        await pcm_provider.terminate()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("content_type", "expected_rate"),
    [("audio/pcm", 24000), ("audio/pcm; rate=48000", 48000)],
)
async def test_openrouter_tts_streams_pcm_when_catalog_is_unavailable(
    tmp_path, monkeypatch, server_factory, content_type, expected_rate
):
    monkeypatch.setenv("ASTRBOT_ROOT", str(tmp_path))
    pcm = b"\x01\x00" * 96000

    async def handler(request):
        if request.method == "GET":
            return web.Response(status=404)
        assert (await request.json())["response_format"] == "pcm"
        return web.Response(body=pcm, headers={"Content-Type": content_type})

    provider = ProviderOpenRouterTTS(
        {
            "api_key": "test",
            "api_base": await server_factory(handler),
            "model": "google/gemini-2.5-flash-tts",
            "openrouter-tts-voice": "Zephyr",
        },
        {},
    )
    try:
        with wave.open(await provider.get_audio("hello"), "rb") as wav:
            assert wav.getframerate() == expected_rate
            assert wav.readframes(wav.getnframes()) == pcm
    finally:
        await provider.terminate()


@pytest.mark.asyncio
async def test_openrouter_embedding_dimensions_auto_and_test_mismatch(server_factory):
    sent_payloads: list[dict] = []

    async def handler(request: web.Request) -> web.Response:
        if request.path == "/router/embeddings/models":
            return web.json_response(
                {
                    "data": [
                        {"id": "openai/text-embedding-3-small"},
                        {"id": "google/gemini-embedding-001"},
                        {"id": "qwen/qwen3-embedding-8b"},
                        {"id": "openai/text-embedding-ada-002"},
                    ]
                }
            )
        if request.path == "/router/embeddings":
            body = await request.json()
            sent_payloads.append(body)
            return web.json_response(
                {
                    "object": "list",
                    "data": [
                        {
                            "object": "embedding",
                            "index": 0,
                            "embedding": [0.1, 0.2, 0.3],
                        }
                    ],
                }
            )
        return web.Response(status=404, text="not found")

    base_url = await server_factory(handler, "/router")

    for model_id, expects_dim in [
        ("openai/text-embedding-3-small", True),
        ("google/gemini-embedding-001", True),
        ("qwen/qwen3-embedding-8b", True),
        ("openai/text-embedding-ada-002", False),
    ]:
        provider = OpenRouterEmbeddingProvider(
            {
                "id": "or_emb",
                "type": "openrouter_embedding",
                "embedding_api_key": "sk-or-test",
                "embedding_api_base": f"{base_url}/embeddings",
                "embedding_model": model_id,
                "embedding_dimensions": 1536,
                "embedding_dimensions_mode": "auto",
            },
            {},
        )
        try:
            kwargs = provider._embedding_kwargs()
            assert kwargs == ({"dimensions": 1536} if expects_dim else {})
            if model_id == "openai/text-embedding-3-small":
                with pytest.raises(ValueError, match="does not match actual dimension"):
                    await provider.test()
        finally:
            await provider.terminate()

    assert sent_payloads[0]["dimensions"] == 1536


@pytest.mark.asyncio
async def test_openrouter_provider_reports_upstream_error(server_factory):
    async def handler(request):
        return web.json_response(
            {
                "error": {
                    "code": 400,
                    "message": "Invalid input",
                    "metadata": {"raw": "Input is empty"},
                }
            },
            status=400,
        )

    provider = OpenRouterEmbeddingProvider(
        {
            "embedding_api_key": "test",
            "embedding_api_base": await server_factory(handler),
        },
        {},
    )
    try:
        with pytest.raises(RuntimeError) as error:
            await provider.get_embedding("")
        assert (
            str(error.value)
            == "OpenRouter API error (HTTP 400): Invalid input - Input is empty"
        )
    finally:
        await provider.terminate()
