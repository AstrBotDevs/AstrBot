import os
from urllib.parse import urlsplit

import httpx
from openai import NOT_GIVEN, AsyncOpenAI

from astrbot import logger
from astrbot.core.utils.astrbot_path import get_astrbot_temp_path
from astrbot.core.utils.datetime_utils import generate_timestamp_id

from ..entities import ProviderType
from ..provider import TTSProvider
from ..register import register_provider_adapter

_OPENAI_SPEECH_RETIREMENT_DATE = "2027-01-06"
_DEPRECATED_OPENAI_SPEECH_MODELS = frozenset({"tts-1", "tts-1-hd", "gpt-4o-mini-tts"})
_DEPRECATED_OPENAI_SPEECH_PREFIXES = ("tts-1-", "gpt-4o-mini-tts-")


@register_provider_adapter(
    "openai_tts_api",
    "OpenAI TTS API",
    provider_type=ProviderType.TEXT_TO_SPEECH,
)
class ProviderOpenAITTSAPI(TTSProvider):
    def __init__(
        self,
        provider_config: dict,
        provider_settings: dict,
    ) -> None:
        super().__init__(provider_config, provider_settings)
        self.chosen_api_key = provider_config.get("api_key", "")
        self.voice = provider_config.get("openai-tts-voice", "alloy")

        timeout = provider_config.get("timeout", NOT_GIVEN)
        if isinstance(timeout, str):
            timeout = int(timeout)

        proxy = provider_config.get("proxy", "")
        http_client = None
        if proxy:
            logger.info("[OpenAI TTS] Using configured proxy.")
            http_client = httpx.AsyncClient(proxy=proxy)
        api_base = provider_config.get("api_base")
        self.client = AsyncOpenAI(
            default_headers=self.request_headers,
            api_key=self.chosen_api_key,
            base_url=api_base,
            timeout=timeout,
            http_client=http_client,
        )

        self.set_model(provider_config.get("model", ""))
        normalized_model = self.model_name.strip().lower()
        is_deprecated_model = (
            normalized_model in _DEPRECATED_OPENAI_SPEECH_MODELS
            or normalized_model.startswith(_DEPRECATED_OPENAI_SPEECH_PREFIXES)
        )
        if isinstance(api_base, str) and api_base.strip():
            targets_openai = (
                urlsplit(api_base.strip()).hostname or ""
            ).lower() == "api.openai.com"
        else:
            resolved_host = getattr(self.client.base_url, "host", None)
            targets_openai = (
                not isinstance(resolved_host, str)
                or not resolved_host
                or resolved_host.lower() == "api.openai.com"
            )
        if is_deprecated_model and targets_openai:
            logger.warning(
                "[OpenAI TTS] Model %r on OpenAI's /v1/audio/speech endpoint is "
                "scheduled to shut down on %s. Switch to the 'OpenAI Realtime "
                "TTS(API)' provider (type 'openai_realtime_tts_api', model "
                "'gpt-realtime-2.1-mini') or configure an OpenAI-compatible "
                "gateway in api_base.",
                self.model_name,
                _OPENAI_SPEECH_RETIREMENT_DATE,
            )

    async def get_audio(self, text: str) -> str:
        temp_dir = get_astrbot_temp_path()
        path = os.path.join(temp_dir, f"openai_tts_api_{generate_timestamp_id()}.wav")
        async with self.client.audio.speech.with_streaming_response.create(
            model=self.model_name,
            voice=self.voice,
            response_format="wav",
            input=text,
        ) as response:
            with open(path, "wb") as f:
                async for chunk in response.iter_bytes(chunk_size=1024):
                    f.write(chunk)
        return path

    async def terminate(self):
        if self.client:
            await self.client.close()
