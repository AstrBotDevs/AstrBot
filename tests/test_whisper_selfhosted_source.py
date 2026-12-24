import asyncio
import sys
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from astrbot.core.provider.manager import HasInitialize
from astrbot.core.provider.sources.whisper_selfhosted_source import (
    ProviderOpenAIWhisperSelfHost,
)

SAMPLE = str(Path(__file__).parents[1] / "samples" / "stt_health_check.wav")


@pytest.mark.asyncio
async def test_whisper_loads_once_on_first_use(monkeypatch):
    model = SimpleNamespace(transcribe=lambda path: {"text": "hello"})
    load = Mock(return_value=model)
    monkeypatch.setitem(sys.modules, "whisper", SimpleNamespace(load_model=load))
    provider = ProviderOpenAIWhisperSelfHost({"model": "small"}, {})
    if isinstance(provider, HasInitialize):
        await provider.initialize()
    load.assert_not_called()

    texts = await asyncio.gather(provider.get_text(SAMPLE), provider.get_text(SAMPLE))
    assert texts == ["hello", "hello"]
    assert await provider.get_text(SAMPLE) == "hello"
    load.assert_called_once_with("small", device="cpu")


@pytest.mark.asyncio
async def test_whisper_retries_after_failed_load(monkeypatch):
    model = SimpleNamespace(transcribe=lambda path: {"text": "retry"})
    load = Mock(side_effect=[OSError("load failed"), model])
    monkeypatch.setitem(sys.modules, "whisper", SimpleNamespace(load_model=load))
    provider = ProviderOpenAIWhisperSelfHost({"model": "small"}, {})
    with pytest.raises(OSError, match="load failed"):
        await provider.get_text(SAMPLE)
    assert await provider.get_text(SAMPLE) == "retry"


@pytest.mark.asyncio
async def test_cancelled_request_does_not_discard_in_flight_load(monkeypatch):
    loop = asyncio.get_running_loop()
    started = asyncio.Event()
    release = Event()

    def load_model(name, device):
        loop.call_soon_threadsafe(started.set)
        assert release.wait(timeout=5)
        return SimpleNamespace(transcribe=lambda path: {"text": "ready"})

    load = Mock(side_effect=load_model)
    monkeypatch.setitem(sys.modules, "whisper", SimpleNamespace(load_model=load))
    provider = ProviderOpenAIWhisperSelfHost({"model": "small"}, {})
    request = asyncio.create_task(provider.get_text(SAMPLE))
    try:
        await asyncio.wait_for(started.wait(), timeout=5)
        request.cancel()
        with pytest.raises(asyncio.CancelledError):
            await request
    finally:
        release.set()
    assert await provider.get_text(SAMPLE) == "ready"
    load.assert_called_once()
