import wave
from contextlib import ExitStack
from pathlib import Path
from typing import Any, Literal

import httpx
import openai
from aiohttp.helpers import parse_mimetype
from openai import NOT_GIVEN, AsyncOpenAI

from astrbot.core.utils.astrbot_path import get_astrbot_temp_path
from astrbot.core.utils.datetime_utils import generate_timestamp_id

from ..entities import ProviderType
from ..provider import TTSProvider
from ..register import register_provider_adapter
from .openai_tts_api_source import ProviderOpenAITTSAPI
from .openrouter_common import (
    fetch_openrouter_catalog,
    format_openrouter_error,
    merge_openrouter_headers,
    normalize_openrouter_api_base,
    validate_openrouter_model,
)

_SUPPORTED_FORMATS = ("auto", "mp3", "wav", "pcm")
_AUTO_FORMAT_PRIORITY: tuple[Literal["mp3", "wav", "pcm"], ...] = (
    "mp3",
    "wav",
    "pcm",
)
_PCM_CHANNELS = 1
_PCM_SAMPLE_WIDTH = 2


@register_provider_adapter(
    "openrouter_tts",
    "OpenRouter TTS API",
    provider_type=ProviderType.TEXT_TO_SPEECH,
)
class ProviderOpenRouterTTS(ProviderOpenAITTSAPI):
    """Text-to-speech provider using OpenRouter's /audio/speech endpoint."""

    def __init__(
        self,
        provider_config: dict,
        provider_settings: dict,
    ) -> None:
        """Initialize the OpenRouter TTS client and format settings.

        Args:
            provider_config: Provider credentials, model, voice, format, and transport settings.
            provider_settings: Shared provider settings.

        Raises:
            ValueError: If configured format or speed is invalid.
        """
        TTSProvider.__init__(self, provider_config, provider_settings)
        self.chosen_api_key = provider_config.get("api_key", "")
        api_base = normalize_openrouter_api_base(
            provider_config.get("api_base"),
            "/audio/speech",
        )
        proxy = str(provider_config.get("proxy") or "").strip() or None
        self.voice = str(provider_config.get("openrouter-tts-voice") or "").strip()

        response_format = (
            str(provider_config.get("openrouter-tts-format") or "auto").strip().lower()
        )
        if response_format not in _SUPPORTED_FORMATS:
            raise ValueError(
                f"Unsupported openrouter-tts-format '{response_format}'. "
                f"Expected one of: {', '.join(_SUPPORTED_FORMATS)}."
            )
        self.response_format = response_format

        raw_speed = provider_config.get("openrouter-tts-speed")
        if raw_speed not in ("", None):
            speed = float(raw_speed)
            if speed <= 0:
                raise ValueError("openrouter-tts-speed must be greater than 0.")
            self.speed: float | None = speed
        else:
            self.speed = None

        self.instructions = (
            str(provider_config.get("openrouter-tts-instructions") or "").strip()
            or None
        )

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
        self.set_model((provider_config.get("model") or "qwen/qwen3-tts-1.7b").strip())

    async def _resolve_response_format(self) -> Literal["mp3", "wav", "pcm"]:
        if self.response_format != "auto":
            return self.response_format  # type: ignore[return-value]

        try:
            catalog = await fetch_openrouter_catalog(
                self.client,
                "/audio/speech/models",
            )
        except (openai.APIError, ValueError):
            return "pcm"

        model_info = (
            catalog.get(self.model_name)
            or (
                catalog.get(self.model_name.removesuffix(":free"))
                if self.model_name.endswith(":free")
                else None
            )
            or {}
        )
        for modality in model_info.get("output_modalities") or []:
            if not isinstance(modality, dict) or modality.get("type") != "speech":
                continue
            supported = (
                (modality.get("supported_parameters") or {})
                .get("response_format", {})
                .get("values")
            )
            if isinstance(supported, list):
                for fmt in _AUTO_FORMAT_PRIORITY:
                    if fmt in supported:
                        return fmt
        return "pcm"

    async def get_audio(self, text: str) -> str:
        """Synthesize text into a local MP3 or WAV audio file via OpenRouter.

        Args:
            text: Input text to synthesize.

        Returns:
            Path to the generated audio file.

        Raises:
            RuntimeError: If OpenRouter returns an API status error.
            ValueError: If the returned audio payload is empty or invalid WAV.
        """
        fmt = await self._resolve_response_format()
        kwargs: dict[str, Any] = {
            "model": self.model_name,
            "input": text,
            "voice": self.voice or NOT_GIVEN,
            "response_format": fmt,
        }
        if self.speed is not None:
            kwargs["speed"] = self.speed
        if self.instructions is not None:
            kwargs["instructions"] = self.instructions

        temp_dir = Path(get_astrbot_temp_path())
        temp_dir.mkdir(parents=True, exist_ok=True)
        suffix = "wav" if fmt == "pcm" else fmt
        output_path = temp_dir / f"openrouter_tts_{generate_timestamp_id()}.{suffix}"
        completed = False
        try:
            async with self.client.audio.speech.with_streaming_response.create(
                **kwargs
            ) as response:
                chunks = response.iter_bytes(chunk_size=65536)
                first = await anext(chunks, b"")
                if not first:
                    raise ValueError("OpenRouter TTS API returned empty audio content.")
                if fmt == "wav" and (
                    len(first) <= 12 or first[:4] != b"RIFF" or first[8:12] != b"WAVE"
                ):
                    raise ValueError("OpenRouter TTS returned an invalid WAV response.")

                with ExitStack() as files:
                    if fmt == "pcm":
                        mime = parse_mimetype(response.headers.get("Content-Type", ""))
                        default_rate = (
                            44100 if self.model_name.startswith("heygen/") else 24000
                        )
                        sample_rate = int(mime.parameters.get("rate", default_rate))
                        wav = files.enter_context(wave.open(str(output_path), "wb"))
                        wav.setnchannels(_PCM_CHANNELS)
                        wav.setsampwidth(_PCM_SAMPLE_WIDTH)
                        wav.setframerate(sample_rate)
                        write = wav.writeframesraw
                    else:
                        write = files.enter_context(output_path.open("wb")).write
                    write(first)
                    async for chunk in chunks:
                        write(chunk)
            completed = True
        except openai.APIStatusError as exc:
            raise RuntimeError(format_openrouter_error(exc)) from exc
        finally:
            if not completed:
                output_path.unlink(missing_ok=True)

        return str(output_path)

    async def test(self) -> None:
        """Validate model compatibility and run the TTS health check."""
        await validate_openrouter_model(
            self.client,
            "/audio/speech/models",
            self.model_name,
            "text-to-speech",
        )
        await super().test()
