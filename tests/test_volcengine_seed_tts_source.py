import asyncio
import base64
import copy
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
import pytest_asyncio
from aiohttp import web
from aiohttp.test_utils import TestServer

import astrbot.core.provider.register as provider_register
from astrbot.core.config.default import CONFIG_METADATA_2
from astrbot.core.provider.entities import ProviderType
from astrbot.core.provider.manager import ProviderManager
from astrbot.core.provider.sources.volcengine_seed_tts_source import (
    DEFAULT_MODEL,
    DEFAULT_VOICE_ID,
    FINAL_CLOSED_REASON,
    ProviderVolcengineSeedTTS,
    VolcengineSeedTTSError,
)
from astrbot.core.provider.sources.volcengine_tts import ProviderVolcengineTTS


@pytest_asyncio.fixture
async def provider_factory(tmp_path, monkeypatch):
    monkeypatch.setenv("ASTRBOT_ROOT", str(tmp_path))
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    monkeypatch.setenv("no_proxy", "127.0.0.1,localhost")
    providers = []

    def make_provider(overrides=None):
        config = copy.deepcopy(
            CONFIG_METADATA_2["provider_group"]["metadata"]["provider"][
                "config_template"
            ]["火山引擎 Seed TTS 3.0"]
        )
        config["enable"] = True
        config["api_key"] = "secret-seed-key"
        config.update(overrides or {})
        provider = ProviderVolcengineSeedTTS(config, {})
        providers.append(provider)
        return provider

    yield make_provider
    for provider in providers:
        await provider.terminate()


@pytest_asyncio.fixture
async def tts_server_factory():
    servers = []

    async def start_server(handler):
        app = web.Application()
        app.router.add_route("*", "/{path:.*}", handler)
        server = TestServer(app)
        await server.start_server()
        servers.append(server)
        return str(server.make_url("")).rstrip("/")

    yield start_server
    for server in reversed(servers):
        await server.close()


def _temp_files(tmp_path: Path) -> list[Path]:
    return list((tmp_path / "data" / "temp").glob("volcengine_seed_tts_*.mp3"))


@pytest.mark.asyncio
async def test_volcengine_seed_tts_jsonl_streaming_success(
    provider_factory, tts_server_factory
):
    captured = {}
    release_server = asyncio.Event()

    async def handle_tts(request: web.Request):
        captured["method"] = request.method
        captured["path"] = request.path
        captured["headers"] = dict(request.headers)
        captured["body"] = await request.json()

        response = web.StreamResponse(
            status=200,
            headers={"Content-Type": "text/plain; charset=utf-8"},
        )
        await response.prepare(request)
        lines = [
            json.dumps({"event": "ready", "session_id": "sess-1"}),
            json.dumps(
                {"event": "audio", "audio": base64.b64encode(b"ID3part1").decode()}
            ),
            json.dumps(
                {"event": "audio", "audio": base64.b64encode(b"part2").decode()}
            ),
            json.dumps(
                {
                    "event": "final",
                    "is_final": True,
                    "reason": FINAL_CLOSED_REASON,
                }
            ),
        ]
        payload = ("\n".join(lines) + "\n").encode("utf-8")
        # Split across a JSON line boundary to verify line reassembly.
        split_at = len(lines[0]) + 15
        await response.write(payload[:split_at])
        await response.write(payload[split_at:])
        # Keep the response open after final to confirm get_audio() stops reading on final.
        await release_server.wait()
        return response

    api_base = await tts_server_factory(handle_tts)
    provider = provider_factory({"api_base": api_base})

    try:
        output_path = await asyncio.wait_for(
            provider.get_audio("[happy] 你好，欢迎体验 Seed TTS 3.0！"),
            timeout=2,
        )
    finally:
        release_server.set()

    assert captured["method"] == "POST"
    assert captured["path"] == f"/api/v3/text-to-speech/{DEFAULT_VOICE_ID}/streaming"
    assert captured["headers"]["X-Api-Key"] == "secret-seed-key"
    assert captured["headers"]["Content-Type"] == "application/json"
    assert captured["headers"].get("X-Request-Id")
    assert captured["body"] == {
        "text": "[happy] 你好，欢迎体验 Seed TTS 3.0！",
        "model_id": DEFAULT_MODEL,
        "language_code": "auto",
        "output_format": {
            "format": "mp3",
            "sample_rate": 24000,
            "bit_rate": 64000,
        },
        "voice_settings": {
            "speed": 1.0,
            "volume": 1.0,
            "pitch": 0,
        },
        "enable_subtitle": False,
        "enable_markdown_filter": False,
    }
    assert Path(output_path).read_bytes() == b"ID3part1part2"


@pytest.mark.asyncio
async def test_volcengine_seed_tts_voice_encoding_and_options(
    provider_factory, tts_server_factory
):
    captured = {}

    async def handle_tts(request: web.Request):
        captured["raw_path"] = request.raw_path
        captured["body"] = await request.json()
        lines = [
            json.dumps({"event": "ready", "session_id": "sess-2"}),
            json.dumps(
                {"event": "audio", "audio": base64.b64encode(b"audio").decode()}
            ),
            json.dumps(
                {
                    "event": "final",
                    "is_final": True,
                    "reason": FINAL_CLOSED_REASON,
                }
            ),
        ]
        return web.Response(
            text="\n".join(lines) + "\n",
            content_type="text/plain",
        )

    api_base = await tts_server_factory(handle_tts)
    provider = provider_factory(
        {
            "api_base": f"{api_base}/",
            "model": "dola-seed-tts-3.0",
            "volcengine_seed_tts_voice_id": "voice/with space",
            "volcengine_seed_tts_language_code": "zh-CN-x-sichuan",
            "volcengine_seed_tts_speed": 1.25,
            "volcengine_seed_tts_volume": 0.8,
            "volcengine_seed_tts_pitch": -3,
            "volcengine_seed_tts_instruction": "温柔自然",
            "volcengine_seed_tts_enable_markdown_filter": True,
        }
    )

    await provider.get_audio("**Hello**")

    assert (
        captured["raw_path"] == "/api/v3/text-to-speech/voice%2Fwith%20space/streaming"
    )
    assert captured["body"]["model_id"] == "dola-seed-tts-3.0"
    assert captured["body"]["language_code"] == "zh-CN-x-sichuan"
    assert captured["body"]["enable_markdown_filter"] is True
    assert captured["body"]["voice_settings"] == {
        "speed": 1.25,
        "volume": 0.8,
        "pitch": -3,
        "instructions": ["温柔自然"],
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status", "error_type", "error_code"),
    [
        (401, "authentication_error", "invalid_api_key"),
        (200, "validation_error", "invalid_parameters"),
    ],
)
async def test_volcengine_seed_tts_error_responses_cleanup(
    provider_factory, tts_server_factory, tmp_path, status, error_type, error_code
):
    async def handle_tts(request: web.Request):
        error_payload = {
            "event": "error",
            "error": {
                "type": error_type,
                "code": error_code,
                "message": "upstream failure",
                "param": None,
                "request_id": "req-err-123",
            },
        }
        if status != 200:
            return web.json_response(error_payload, status=status)
        lines = [
            json.dumps({"event": "ready", "session_id": "sess-err"}),
            json.dumps(
                {"event": "audio", "audio": base64.b64encode(b"partial").decode()}
            ),
            json.dumps(error_payload),
        ]
        return web.Response(
            text="\n".join(lines) + "\n",
            content_type="text/plain",
        )

    api_base = await tts_server_factory(handle_tts)
    provider = provider_factory({"api_base": api_base})

    with pytest.raises(VolcengineSeedTTSError) as exc_info:
        await provider.get_audio("hello")

    msg = str(exc_info.value)
    assert "req-err-123" in msg
    assert "secret-seed-key" not in msg
    assert _temp_files(tmp_path) == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "lines",
    [
        [
            json.dumps({"event": "ready", "session_id": "sess-eof"}),
            json.dumps(
                {"event": "audio", "audio": base64.b64encode(b"partial").decode()}
            ),
        ],
        [
            json.dumps({"event": "ready", "session_id": "sess-empty"}),
            json.dumps(
                {
                    "event": "final",
                    "is_final": True,
                    "reason": FINAL_CLOSED_REASON,
                }
            ),
        ],
    ],
)
async def test_volcengine_seed_tts_incomplete_stream_cleanup(
    provider_factory, tts_server_factory, tmp_path, lines
):
    async def handle_tts(request: web.Request):
        return web.Response(
            text="\n".join(lines) + "\n",
            content_type="text/plain",
        )

    api_base = await tts_server_factory(handle_tts)
    provider = provider_factory({"api_base": api_base})

    with pytest.raises(VolcengineSeedTTSError, match="ended before completion"):
        await provider.get_audio("hello")

    assert _temp_files(tmp_path) == []


@pytest.mark.asyncio
async def test_volcengine_seed_tts_manager_loads_without_affecting_v1(monkeypatch):
    provider_metadata = CONFIG_METADATA_2["provider_group"]["metadata"]["provider"]
    templates = provider_metadata["config_template"]

    seed_template = copy.deepcopy(templates["火山引擎 Seed TTS 3.0"])
    v1_template = copy.deepcopy(templates["火山引擎_TTS(API)"])
    assert v1_template["type"] == "volcengine_tts"
    assert seed_template["type"] == "volcengine_seed_tts"

    monkeypatch.delitem(
        provider_register.provider_cls_map, "volcengine_seed_tts", raising=False
    )
    monkeypatch.setattr(
        provider_register,
        "provider_registry",
        [
            pm
            for pm in provider_register.provider_registry
            if pm.type != "volcengine_seed_tts"
        ],
    )
    monkeypatch.delitem(
        sys.modules,
        "astrbot.core.provider.sources.volcengine_seed_tts_source",
        raising=False,
    )
    assert "volcengine_seed_tts" not in provider_register.provider_cls_map

    seed_template["enable"] = True
    seed_template["api_key"] = "seed-key"
    v1_template["enable"] = True
    v1_template["api_key"] = "v1-key"

    config = {
        "provider": [v1_template, seed_template],
        "provider_sources": [],
        "provider_settings": {},
        "provider_stt_settings": {},
        "provider_tts_settings": {
            "enable": True,
            "provider_id": "volcengine_seed_tts",
        },
        "agent": {
            "runtime": "astrbot",
            "config": {"model": {"provider_id": ""}},
        },
    }
    acm = SimpleNamespace(confs={"default": config}, get_conf=lambda _umo=None: config)
    manager = ProviderManager(acm, None, SimpleNamespace(default_persona="default"))

    await manager.load_provider(v1_template)
    await manager.load_provider(seed_template)

    assert "volcengine_seed_tts" in provider_register.provider_cls_map
    v1_provider = manager.inst_map["volcengine_tts"]
    seed_provider = manager.inst_map["volcengine_seed_tts"]
    assert isinstance(v1_provider, ProviderVolcengineTTS)
    assert isinstance(
        seed_provider,
        provider_register.provider_cls_map["volcengine_seed_tts"].cls_type,
    )
    assert type(seed_provider).__name__ == "ProviderVolcengineSeedTTS"
    assert (
        await manager.get_using_provider_async(ProviderType.TEXT_TO_SPEECH)
        is seed_provider
    )
    await seed_provider.terminate()
