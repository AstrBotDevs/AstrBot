import asyncio
import base64
import copy
import json
import wave
from pathlib import Path
from types import SimpleNamespace

import pytest
import pytest_asyncio
from aiohttp import web
from aiohttp.test_utils import TestServer

from astrbot.core.config.default import CONFIG_METADATA_2
from astrbot.core.provider.entities import ProviderType
from astrbot.core.provider.headers import DEFAULT_USER_AGENT
from astrbot.core.provider.manager import ProviderManager
from astrbot.core.provider.sources.openai_realtime_tts_api_source import (
    OpenAIRealtimeTTSError,
    ProviderOpenAIRealtimeTTSAPI,
)
from astrbot.core.provider.sources.openai_tts_api_source import ProviderOpenAITTSAPI

TEST_PCM_PART_1 = b"\x01\x00\x02\x00" * 12
TEST_PCM_PART_2 = b"\x03\x00\x04\x00" * 12
TEST_PCM_FULL = TEST_PCM_PART_1 + TEST_PCM_PART_2


@pytest_asyncio.fixture
async def provider_factory(tmp_path, monkeypatch):
    monkeypatch.setenv("ASTRBOT_ROOT", str(tmp_path))
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    monkeypatch.setenv("no_proxy", "127.0.0.1,localhost")
    providers: list[ProviderOpenAIRealtimeTTSAPI] = []

    def make_provider(overrides: dict | None = None) -> ProviderOpenAIRealtimeTTSAPI:
        config = {
            "id": "test-openai-realtime-tts",
            "type": "openai_realtime_tts_api",
            "provider": "openai",
            "provider_type": "text_to_speech",
            "enable": True,
            "api_key": "sk-test-secret",
            "api_base": "https://api.openai.com/v1",
            "model": "gpt-realtime-2.1-mini",
            "openai-realtime-tts-voice": "alloy",
            "timeout": "5",
            "proxy": "",
            "custom_headers": {},
        }
        config.update(overrides or {})
        provider = ProviderOpenAIRealtimeTTSAPI(config, {})
        providers.append(provider)
        return provider

    yield make_provider
    for provider in providers:
        await provider.terminate()


@pytest_asyncio.fixture
async def ws_server_factory():
    servers: list[TestServer] = []

    async def start_server(handler) -> str:
        app = web.Application()
        app.router.add_route("*", "/{path:.*}", handler)
        server = TestServer(app)
        await server.start_server()
        servers.append(server)
        return str(server.make_url("/v1")).rstrip("/")

    yield start_server
    for server in reversed(servers):
        await server.close()


def _temp_wavs(tmp_path: Path) -> list[Path]:
    return list((tmp_path / "data" / "temp").glob("openai_realtime_tts_api_*.wav"))


async def _handshake_and_collect_client_events(
    request: web.Request,
    *,
    session_updated_payload: dict | None = None,
) -> tuple[web.WebSocketResponse, list[dict]]:
    ws = web.WebSocketResponse()
    await ws.prepare(request)
    await ws.send_json({"type": "session.created", "session": {"type": "realtime"}})

    events: list[dict] = []
    update_event = json.loads(await ws.receive_str())
    events.append(update_event)
    await ws.send_json(
        session_updated_payload
        if session_updated_payload is not None
        else {
            "type": "session.updated",
            "session": {
                "type": "realtime",
                "audio": {
                    "output": {
                        "format": {"type": "audio/pcm", "rate": 24000},
                        "voice": update_event["session"]["audio"]["output"]["voice"],
                    }
                },
            },
        }
    )

    events.append(json.loads(await ws.receive_str()))
    events.append(json.loads(await ws.receive_str()))
    return ws, events


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("custom_headers", "expected_ua"),
    [
        ({}, DEFAULT_USER_AGENT),
        (
            {"user-agent": "custom-realtime/1.0", "X-Trace-Id": "trace-42"},
            "custom-realtime/1.0",
        ),
    ],
)
async def test_realtime_tts_synthesizes_wav_and_sends_ga_protocol(
    provider_factory,
    ws_server_factory,
    custom_headers,
    expected_ua,
):
    captured: dict = {}

    async def handle_ws(request: web.Request):
        captured["path"] = request.path
        captured["query"] = dict(request.query)
        captured["headers"] = request.headers
        ws, events = await _handshake_and_collect_client_events(request)
        captured["events"] = events
        await ws.send_json(
            {
                "type": "response.output_audio.delta",
                "delta": base64.b64encode(TEST_PCM_PART_1).decode("ascii"),
            }
        )
        await ws.send_json(
            {"type": "response.output_audio_transcript.delta", "delta": "Hello"}
        )
        await ws.send_json(
            {
                "type": "response.output_audio.delta",
                "delta": base64.b64encode(TEST_PCM_PART_2).decode("ascii"),
            }
        )
        await ws.send_json({"type": "response.output_audio.done"})
        await ws.send_json(
            {"type": "response.done", "response": {"status": "completed"}}
        )
        await ws.close()
        return ws

    api_base = await ws_server_factory(handle_ws)
    config_overrides = {
        "api_base": f"{api_base}/",
        "openai-realtime-tts-voice": "marin",
        "custom_headers": copy.deepcopy(custom_headers),
    }
    original_headers = copy.deepcopy(custom_headers)
    provider = provider_factory(config_overrides)

    output_path = Path(await provider.get_audio("Hello Realtime TTS"))

    assert custom_headers == original_headers
    assert captured["path"] == "/v1/realtime"
    assert captured["query"] == {"model": "gpt-realtime-2.1-mini"}
    assert captured["headers"]["Authorization"] == "Bearer sk-test-secret"
    assert captured["headers"].getall("User-Agent") == [expected_ua]
    assert "OpenAI-Beta" not in captured["headers"]
    if "X-Trace-Id" in custom_headers:
        assert captured["headers"]["X-Trace-Id"] == "trace-42"

    session_update, item_create, response_create = captured["events"]
    assert session_update["type"] == "session.update"
    assert session_update["session"]["type"] == "realtime"
    assert session_update["session"]["output_modalities"] == ["audio"]
    assert session_update["session"]["audio"] == {
        "output": {
            "format": {"type": "audio/pcm", "rate": 24000},
            "voice": "marin",
        }
    }
    assert "verbatim" in session_update["session"]["instructions"].lower()
    assert item_create == {
        "type": "conversation.item.create",
        "item": {
            "type": "message",
            "role": "user",
            "content": [{"type": "input_text", "text": "Hello Realtime TTS"}],
        },
    }
    assert response_create == {
        "type": "response.create",
        "response": {"output_modalities": ["audio"]},
    }

    with wave.open(str(output_path), "rb") as wav_file:
        assert wav_file.getnchannels() == 1
        assert wav_file.getsampwidth() == 2
        assert wav_file.getframerate() == 24000
        assert wav_file.readframes(wav_file.getnframes()) == TEST_PCM_FULL


@pytest.mark.asyncio
@pytest.mark.parametrize("text", ["", "   ", "\n\t"])
async def test_realtime_tts_rejects_blank_text_without_connecting(
    provider_factory, ws_server_factory, text
):
    connections = 0

    async def handle_ws(request: web.Request):
        nonlocal connections
        connections += 1
        return web.Response(status=500)

    api_base = await ws_server_factory(handle_ws)
    provider = provider_factory({"api_base": api_base})

    with pytest.raises(ValueError, match="must not be blank"):
        await provider.get_audio(text)
    assert connections == 0


@pytest.mark.asyncio
async def test_realtime_tts_handshake_http_error_raises_without_temp_file(
    provider_factory, ws_server_factory, tmp_path
):
    async def handle_ws(request: web.Request):
        return web.json_response({"error": "sk-test-secret unauthorized"}, status=401)

    api_base = await ws_server_factory(handle_ws)
    provider = provider_factory({"api_base": api_base})

    with pytest.raises(OpenAIRealtimeTTSError, match="HTTP 401") as exc_info:
        await provider.get_audio("hello")
    assert "sk-test-secret" not in str(exc_info.value)
    assert _temp_wavs(tmp_path) == []


@pytest.mark.asyncio
async def test_realtime_tts_session_error_redacts_api_key_and_writes_no_file(
    provider_factory, ws_server_factory, tmp_path
):
    async def handle_ws(request: web.Request):
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        await ws.send_json({"type": "session.created", "session": {"type": "realtime"}})
        await ws.receive_str()
        await ws.send_json(
            {
                "type": "error",
                "error": {
                    "type": "invalid_request_error",
                    "code": "invalid_voice",
                    "message": "Invalid voice for key sk-test-secret",
                },
            }
        )
        await ws.close()
        return ws

    api_base = await ws_server_factory(handle_ws)
    provider = provider_factory({"api_base": api_base})

    with pytest.raises(OpenAIRealtimeTTSError, match="invalid_voice") as exc_info:
        await provider.get_audio("hello")
    assert "sk-test-secret" not in str(exc_info.value)
    assert "[REDACTED]" in str(exc_info.value)
    assert _temp_wavs(tmp_path) == []


@pytest.mark.asyncio
async def test_realtime_tts_timeout_raises_without_partial_wav(
    provider_factory, ws_server_factory, tmp_path
):
    release_server = asyncio.Event()

    async def handle_ws(request: web.Request):
        ws, _ = await _handshake_and_collect_client_events(request)
        await ws.send_json(
            {
                "type": "response.output_audio.delta",
                "delta": base64.b64encode(TEST_PCM_PART_1).decode("ascii"),
            }
        )
        await release_server.wait()
        await ws.close()
        return ws

    api_base = await ws_server_factory(handle_ws)
    provider = provider_factory({"api_base": api_base, "timeout": "0.2"})

    try:
        with pytest.raises(OpenAIRealtimeTTSError, match="timed out"):
            await provider.get_audio("hello")
    finally:
        release_server.set()
    assert _temp_wavs(tmp_path) == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("scenario", "error_match"),
    [
        ("premature_close", "closed before audio completed"),
        ("incomplete_status", "status='incomplete'.*content_filter"),
        ("failed_status", "status='failed'.*server_error"),
        ("empty_audio", "without audio output"),
        ("odd_pcm_bytes", "incomplete PCM16 audio"),
        ("invalid_base64", "invalid base64"),
        ("unsupported_format", "unsupported output audio format"),
    ],
)
async def test_realtime_tts_rejects_incomplete_or_invalid_audio_without_partial_wav(
    provider_factory,
    ws_server_factory,
    tmp_path,
    scenario,
    error_match,
):
    async def handle_ws(request: web.Request):
        updated_payload = None
        if scenario == "unsupported_format":
            updated_payload = {
                "type": "session.updated",
                "session": {
                    "type": "realtime",
                    "audio": {"output": {"format": {"type": "audio/pcmu"}}},
                },
            }
        ws, _ = await _handshake_and_collect_client_events(
            request, session_updated_payload=updated_payload
        )
        if scenario == "premature_close":
            await ws.send_json(
                {
                    "type": "response.output_audio.delta",
                    "delta": base64.b64encode(TEST_PCM_PART_1).decode("ascii"),
                }
            )
            await ws.close()
        elif scenario == "incomplete_status":
            await ws.send_json(
                {
                    "type": "response.output_audio.delta",
                    "delta": base64.b64encode(TEST_PCM_PART_1).decode("ascii"),
                }
            )
            await ws.send_json(
                {
                    "type": "response.done",
                    "response": {
                        "status": "incomplete",
                        "status_details": {"reason": "content_filter"},
                    },
                }
            )
            await ws.close()
        elif scenario == "failed_status":
            await ws.send_json(
                {
                    "type": "response.done",
                    "response": {
                        "status": "failed",
                        "status_details": {
                            "error": {
                                "type": "server_error",
                                "message": "upstream failure",
                            }
                        },
                    },
                }
            )
            await ws.close()
        elif scenario == "empty_audio":
            await ws.send_json(
                {"type": "response.done", "response": {"status": "completed"}}
            )
            await ws.close()
        elif scenario == "odd_pcm_bytes":
            await ws.send_json(
                {
                    "type": "response.output_audio.delta",
                    "delta": base64.b64encode(b"\x01\x02\x03").decode("ascii"),
                }
            )
            await ws.send_json(
                {"type": "response.done", "response": {"status": "completed"}}
            )
            await ws.close()
        elif scenario == "invalid_base64":
            await ws.send_json(
                {"type": "response.output_audio.delta", "delta": "%%%not-base64%%%"}
            )
            await ws.close()
        return ws

    api_base = await ws_server_factory(handle_ws)
    provider = provider_factory({"api_base": api_base})

    with pytest.raises(OpenAIRealtimeTTSError, match=error_match):
        await provider.get_audio("hello")
    assert _temp_wavs(tmp_path) == []


@pytest.mark.asyncio
async def test_realtime_tts_concurrent_calls_produce_distinct_wav_files(
    provider_factory, ws_server_factory
):
    barrier = asyncio.Barrier(4)

    async def handle_ws(request: web.Request):
        ws, _ = await _handshake_and_collect_client_events(request)
        await asyncio.wait_for(barrier.wait(), timeout=5)
        await ws.send_json(
            {
                "type": "response.output_audio.delta",
                "delta": base64.b64encode(TEST_PCM_FULL).decode("ascii"),
            }
        )
        await ws.send_json(
            {"type": "response.done", "response": {"status": "completed"}}
        )
        await ws.close()
        return ws

    api_base = await ws_server_factory(handle_ws)
    provider = provider_factory({"api_base": api_base})

    paths = await asyncio.gather(
        *(provider.get_audio(f"message {idx}") for idx in range(4))
    )

    assert len(set(paths)) == 4
    for path in paths:
        with wave.open(path, "rb") as wav_file:
            assert wav_file.readframes(wav_file.getnframes()) == TEST_PCM_FULL


@pytest.mark.asyncio
async def test_realtime_tts_cancellation_propagates_and_leaves_no_temp_file(
    provider_factory, ws_server_factory, tmp_path
):
    streaming_started = asyncio.Event()

    async def handle_ws(request: web.Request):
        ws, _ = await _handshake_and_collect_client_events(request)
        await ws.send_json(
            {
                "type": "response.output_audio.delta",
                "delta": base64.b64encode(TEST_PCM_PART_1).decode("ascii"),
            }
        )
        streaming_started.set()
        async for _ in ws:
            pass
        return ws

    api_base = await ws_server_factory(handle_ws)
    provider = provider_factory({"api_base": api_base})

    task = asyncio.create_task(provider.get_audio("hello"))
    await asyncio.wait_for(streaming_started.wait(), timeout=2)
    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await task
    assert _temp_wavs(tmp_path) == []


@pytest.mark.asyncio
async def test_realtime_tts_manager_loads_template_and_keeps_legacy_speech_provider(
    monkeypatch,
):
    provider_metadata = CONFIG_METADATA_2["provider_group"]["metadata"]["provider"]
    realtime_template = provider_metadata["config_template"]["OpenAI Realtime TTS(API)"]
    legacy_template = provider_metadata["config_template"]["OpenAI TTS(API)"]

    assert realtime_template["type"] == "openai_realtime_tts_api"
    assert realtime_template["model"] == "gpt-realtime-2.1-mini"
    assert realtime_template["api_base"] == "https://api.openai.com/v1"
    assert realtime_template["openai-realtime-tts-voice"] == "alloy"
    assert legacy_template["type"] == "openai_tts_api"
    assert legacy_template["model"] == "tts-1"

    realtime_config = copy.deepcopy(realtime_template)
    realtime_config["enable"] = True
    realtime_config["api_key"] = "test-key"

    config = {
        "provider": [realtime_config],
        "provider_sources": [],
        "provider_settings": {},
        "provider_stt_settings": {},
        "provider_tts_settings": {
            "enable": True,
            "provider_id": "openai_realtime_tts",
        },
        "agent": {
            "runtime": "astrbot",
            "config": {"model": {"provider_id": ""}},
        },
    }
    acm = SimpleNamespace(confs={"default": config}, get_conf=lambda _umo=None: config)
    manager = ProviderManager(acm, None, SimpleNamespace(default_persona="default"))

    await manager.load_provider(copy.deepcopy(realtime_config))

    provider = manager.inst_map["openai_realtime_tts"]
    assert isinstance(provider, ProviderOpenAIRealtimeTTSAPI)
    assert manager.tts_provider_insts == [provider]
    assert (
        await manager.get_using_provider_async(ProviderType.TEXT_TO_SPEECH) is provider
    )
    await provider.terminate()

    warnings: list[tuple] = []
    monkeypatch.setattr(
        "astrbot.core.provider.sources.openai_tts_api_source.logger.warning",
        lambda *args, **kwargs: warnings.append(args),
    )

    official_legacy = ProviderOpenAITTSAPI(
        {
            "id": "legacy-official",
            "type": "openai_tts_api",
            "api_key": "test-key",
            "api_base": "",
            "model": "tts-1",
        },
        {},
    )
    gateway_legacy = ProviderOpenAITTSAPI(
        {
            "id": "legacy-gateway",
            "type": "openai_tts_api",
            "api_key": "test-key",
            "api_base": "https://gateway.example.com/v1",
            "model": "tts-1",
        },
        {},
    )
    try:
        assert len(warnings) == 1
        assert "2027-01-06" in str(warnings[0])
        assert "openai_realtime_tts_api" in str(warnings[0])
    finally:
        await official_legacy.terminate()
        await gateway_legacy.terminate()
