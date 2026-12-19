import os
import re
from typing import Annotated, Literal, cast

import ormsgpack
from httpx import AsyncClient
from pydantic import BaseModel, conint

from astrbot import logger
from astrbot.core.utils.astrbot_path import get_astrbot_temp_path
from astrbot.core.utils.datetime_utils import generate_timestamp_id

from ..entities import ProviderType
from ..provider import TTSProvider
from ..register import register_provider_adapter

SUPPORTED_AUDIO_FORMATS: tuple[Literal["wav", "mp3"], ...] = ("wav", "mp3")
SUPPORTED_MP3_BITRATES: tuple[Literal[64, 128, 192], ...] = (64, 128, 192)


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


DEFAULT_TIMEOUT_SECONDS = 20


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
        self.chosen_api_key: str = provider_config.get("api_key", "")
        self.reference_id: str = provider_config.get("fishaudio-tts-reference-id", "")
        self.character: str = provider_config.get("fishaudio-tts-character", "可莉")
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
        raw_timeout = provider_config.get("timeout", DEFAULT_TIMEOUT_SECONDS)
        try:
            timeout = int(raw_timeout)
        except (TypeError, ValueError, OverflowError):
            timeout = -1
        if timeout <= 0:
            # httpx reads a zero or negative timeout as "expire immediately", so
            # every request fails with an empty ConnectTimeout. The dashboard
            # writes 0 when this numeric field is cleared, and an empty value in
            # a hand-edited config file is None.
            logger.warning(
                f"[FishAudio TTS] 无效的 timeout 配置 {raw_timeout!r}，"
                f"使用默认值 {DEFAULT_TIMEOUT_SECONDS}s。",
            )
            timeout = DEFAULT_TIMEOUT_SECONDS
        self.timeout: int = timeout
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

    async def _get_reference_id_by_character(self, character: str) -> str | None:
        """获取角色的reference_id

        Args:
            character: 角色名称

        Returns:
            reference_id: 角色的reference_id

        exception:
            APIException: 获取语音角色列表为空

        """
        sort_options = ["score", "task_count", "created_at"]
        async with AsyncClient(
            base_url=self.api_base.replace("/v1", ""),
            proxy=self.proxy if self.proxy else None,
        ) as client:
            for sort_by in sort_options:
                params = {"title": character, "sort_by": sort_by}
                response = await client.get(
                    "/model",
                    params=params,
                    headers=self.headers,
                )
                resp_data = response.json()
                if resp_data["total"] == 0:
                    continue
                for item in resp_data["items"]:
                    if character in item["title"]:
                        return item["_id"]
            return None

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
        self.headers["content-type"] = "application/msgpack"
        request = await self._generate_request(text)
        async with (
            AsyncClient(
                base_url=self.api_base,
                timeout=self.timeout,
                proxy=self.proxy if self.proxy else None,
            ) as client,
            client.stream(
                "POST",
                "/tts",
                headers=self.headers,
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
            error_text = error_bytes.decode("utf-8", errors="replace")[:1024]
            raise Exception(
                f"Fish Audio API请求失败: 状态码 {response.status_code}, 响应内容: {error_text}"
            )
