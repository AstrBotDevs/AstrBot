import os
import re
from typing import Annotated, Literal, cast

import ormsgpack
from httpx import AsyncClient, Response
from pydantic import BaseModel, conint

from astrbot import logger
from astrbot.core.utils.astrbot_path import get_astrbot_temp_path
from astrbot.core.utils.datetime_utils import generate_timestamp_id
from astrbot.core.utils.error_redaction import redact_sensitive_text

from ..entities import ProviderType
from ..provider import TTSProvider
from ..register import register_provider_adapter

SUPPORTED_AUDIO_FORMATS: tuple[Literal["wav", "mp3"], ...] = ("wav", "mp3")
SUPPORTED_MP3_BITRATES: tuple[Literal[64, 128, 192], ...] = (64, 128, 192)
_ERROR_SNIPPET_MAX_CHARS = 200
_ERROR_SANITIZE_SCAN_LIMIT = 16384
_CHARACTER_LOG_MAX_CHARS = 80
_MIN_LITERAL_SECRET_LEN = 6
_X_API_KEY_PATTERN = re.compile(r"(?i)(?P<prefix>\bx-api-key\s*[:=]\s*)[^\s,;'\"]+")
_URL_CREDENTIALS_PATTERN = re.compile(
    r"(?P<prefix>[A-Za-z][A-Za-z0-9+.-]*://)[^/:@\s]+:[^/@\s]+@"
)


class ServeReferenceAudio(BaseModel):
    audio: bytes
    text: str


class ServeTTSRequest(BaseModel):
    text: str
    chunk_length: Annotated[int, conint(ge=100, le=300, strict=True)] = 200
    # 音频格式
    format: Literal["wav", "pcm", "mp3"] = "mp3"
    mp3_bitrate: Literal[64, 128, 192] = 128
    # 参考音频
    references: list[ServeReferenceAudio] = []
    # 参考模型 ID
    # 例如 https://fish.audio/m/626bb6d3f3364c9cbc3aa6a67300a664/
    # 其中reference_id为 626bb6d3f3364c9cbc3aa6a67300a664
    reference_id: str | None = None
    # 对中英文文本进行标准化，这可以提高数字的稳定性
    normalize: bool = True
    # 平衡模式将延迟减少到300毫秒，但可能会降低稳定性
    latency: Literal["normal", "balanced"] = "normal"


@register_provider_adapter(
    "fishaudio_tts_api",
    "FishAudio TTS API",
    provider_type=ProviderType.TEXT_TO_SPEECH,
)
class ProviderFishAudioTTSAPI(TTSProvider):
    def __init__(
        self,
        provider_config: dict,
        provider_settings: dict,
    ) -> None:
        super().__init__(provider_config, provider_settings)
        self.chosen_api_key: str = str(provider_config.get("api_key") or "")
        self.reference_id: str = str(
            provider_config.get("fishaudio-tts-reference-id") or ""
        )
        raw_character = provider_config.get("fishaudio-tts-character", "可莉")
        self.character: str = "" if raw_character is None else str(raw_character)
        raw_format = (
            str(provider_config.get("fishaudio-tts-format", "wav") or "wav")
            .strip()
            .lower()
        )
        if raw_format not in SUPPORTED_AUDIO_FORMATS:
            logger.warning(
                f"[FishAudio TTS] Unsupported audio format '{raw_format}', falling back to 'wav'."
            )
            raw_format = "wav"
        self.audio_format: Literal["wav", "mp3"] = cast(
            Literal["wav", "mp3"], raw_format
        )
        raw_bitrate = provider_config.get("fishaudio-tts-mp3-bitrate", 128)
        if raw_bitrate is None or (
            isinstance(raw_bitrate, str) and not raw_bitrate.strip()
        ):
            bitrate = 128
        elif isinstance(raw_bitrate, bool):
            logger.warning(
                f"[FishAudio TTS] Invalid MP3 bitrate '{raw_bitrate}', falling back to 128."
            )
            bitrate = 128
        else:
            try:
                bitrate = int(raw_bitrate)
            except (TypeError, ValueError):
                logger.warning(
                    f"[FishAudio TTS] Invalid MP3 bitrate '{raw_bitrate}', falling back to 128."
                )
                bitrate = 128
        if bitrate not in SUPPORTED_MP3_BITRATES:
            logger.warning(
                f"[FishAudio TTS] Unsupported MP3 bitrate '{bitrate}', falling back to 128."
            )
            bitrate = 128
        self.mp3_bitrate: Literal[64, 128, 192] = cast(Literal[64, 128, 192], bitrate)
        self.api_base: str = provider_config.get(
            "api_base",
            "https://api.fish-audio.cn/v1",
        )
        try:
            self.timeout: int = int(provider_config.get("timeout", 20))
        except ValueError:
            self.timeout = 20
        self.proxy: str = provider_config.get("proxy", "")
        if self.proxy:
            logger.info(f"[FishAudio TTS] 使用代理: {self.proxy}")
        self.headers = {
            **self.request_headers,
            "Authorization": f"Bearer {self.chosen_api_key}",
        }
        # FishAudio API 要求 model 作为 HTTP header 发送，而非请求体字段
        # 参考: https://github.com/fishaudio/fish-audio-python/blob/main/src/fishaudio/resources/tts.py
        self.set_model(provider_config.get("model", "s3-pro"))
        self.headers["model"] = self.get_model()

    @staticmethod
    def _get_content_type(response: Response) -> str:
        headers = getattr(response, "headers", None)
        if not headers:
            return "<missing>"
        content_type = headers.get("content-type")
        if content_type is None and hasattr(headers, "items"):
            for key, value in headers.items():
                if str(key).lower() == "content-type":
                    content_type = value
                    break
        return str(content_type or "").strip() or "<missing>"

    @staticmethod
    def _get_response_text(response: Response) -> str:
        text = getattr(response, "text", None)
        if isinstance(text, str):
            return text
        content = getattr(response, "content", b"")
        if isinstance(content, (bytes, bytearray)):
            return content.decode("utf-8", errors="replace")
        return ""

    def _sanitize_error_snippet(
        self,
        raw_text: str,
        *,
        max_chars: int = _ERROR_SNIPPET_MAX_CHARS,
    ) -> str:
        if not raw_text:
            return "<empty>"
        text = raw_text[:_ERROR_SANITIZE_SCAN_LIMIT]
        api_key = (
            self.chosen_api_key.strip() if isinstance(self.chosen_api_key, str) else ""
        )
        if len(api_key) >= _MIN_LITERAL_SECRET_LEN:
            text = text.replace(api_key, "[REDACTED]")
        collapsed = " ".join(text.split())
        if not collapsed:
            return "<empty>"
        sanitized = redact_sensitive_text(collapsed)
        sanitized = _X_API_KEY_PATTERN.sub(r"\g<prefix>[REDACTED]", sanitized)
        sanitized = _URL_CREDENTIALS_PATTERN.sub(r"\g<prefix>[REDACTED]@", sanitized)
        if len(sanitized) > max_chars:
            return sanitized[:max_chars].rstrip() + "..."
        return sanitized

    async def _get_reference_id_by_character(self, character: str) -> str:
        """Resolve a Fish Audio reference_id by character name via GET /model.

        Args:
            character: Character name to search for.

        Returns:
            Matching Fish Audio model reference_id.

        Raises:
            RuntimeError: If the character query is empty, the /model endpoint
                returns a non-2xx HTTP status or non-JSON/unexpected body, or no
                matching voice model is found.
        """
        character_query = character.strip() if isinstance(character, str) else ""
        if not character_query:
            raise RuntimeError(
                "Fish Audio /model lookup failed: character query is empty. "
                "Configure 'fishaudio-tts-character' or 'fishaudio-tts-reference-id'."
            )

        safe_character = self._sanitize_error_snippet(
            character_query, max_chars=_CHARACTER_LOG_MAX_CHARS
        )
        sort_options = ["score", "task_count", "created_at"]
        model_base_url = self.api_base.rstrip("/").removesuffix("/v1")
        last_status: int | None = None
        last_content_type = "<missing>"

        async with AsyncClient(
            base_url=model_base_url,
            timeout=self.timeout,
            proxy=self.proxy if self.proxy else None,
        ) as client:
            for sort_by in sort_options:
                params = {"title": character_query, "sort_by": sort_by}
                response = await client.get(
                    "/model",
                    params=params,
                    headers=self.headers,
                )
                last_status = response.status_code
                last_content_type = self._get_content_type(response)

                if not (200 <= response.status_code < 300):
                    snippet = self._sanitize_error_snippet(
                        self._get_response_text(response)
                    )
                    raise RuntimeError(
                        f"Fish Audio /model lookup failed for character {safe_character!r}: "
                        f"HTTP {response.status_code} "
                        f"(content-type: {last_content_type}, body: {snippet}). "
                        "Configure 'fishaudio-tts-reference-id' directly if your endpoint "
                        "does not support /model lookup."
                    )

                try:
                    resp_data = response.json()
                except (ValueError, TypeError):
                    snippet = self._sanitize_error_snippet(
                        self._get_response_text(response)
                    )
                    raise RuntimeError(
                        f"Fish Audio /model lookup returned non-JSON response for character "
                        f"{safe_character!r}: HTTP {response.status_code} "
                        f"(content-type: {last_content_type}, body: {snippet}). "
                        "Configure 'fishaudio-tts-reference-id' directly if your endpoint "
                        "does not support /model lookup."
                    ) from None

                if not isinstance(resp_data, dict):
                    snippet = self._sanitize_error_snippet(
                        self._get_response_text(response)
                    )
                    raise RuntimeError(
                        f"Fish Audio /model lookup returned unexpected JSON payload for "
                        f"character {safe_character!r}: HTTP {response.status_code} "
                        f"(content-type: {last_content_type}, body: {snippet})."
                    )

                items = resp_data.get("items")
                if items is None:
                    if resp_data.get("total") == 0:
                        continue
                    snippet = self._sanitize_error_snippet(
                        self._get_response_text(response)
                    )
                    raise RuntimeError(
                        f"Fish Audio /model lookup response missing 'items' for character "
                        f"{safe_character!r}: HTTP {response.status_code} "
                        f"(content-type: {last_content_type}, body: {snippet})."
                    )

                if not isinstance(items, list):
                    snippet = self._sanitize_error_snippet(
                        self._get_response_text(response)
                    )
                    raise RuntimeError(
                        f"Fish Audio /model lookup returned invalid 'items' field for "
                        f"character {safe_character!r}: HTTP {response.status_code} "
                        f"(content-type: {last_content_type}, body: {snippet})."
                    )

                if resp_data.get("total") == 0 or not items:
                    continue

                for item in items:
                    if not isinstance(item, dict):
                        continue
                    title = item.get("title")
                    model_id = item.get("_id")
                    if (
                        isinstance(title, str)
                        and character_query in title
                        and isinstance(model_id, str)
                        and model_id.strip()
                    ):
                        return model_id.strip()

        raise RuntimeError(
            f"Fish Audio /model lookup found no matching model for character "
            f"{safe_character!r} (HTTP {last_status}, content-type: {last_content_type}). "
            "Verify 'fishaudio-tts-character' or configure 'fishaudio-tts-reference-id' directly."
        )

    def _validate_reference_id(self, reference_id: str) -> bool:
        """验证reference_id格式是否有效

        Args:
            reference_id: 参考模型ID

        Returns:
            bool: ID是否有效

        """
        if not reference_id or not reference_id.strip():
            return False

        # FishAudio的reference_id通常是32位十六进制字符串
        # 例如: 626bb6d3f3364c9cbc3aa6a67300a664
        pattern = r"^[a-fA-F0-9]{32}$"
        return bool(re.match(pattern, reference_id.strip()))

    async def _generate_request(self, text: str) -> ServeTTSRequest:
        # 向前兼容逻辑：优先使用reference_id，如果没有则使用角色名称查询
        if self.reference_id and self.reference_id.strip():
            # 验证reference_id格式
            if not self._validate_reference_id(self.reference_id):
                raise ValueError(
                    f"无效的FishAudio参考模型ID: '{self.reference_id}'. "
                    f"请确保ID是32位十六进制字符串（例如: 626bb6d3f3364c9cbc3aa6a67300a664）。"
                    f"您可以从 https://fish.audio/zh-CN/discovery 获取有效的模型ID。",
                )
            reference_id = self.reference_id.strip()
        else:
            # 回退到原来的角色名称查询逻辑
            reference_id = await self._get_reference_id_by_character(self.character)

        return ServeTTSRequest(
            text=text,
            format=self.audio_format,
            mp3_bitrate=self.mp3_bitrate,
            reference_id=reference_id,
        )

    async def get_audio(self, text: str) -> str:
        temp_dir = get_astrbot_temp_path()
        os.makedirs(temp_dir, exist_ok=True)
        path = os.path.join(
            temp_dir,
            f"fishaudio_tts_api_{generate_timestamp_id()}.{self.audio_format}",
        )
        request = await self._generate_request(text)
        tts_headers = {**self.headers, "content-type": "application/msgpack"}
        async with (
            AsyncClient(
                base_url=self.api_base,
                timeout=self.timeout,
                proxy=self.proxy if self.proxy else None,
            ) as client,
            client.stream(
                "POST",
                "/tts",
                headers=tts_headers,
                content=ormsgpack.packb(
                    request, option=ormsgpack.OPT_SERIALIZE_PYDANTIC
                ),
            ) as response,
        ):
            if response.status_code == 200 and response.headers.get(
                "content-type", ""
            ).startswith("audio/"):
                with open(path, "wb") as f:
                    async for chunk in response.aiter_bytes():
                        f.write(chunk)
                return path
            error_bytes = await response.aread()
            error_text = self._sanitize_error_snippet(
                error_bytes.decode("utf-8", errors="replace"),
                max_chars=1024,
            )
            raise Exception(
                f"Fish Audio API请求失败: 状态码 {response.status_code}, 响应内容: {error_text}"
            )
