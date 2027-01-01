from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from astrbot_plugin.errors import InvalidRequest

from astrbot.core.provider.entities import ProviderType
from astrbot.core.star.sdk_bridge.services.assets import AssetStore
from astrbot.core.star.sdk_bridge.services.speech import SpeechTranscribeService
from tests.unit.sdk_runtime import SDKTestPlugin, core_event, write_sdk_plugin


@pytest.mark.asyncio
async def test_bridge_speech_embed_end_to_end(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "astrbot.core.star.runtime.sdk._asset_root", lambda: tmp_path / "assets"
    )
    context = MagicMock()
    audio = tmp_path / "voice.wav"
    audio.write_bytes(b"audio-bytes")
    stt = AsyncMock()
    stt.get_text.return_value = "heard"
    providers = {
        ProviderType.EMBEDDING: AsyncMock(),
        ProviderType.SPEECH_TO_TEXT: stt,
        ProviderType.TEXT_TO_SPEECH: AsyncMock(),
    }
    providers[ProviderType.TEXT_TO_SPEECH].get_audio.return_value = str(audio)
    providers[ProviderType.EMBEDDING].get_embeddings.return_value = [
        [0.1, 0.2],
        [0.3, 0.4],
    ]
    context.provider_manager.get_using_provider_async = AsyncMock(
        side_effect=lambda provider_type, umo: providers[provider_type]
    )
    service = SpeechTranscribeService(context, AssetStore(tmp_path, "author/plugin"))
    with pytest.raises(InvalidRequest):
        await service.handle("transcribe", {"audio": str(audio)})
    root = tmp_path / "speech_embed_bridge_e2e"
    write_sdk_plugin(
        root,
        """
from astrbot_plugin import MessageEvent, Star, on
from astrbot_plugin.message_components import Record

class TestPlugin(Star):
    @on.command("speech")
    async def speech(self, event: MessageEvent):
        asset = await self.context.models.synthesize("hello")
        transcript = await self.context.models.transcribe(asset)
        assert transcript.text == "heard"
        response = await self.context.models.embed((transcript.text, "second"))
        assert response.embeddings == ((0.1, 0.2), (0.3, 0.4))
        yield event.chain_result(Record(source=asset))
""",
        capabilities=[
            {"id": "models.embed"},
            {"id": "models.transcribe"},
            {"id": "models.synthesize"},
        ],
    )
    bridge = SDKTestPlugin(root, context)
    try:
        await bridge.start()
        event = core_event("speech")
        await bridge.invoke("speech", event)
        assert Path(stt.get_text.await_args.args[0]).read_bytes() == b"audio-bytes"
        assert Path(event.get_result().chain[0].path).read_bytes() == b"audio-bytes"
    finally:
        await bridge.stop()
