import asyncio
from threading import Lock
from typing import cast

from astrbot.core import logger
from astrbot.core.utils.media_utils import MediaResolver

from ..entities import ProviderType
from ..provider import STTProvider
from ..register import register_provider_adapter


@register_provider_adapter(
    "openai_whisper_selfhost",
    "OpenAI Whisper 模型部署",
    provider_type=ProviderType.SPEECH_TO_TEXT,
)
class ProviderOpenAIWhisperSelfHost(STTProvider):
    def __init__(
        self,
        provider_config: dict,
        provider_settings: dict,
    ) -> None:
        super().__init__(provider_config, provider_settings)
        self.set_model(provider_config["model"])
        self.device = str(provider_config.get("whisper_device", "cpu")).strip().lower()
        self.model = None
        self._load_lock = Lock()

    def _resolve_device(self) -> str:
        if self.device == "mps":
            import torch  # torch is a dependency of openai-whisper

            mps_backend = getattr(torch.backends, "mps", None)
            if mps_backend and mps_backend.is_available():
                return "mps"
            logger.warning("Whisper 已配置为使用 MPS，但当前环境不可用，将回退到 CPU。")
            return "cpu"
        if self.device != "cpu":
            logger.warning(
                "Whisper 配置了未知 device=%s，将回退到 CPU。",
                self.device,
            )
        return "cpu"

    def _load_model(self):
        # Cancelling an await does not stop the worker that is loading weights.
        with self._load_lock:
            if self.model is None:
                import whisper

                device = self._resolve_device()
                logger.info("Loading Whisper model on %s...", device)
                self.model = whisper.load_model(self.model_name, device=device)
            return self.model

    async def get_text(self, audio_url: str) -> str:
        async with MediaResolver(
            audio_url,
            media_type="audio",
            default_suffix=".wav",
        ).as_path(target_format="wav") as audio:
            model = self.model
            if model is None:
                model = await asyncio.to_thread(self._load_model)
            result = await asyncio.to_thread(model.transcribe, str(audio.path))
        return cast(str, result["text"])
