import asyncio
import wave

import httpx

from astrbot.core.utils.media_utils import MediaResolver

from ..entities import ProviderType
from ..provider import STTProvider
from ..register import register_provider_adapter


@register_provider_adapter(
    "dashscope_stt",
    "DashScope Qwen ASR",
    provider_type=ProviderType.SPEECH_TO_TEXT,
)
class ProviderDashScopeSTT(STTProvider):
    """Transcribe voice messages with the DashScope chat completions API."""

    def __init__(self, provider_config: dict, provider_settings: dict) -> None:
        super().__init__(provider_config, provider_settings)
        self.chosen_api_key = provider_config.get("api_key", "")
        self.api_base = (
            provider_config.get("api_base")
            or "https://dashscope.aliyuncs.com/compatible-mode/v1"
        ).rstrip("/")
        self.set_model(provider_config.get("model") or "qwen3-asr-flash")
        timeout = provider_config.get("timeout", 120)
        self.timeout = float(timeout) if timeout else None
        self.proxy = provider_config.get("proxy") or None
        self.headers = {
            key: value
            for key, value in self.request_headers.items()
            if key.lower() not in {"authorization", "content-type"}
        }

    async def get_text(self, audio_url: str) -> str:
        """Send one inline audio message to Qwen ASR.

        Args:
            audio_url: Local path, URL or encoded audio reference.

        Returns:
            Recognized text, which may be empty for silence.

        Raises:
            ValueError: If the key is missing or the audio exceeds the API limits.
            RuntimeError: If the request fails or returns an invalid transcription.
        """
        if not self.chosen_api_key:
            raise ValueError("DashScope STT requires an API key")

        async with MediaResolver(audio_url, media_type="audio").as_path(
            target_format="wav"
        ) as audio:
            # Account for padding and the complete data URL before encoding.
            size = audio.path.stat().st_size
            prefix = f"data:{audio.mime_type};base64,"
            if len(prefix) + 4 * ((size + 2) // 3) > 10 * 1024 * 1024:
                raise ValueError("DashScope STT encoded audio exceeds 10 MB")
            with wave.open(str(audio.path), "rb") as wav:
                if not wav.getnframes():
                    raise ValueError("DashScope STT audio is empty")
                if wav.getnframes() > 300 * wav.getframerate():
                    raise ValueError("DashScope STT audio exceeds 5 minutes")
            data_url = prefix + await asyncio.to_thread(audio.to_base64)

        # Qwen ASR accepts a single input_audio part, not a Whisper file upload.
        content = [{"type": "input_audio", "input_audio": {"data": data_url}}]
        try:
            # A provider reload must not close an in-flight transcription.
            async with httpx.AsyncClient(
                timeout=self.timeout, proxy=self.proxy, headers=self.headers
            ) as client:
                response = await client.post(
                    f"{self.api_base}/chat/completions",
                    headers={"Authorization": f"Bearer {self.chosen_api_key}"},
                    json={
                        "model": self.get_model(),
                        "messages": [{"role": "user", "content": content}],
                    },
                )
        except httpx.HTTPError as exc:
            raise RuntimeError("DashScope STT request failed") from exc

        if not response.is_success:
            raise RuntimeError(f"DashScope STT returned HTTP {response.status_code}")
        try:
            text = response.json()["choices"][0]["message"]["content"]
        except (ValueError, KeyError, IndexError, TypeError):
            raise RuntimeError("Invalid DashScope STT response") from None
        if not isinstance(text, str):
            raise RuntimeError("Expected text in DashScope STT message content")
        return text.strip()
