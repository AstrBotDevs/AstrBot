import base64
import binascii
import json
import uuid
from contextlib import suppress
from pathlib import Path
from urllib.parse import quote

import httpx

from astrbot.core.utils.astrbot_path import get_astrbot_temp_path

from ..entities import ProviderType
from ..provider import TTSProvider
from ..register import register_provider_adapter

DEFAULT_API_BASE = "https://voice.cn-beijing.volces.com"
DEFAULT_MODEL = "doubao-seed-tts-3.0"
DEFAULT_VOICE_ID = "multi_female_tuanzi_v3_uranus_bigtts"
FINAL_CLOSED_REASON = "TTS_STREAM_FINAL_REASON_CLOSED"


class VolcengineSeedTTSError(Exception):
    """Raised when Volcengine Seed TTS 3.0 synthesis fails."""


@register_provider_adapter(
    "volcengine_seed_tts",
    "Volcengine Seed TTS 3.0",
    provider_type=ProviderType.TEXT_TO_SPEECH,
)
class ProviderVolcengineSeedTTS(TTSProvider):
    """Volcengine Seed TTS 3.0 provider using the HTTP JSONL streaming endpoint."""

    def __init__(self, provider_config: dict, provider_settings: dict) -> None:
        """Initialize the Volcengine Seed TTS 3.0 provider.

        Args:
            provider_config: Provider configuration dictionary.
            provider_settings: Global TTS provider settings.
        """
        super().__init__(provider_config, provider_settings)
        self.api_key = provider_config.get("api_key", "")
        self.api_base = (provider_config.get("api_base") or DEFAULT_API_BASE).rstrip(
            "/"
        )
        self.set_model(provider_config.get("model") or DEFAULT_MODEL)
        self.voice_id = (
            provider_config.get("volcengine_seed_tts_voice_id") or DEFAULT_VOICE_ID
        )
        self.language_code = (
            provider_config.get("volcengine_seed_tts_language_code") or "auto"
        )
        self.speed = float(provider_config.get("volcengine_seed_tts_speed", 1.0))
        self.volume = float(provider_config.get("volcengine_seed_tts_volume", 1.0))
        self.pitch = int(provider_config.get("volcengine_seed_tts_pitch", 0))
        self.instruction = (
            provider_config.get("volcengine_seed_tts_instruction") or ""
        ).strip()
        self.enable_markdown_filter = bool(
            provider_config.get("volcengine_seed_tts_enable_markdown_filter", False)
        )
        self.client = httpx.AsyncClient(
            timeout=float(provider_config.get("timeout") or 60),
            proxy=provider_config.get("proxy") or None,
        )

    async def get_audio(self, text: str) -> str:
        """Synthesize text into a local MP3 file via Seed TTS 3.0 HTTP JSONL streaming.

        Args:
            text: Input text (supports inline audio tags).

        Returns:
            Path to the generated MP3 file.

        Raises:
            VolcengineSeedTTSError: If the request, JSONL stream, or file write fails.
        """
        url = (
            f"{self.api_base}/api/v3/text-to-speech/"
            f"{quote(self.voice_id, safe='')}/streaming"
        )
        headers = {
            **self.request_headers,
            "X-Api-Key": self.api_key,
            "Content-Type": "application/json",
            "X-Request-Id": str(uuid.uuid4()),
        }
        voice_settings: dict[str, object] = {
            "speed": self.speed,
            "volume": self.volume,
            "pitch": self.pitch,
        }
        if self.instruction:
            voice_settings["instructions"] = [self.instruction]

        payload: dict[str, object] = {
            "text": text,
            "model_id": self.model_name,
            "language_code": self.language_code,
            "output_format": {
                "format": "mp3",
                "sample_rate": 24000,
                "bit_rate": 64000,
            },
            "voice_settings": voice_settings,
            "enable_subtitle": False,
            "enable_markdown_filter": self.enable_markdown_filter,
        }

        temp_dir = Path(get_astrbot_temp_path())
        temp_dir.mkdir(parents=True, exist_ok=True)
        output_path = temp_dir / f"volcengine_seed_tts_{uuid.uuid4().hex}.mp3"

        completed = False
        try:
            async with self.client.stream(
                "POST", url, headers=headers, json=payload
            ) as response:
                if response.status_code != 200:
                    raw = await response.aread()
                    try:
                        err_body = json.loads(raw)
                    except ValueError:
                        err_body = None
                    if (
                        isinstance(err_body, dict)
                        and err_body.get("event") == "error"
                        and isinstance(err_body.get("error"), dict)
                    ):
                        err = err_body["error"]
                        raise VolcengineSeedTTSError(
                            f"Volcengine Seed TTS API error (HTTP {response.status_code}): "
                            f"type={err.get('type')}, code={err.get('code')}, "
                            f"message={err.get('message')}, request_id={err.get('request_id')}"
                        )
                    raise VolcengineSeedTTSError(
                        f"Volcengine Seed TTS request failed with HTTP {response.status_code}"
                    )

                finished = False
                audio_bytes = 0
                with output_path.open("wb") as audio_file:
                    async for line in response.aiter_lines():
                        if not line.strip():
                            continue
                        frame = json.loads(line)
                        event = frame.get("event")
                        if event == "audio":
                            chunk = base64.b64decode(frame["audio"], validate=True)
                            audio_file.write(chunk)
                            audio_bytes += len(chunk)
                        elif event == "error":
                            err = frame.get("error") or {}
                            raise VolcengineSeedTTSError(
                                f"Volcengine Seed TTS stream error: "
                                f"type={err.get('type')}, code={err.get('code')}, "
                                f"message={err.get('message')}, request_id={err.get('request_id')}"
                            )
                        elif event == "final":
                            finished = (
                                frame.get("is_final") is True
                                and frame.get("reason") == FINAL_CLOSED_REASON
                            )
                            if finished:
                                break

                if not finished or audio_bytes == 0:
                    raise VolcengineSeedTTSError(
                        "Volcengine Seed TTS stream ended before completion"
                    )

            completed = True
        except VolcengineSeedTTSError:
            raise
        except (
            httpx.HTTPError,
            OSError,
            binascii.Error,
            json.JSONDecodeError,
            KeyError,
            TypeError,
            ValueError,
        ) as exc:
            raise VolcengineSeedTTSError(
                f"Volcengine Seed TTS request or stream failed: {type(exc).__name__}"
            ) from exc
        finally:
            if not completed:
                with suppress(OSError):
                    output_path.unlink(missing_ok=True)

        return str(output_path)

    async def terminate(self) -> None:
        """Close the shared HTTP client."""
        await self.client.aclose()
