import asyncio
import base64
import copy
import json
import sys
import traceback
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
from astrbot.core.provider.register import provider_cls_map
from astrbot.core.provider.sources import openai_realtime_tts_api_source
from astrbot.core.provider.sources.openai_realtime_tts_api_source import (
    _VERBATIM_INSTRUCTIONS,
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
        # Split across an odd byte boundary to verify incremental PCM16 stitching.
        await ws.send_json(
            {
                "type": "response.output_audio.delta",
                "delta": base64.b64encode(TEST_PCM_PART_1[:-1]).decode("ascii"),
            }
        )
        await ws.send_json(
            {"type": "response.output_audio_transcript.delta", "delta": "Hello"}
        )
        await ws.send_json(
            {
                "type": "response.output_audio.delta",
                "delta": base64.b64encode(
                    TEST_PCM_PART_1[-1:] + TEST_PCM_PART_2
                ).decode("ascii"),
            }
        )
        await ws.send_json({"type": "response.output_audio.done"})
        await ws.send_json(
            {"type": "response.done", "response": {"status": "completed"}}
        )
        await ws.close()
        return ws

    api_base = await ws_server_factory(handle_ws)
    passed_headers = copy.deepcopy(custom_headers)
    config_overrides = {
        "api_base": f"{api_base}/realtime?api-version=2025-04-01&model=stale-model",
        "openai-realtime-tts-voice": "marin",
        "custom_headers": passed_headers,
    }
    provider = provider_factory(config_overrides)

    output_path = Path(await provider.get_audio("Hello Realtime TTS"))

    assert passed_headers == custom_headers
    assert captured["path"] == "/v1/realtime"
    assert captured["query"] == {
        "api-version": "2025-04-01",
        "model": "gpt-realtime-2.1-mini",
    }
    assert captured["headers"]["Authorization"] == "Bearer sk-test-secret"
    assert captured["headers"].getall("User-Agent") == [expected_ua]
    assert "OpenAI-Beta" not in captured["headers"]
    if "X-Trace-Id" in custom_headers:
        assert captured["headers"]["X-Trace-Id"] == "trace-42"

    session_update, item_create, response_create = captured["events"]
    assert session_update["type"] == "session.update"
    assert session_update["session"]["type"] == "realtime"
    assert session_update["session"]["output_modalities"] == ["audio"]
    assert session_update["session"]["instructions"] == _VERBATIM_INSTRUCTIONS
    assert session_update["session"]["audio"] == {
        "output": {
            "format": {"type": "audio/pcm", "rate": 24000},
            "voice": "marin",
        }
    }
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


@pytest.mark.parametrize(
    "insecure_base",
    [
        "http://api.openai.com/v1",
        "ws://gateway.example.com/v1/realtime",
        "http://192.168.1.10:8080/v1",
    ],
)
def test_realtime_tts_allows_plaintext_non_loopback_api_base_with_warning(
    provider_factory, monkeypatch, insecure_base
):
    warnings: list[tuple] = []
    monkeypatch.setattr(
        "astrbot.core.provider.sources.openai_realtime_tts_api_source.logger.warning",
        lambda *args, **kwargs: warnings.append(args),
    )
    provider = provider_factory({"api_base": insecure_base})
    assert provider._base_ws_url.startswith("ws://")
    assert len(warnings) == 1
    assert "plaintext ws://" in warnings[0][0]


@pytest.mark.parametrize(
    "loopback_base",
    [
        "http://127.0.0.1:8080/v1",
        "http://localhost:8080/v1",
        "ws://[::1]:8080/v1/realtime",
    ],
)
def test_realtime_tts_allows_loopback_plaintext_api_base(
    provider_factory, loopback_base
):
    provider = provider_factory({"api_base": loopback_base})
    assert provider._base_ws_url.startswith("ws://")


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
@pytest.mark.parametrize(
    ("event_kind", "server_payload"),
    [
        (
            "session_error",
            {
                "type": "error",
                "error": {
                    "type": "invalid_request_sk-test-secret",
                    "code": "bad_sk-test-secret",
                    "message": "Rejected key sk-test-secret",
                },
            },
        ),
        (
            "status_reason",
            {
                "type": "response.done",
                "response": {
                    "status": "incomplete",
                    "status_details": {"reason": "blocked_sk-test-secret"},
                },
            },
        ),
        ("close_reason", None),
    ],
)
async def test_realtime_tts_redacts_api_key_in_all_server_error_fields(
    provider_factory, ws_server_factory, tmp_path, event_kind, server_payload
):
    async def handle_ws(request: web.Request):
        if event_kind == "session_error":
            ws = web.WebSocketResponse()
            await ws.prepare(request)
            await ws.send_json(
                {"type": "session.created", "session": {"type": "realtime"}}
            )
            await ws.receive_str()
            await ws.send_json(server_payload)
            await ws.close()
            return ws
        ws, _ = await _handshake_and_collect_client_events(request)
        if event_kind == "close_reason":
            await ws.close(code=1008, message=b"Rejected key sk-test-secret")
            return ws
        await ws.send_json(server_payload)
        await ws.close()
        return ws

    api_base = await ws_server_factory(handle_ws)
    provider = provider_factory({"api_base": api_base})

    with pytest.raises(OpenAIRealtimeTTSError) as exc_info:
        await provider.get_audio("hello")
    assert "sk-test-secret" not in str(exc_info.value)
    assert "[REDACTED]" in str(exc_info.value)
    # Chained causes must not leak the secret into logged tracebacks either.
    assert "sk-test-secret" not in "".join(traceback.format_exception(exc_info.value))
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
        ("oversized_audio", "exceeded maximum size"),
    ],
)
async def test_realtime_tts_rejects_incomplete_or_invalid_audio_without_partial_wav(
    provider_factory,
    ws_server_factory,
    tmp_path,
    monkeypatch,
    scenario,
    error_match,
):
    if scenario == "oversized_audio":
        monkeypatch.setattr(openai_realtime_tts_api_source, "_MAX_AUDIO_BYTES", 32)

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
        elif scenario == "oversized_audio":
            await ws.send_json(
                {
                    "type": "response.output_audio.delta",
                    "delta": base64.b64encode(TEST_PCM_PART_1).decode("ascii"),
                }
            )
            await ws.close()
        return ws

    api_base = await ws_server_factory(handle_ws)
    provider = provider_factory({"api_base": api_base})

    with pytest.raises(OpenAIRealtimeTTSError, match=error_match):
        await provider.get_audio("hello")
    assert _temp_wavs(tmp_path) == []


@pytest.mark.asyncio
async def test_realtime_tts_temp_dir_mkdir_oserror_raises_provider_error(
    provider_factory, ws_server_factory, tmp_path, monkeypatch
):
    blocked_path = tmp_path / "blocked_temp_file"
    blocked_path.write_text("not a directory", encoding="utf-8")
    monkeypatch.setattr(
        openai_realtime_tts_api_source,
        "get_astrbot_temp_path",
        lambda: str(blocked_path),
    )

    async def handle_ws(request: web.Request):
        ws, _ = await _handshake_and_collect_client_events(request)
        await ws.send_json(
            {
                "type": "response.output_audio.delta",
                "delta": base64.b64encode(TEST_PCM_PART_1).decode("ascii"),
            }
        )
        await ws.close()
        return ws

    api_base = await ws_server_factory(handle_ws)
    provider = provider_factory({"api_base": api_base})

    with pytest.raises(OpenAIRealtimeTTSError, match="Failed to write"):
        await provider.get_audio("hello")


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
async def test_realtime_tts_terminate_during_handshake_stops_synthesis(
    provider_factory, ws_server_factory, tmp_path
):
    handshake_started = asyncio.Event()
    release_handshake = asyncio.Event()
    client_events: list[str] = []

    async def handle_ws(request: web.Request):
        handshake_started.set()
        await release_handshake.wait()
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        await ws.send_json({"type": "session.created", "session": {"type": "realtime"}})
        async for msg in ws:
            client_events.append(msg.data)
        return ws

    api_base = await ws_server_factory(handle_ws)
    provider = provider_factory({"api_base": api_base})

    task = asyncio.create_task(provider.get_audio("hello"))
    await asyncio.wait_for(handshake_started.wait(), timeout=2)
    await provider.terminate()
    release_handshake.set()

    with pytest.raises(OpenAIRealtimeTTSError, match="terminated"):
        await task
    assert client_events == []
    assert not provider._active_connections
    assert _temp_wavs(tmp_path) == []


@pytest.mark.asyncio
async def test_realtime_tts_manager_dynamic_import_terminate_and_legacy_warning(
    ws_server_factory, monkeypatch, tmp_path
):
    monkeypatch.setenv("ASTRBOT_ROOT", str(tmp_path))
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    monkeypatch.setenv("no_proxy", "127.0.0.1,localhost")

    provider_metadata = CONFIG_METADATA_2["provider_group"]["metadata"]["provider"]
    realtime_template = provider_metadata["config_template"]["OpenAI Realtime TTS(API)"]
    legacy_template = provider_metadata["config_template"]["OpenAI TTS(API)"]

    assert realtime_template["type"] == "openai_realtime_tts_api"
    assert realtime_template["model"] == "gpt-realtime-2.1-mini"
    assert realtime_template["api_base"] == "https://api.openai.com/v1"
    assert realtime_template["openai-realtime-tts-voice"] == "alloy"
    assert legacy_template["type"] == "openai_tts_api"
    assert legacy_template["model"] == "tts-1"

    streaming_started = asyncio.Event()

    async def handle_ws(request: web.Request):
        ws, _ = await _handshake_and_collect_client_events(request)
        streaming_started.set()
        async for _ in ws:
            pass
        return ws

    api_base = await ws_server_factory(handle_ws)
    realtime_config = copy.deepcopy(realtime_template)
    realtime_config["enable"] = True
    realtime_config["api_key"] = "test-key"
    realtime_config["api_base"] = api_base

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

    # Remove pre-registered entry and module so load_provider must use dynamic_import_provider.
    module_name = "astrbot.core.provider.sources.openai_realtime_tts_api_source"
    saved_meta = provider_cls_map.pop("openai_realtime_tts_api", None)
    saved_module = sys.modules.pop(module_name, None)
    try:
        assert "openai_realtime_tts_api" not in provider_cls_map
        await manager.load_provider(copy.deepcopy(realtime_config))

        provider = manager.inst_map["openai_realtime_tts"]
        assert "openai_realtime_tts_api" in provider_cls_map
        assert type(provider).__name__ == "ProviderOpenAIRealtimeTTSAPI"
        assert manager.tts_provider_insts == [provider]
        assert (
            await manager.get_using_provider_async(ProviderType.TEXT_TO_SPEECH)
            is provider
        )

        # Verify ProviderManager.terminate() closes active Realtime TTS WebSockets.
        in_flight = asyncio.create_task(provider.get_audio("hello"))
        await asyncio.wait_for(streaming_started.wait(), timeout=2)
        await manager.terminate()
        with pytest.raises(Exception, match="closed before audio completed"):
            await in_flight
        assert not provider._active_connections
    finally:
        if saved_module is not None:
            sys.modules[module_name] = saved_module
        if saved_meta is not None:
            provider_cls_map["openai_realtime_tts_api"] = saved_meta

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
    try:
        assert len(warnings) == 1
        assert "2027-01-06" in str(warnings[0])
        assert "openai_realtime_tts_api" in str(warnings[0])
    finally:
        await official_legacy.terminate()

    warnings.clear()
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
        assert warnings == []
    finally:
        await gateway_legacy.terminate()
