from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from astrbot.core.provider.sources.whisper_api_source import ProviderOpenAIWhisperAPI


def _make_provider() -> ProviderOpenAIWhisperAPI:
    provider = ProviderOpenAIWhisperAPI(
        provider_config={
            "id": "test-whisper-api",
            "type": "openai_whisper_api",
            "model": "gpt-transcribe",
            "api_key": "test-key",
        },
        provider_settings={},
    )
    provider.client = SimpleNamespace(
        audio=SimpleNamespace(
            transcriptions=SimpleNamespace(
                create=AsyncMock(return_value=SimpleNamespace(text="transcribed text"))
            )
        ),
        close=AsyncMock(),
    )
    return provider


@pytest.mark.asyncio
async def test_get_text_converts_opus_files_to_wav_before_transcription(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    provider = _make_provider()
    opus_path = tmp_path / "voice.opus"
    opus_path.write_bytes(b"fake opus data")

    conversions: list[tuple[str, str]] = []

    async def fake_convert_audio_to_wav(
        audio_path: str, output_path: str | None = None
    ):
        if output_path is None:
            output_path = str(tmp_path / "converted.wav")
        conversions.append((audio_path, output_path))
        Path(output_path).write_bytes(b"fake wav data")
        return output_path

    monkeypatch.setattr(
        "astrbot.core.utils.media_utils.get_astrbot_temp_path",
        lambda: str(tmp_path),
    )
    monkeypatch.setattr(
        "astrbot.core.utils.media_utils.convert_audio_to_wav",
        fake_convert_audio_to_wav,
    )

    try:
        result = await provider.get_text(str(opus_path))

        assert result == "transcribed text"
        assert conversions and conversions[0][0] == str(opus_path)
        converted_path = Path(conversions[0][1])
        assert converted_path.suffix == ".wav"
        assert not converted_path.exists()

        create_mock = provider.client.audio.transcriptions.create
        create_mock.assert_awaited_once()
        file_arg = create_mock.await_args.kwargs["file"]
        assert file_arg[0] == "audio.wav"
        assert file_arg[1].name.endswith(".wav")
        file_arg[1].close()
    finally:
        await provider.terminate()


@pytest.mark.parametrize(
    ("api_base", "timeout", "expected_base", "expected_timeout"),
    [
        ("", "45", None, 45.0),
        ("https://api.openai.com/v1", None, "https://api.openai.com/v1", 60),
        ("", None, None, 60),
    ],
)
def test_provider_wires_proxy_base_fallback_and_timeout(
    monkeypatch: pytest.MonkeyPatch,
    api_base: str,
    timeout: str | None,
    expected_base: str | None,
    expected_timeout: float | int,
) -> None:
    """The SDK gets the proxy client, a usable base URL and a bounded timeout."""
    import astrbot.core.provider.sources.whisper_api_source as whisper_module

    captured: dict = {}
    proxy_client = object()
    proxy_calls: list[tuple[str, str | None, bool]] = []

    class _FakeOpenAI:
        def __init__(self, **kwargs):
            captured.update(kwargs)

    def _fake_create_proxy_client(
        label, proxy=None, *, follow_redirects=False, **kwargs
    ):
        proxy_calls.append((label, proxy, follow_redirects))
        return proxy_client

    monkeypatch.setattr(whisper_module, "AsyncOpenAI", _FakeOpenAI)
    monkeypatch.setattr(
        whisper_module,
        "create_proxy_client",
        _fake_create_proxy_client,
    )

    config = {
        "id": "test-whisper-api",
        "type": "openai_whisper_api",
        "model": "gpt-transcribe",
        "api_key": "test-key",
        "api_base": api_base,
        "proxy": "http://127.0.0.1:7893",
    }
    if timeout is not None:
        config["timeout"] = timeout

    ProviderOpenAIWhisperAPI(provider_config=config, provider_settings={})

    assert captured["base_url"] == expected_base
    assert captured["timeout"] == expected_timeout
    assert captured["http_client"] is proxy_client
    assert proxy_calls == [("OpenAI", "http://127.0.0.1:7893", True)]


def test_explicit_null_timeout_falls_back_to_60_seconds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An explicit null must not disable the SDK's request timeout."""
    import astrbot.core.provider.sources.whisper_api_source as whisper_module

    captured: dict = {}

    class _FakeOpenAI:
        def __init__(self, **kwargs):
            captured.update(kwargs)

    monkeypatch.setattr(whisper_module, "AsyncOpenAI", _FakeOpenAI)
    monkeypatch.setattr(
        whisper_module,
        "create_proxy_client",
        lambda *args, **kwargs: object(),
    )

    ProviderOpenAIWhisperAPI(
        provider_config={
            "id": "test-whisper-api",
            "type": "openai_whisper_api",
            "model": "gpt-transcribe",
            "api_key": "test-key",
            "timeout": None,
        },
        provider_settings={},
    )

    assert captured["timeout"] == 60
