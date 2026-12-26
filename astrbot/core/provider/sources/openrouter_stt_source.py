import httpx
import openai
from openai import NOT_GIVEN, AsyncOpenAI

from ..entities import ProviderType
from ..provider import STTProvider
from ..register import register_provider_adapter
from .openrouter_common import (
    format_openrouter_error,
    merge_openrouter_headers,
    normalize_openrouter_api_base,
    validate_openrouter_model,
)
from .whisper_api_source import ProviderOpenAIWhisperAPI


@register_provider_adapter(
    "openrouter_stt",
    "OpenRouter STT API",
    provider_type=ProviderType.SPEECH_TO_TEXT,
)
class ProviderOpenRouterSTT(ProviderOpenAIWhisperAPI):
    """Speech-to-text provider using OpenRouter's /audio/transcriptions endpoint."""

    def __init__(
        self,
        provider_config: dict,
        provider_settings: dict,
    ) -> None:
        """Initialize the OpenRouter STT client.

        Args:
            provider_config: Provider credentials, model, base URL, and transport settings.
            provider_settings: Shared provider settings.
        """
        STTProvider.__init__(self, provider_config, provider_settings)
        self.chosen_api_key = provider_config.get("api_key", "")
        api_base = normalize_openrouter_api_base(
            provider_config.get("api_base"),
            "/audio/transcriptions",
        )
        proxy = str(provider_config.get("proxy") or "").strip() or None

        timeout = provider_config.get("timeout", NOT_GIVEN)
        if isinstance(timeout, str):
            timeout = float(timeout.strip()) if timeout.strip() else NOT_GIVEN

        http_client = httpx.AsyncClient(proxy=proxy) if proxy else None
        self.client = AsyncOpenAI(
            default_headers=merge_openrouter_headers(self.request_headers),
            api_key=self.chosen_api_key,
            base_url=api_base,
            timeout=timeout,
            http_client=http_client,
        )
        self.set_model(
            (provider_config.get("model") or "openai/whisper-large-v3").strip()
        )

    async def get_text(self, audio_url: str) -> str:
        """Transcribe an audio reference via OpenRouter multipart upload.

        Args:
            audio_url: Local path, file URI, URL, or encoded audio reference.

        Returns:
            Transcribed text string.

        Raises:
            RuntimeError: If OpenRouter returns an API status error.
        """
        try:
            return await super().get_text(audio_url)
        except openai.APIStatusError as exc:
            raise RuntimeError(format_openrouter_error(exc)) from exc

    async def test(self) -> None:
        """Validate model compatibility and run the STT health check."""
        await validate_openrouter_model(
            self.client,
            "/audio/transcriptions/models",
            self.model_name,
            "speech-to-text",
            hint=(
                "Omni/chat models with audio input must be used via Chat Completion, "
                "not /audio/transcriptions."
            ),
        )
        await super().test()
