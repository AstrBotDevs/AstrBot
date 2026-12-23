from typing import Any

import httpx
from openai import AsyncOpenAI

from astrbot.core.utils.media_utils import MediaResolver
from astrbot.core.utils.network_utils import create_proxy_client

from ..entities import ProviderType
from ..provider import STTProvider
from ..register import register_provider_adapter


@register_provider_adapter(
    "openai_whisper_api",
    "OpenAI Whisper API",
    provider_type=ProviderType.SPEECH_TO_TEXT,
)
class ProviderOpenAIWhisperAPI(STTProvider):
    def __init__(
        self,
        provider_config: dict,
        provider_settings: dict,
    ) -> None:
        super().__init__(provider_config, provider_settings)
        self.chosen_api_key = provider_config.get("api_key", "")
        api_base = (provider_config.get("api_base") or "").strip() or None

        timeout = provider_config.get("timeout", 60)
        if timeout is None:
            timeout = 60
        elif isinstance(timeout, str):
            timeout = timeout.strip()
            timeout = float(timeout) if timeout else 60

        self.client = AsyncOpenAI(
            default_headers=self.request_headers,
            api_key=self.chosen_api_key,
            base_url=api_base,
            timeout=timeout,
            http_client=self._create_http_client(provider_config),
        )

        self.set_model(provider_config["model"])

    def _create_http_client(self, provider_config: dict) -> httpx.AsyncClient:
        """Build the SDK HTTP client so the configured proxy is honoured."""
        httpx_module: Any = httpx
        try:
            from openai import _base_client as openai_base_client

            httpx_module = getattr(openai_base_client, "httpx", httpx)
        except ImportError:
            pass
        return create_proxy_client(
            "OpenAI",
            provider_config.get("proxy"),
            httpx_module=httpx_module,
            follow_redirects=True,
        )

    async def get_text(self, audio_url: str) -> str:
        """Only supports mp3, mp4, mpeg, m4a, wav, webm"""
        async with MediaResolver(
            audio_url,
            media_type="audio",
            default_suffix=".wav",
        ).as_path(target_format="wav") as audio:
            with audio.open("rb") as audio_file:
                result = await self.client.audio.transcriptions.create(
                    model=self.model_name,
                    file=("audio.wav", audio_file),
                )
        return result.text

    async def terminate(self):
        if self.client:
            await self.client.close()
