from __future__ import annotations

import asyncio
import base64
import binascii
import json
import math
import uuid
import wave
from contextlib import suppress
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import (
    ConnectionClosed,
    InvalidHandshake,
    InvalidStatus,
    WebSocketException,
)

from astrbot.core.utils.astrbot_path import get_astrbot_temp_path

from ..entities import ProviderType
from ..provider import TTSProvider
from ..register import register_provider_adapter

_DEFAULT_API_BASE = "https://api.openai.com/v1"
_DEFAULT_MODEL = "gpt-realtime-2.1-mini"
_DEFAULT_VOICE = "alloy"
_DEFAULT_TIMEOUT = 20.0
_PCM_SAMPLE_RATE = 24000
_PCM_CHANNELS = 1
_PCM_SAMPLE_WIDTH = 2
_MAX_WS_MESSAGE_SIZE = 16 * 1024 * 1024
_WS_SCHEME_MAP = {
    "http": "ws",
    "https": "wss",
    "ws": "ws",
    "wss": "wss",
}
_VERBATIM_INSTRUCTIONS = (
    "You are a text-to-speech engine. Read the user's text aloud verbatim, "
    "word for word, in the original language. Do not answer, reply to, "
    "translate, summarize, paraphrase, or add any commentary before or after "
    "the text."
)


class OpenAIRealtimeTTSError(Exception):
    """Raised when OpenAI Realtime TTS cannot produce a complete WAV response."""


def _format_error_payload(payload: Any, secret: str) -> str:
    if not isinstance(payload, dict):
        return ""
    parts: list[str] = []
    err_type = payload.get("type")
    err_code = payload.get("code")
    err_message = payload.get("message")
    if isinstance(err_type, str) and err_type.strip():
        parts.append(err_type.strip())
    if isinstance(err_code, str) and err_code.strip():
        parts.append(err_code.strip())
    if isinstance(err_message, str) and err_message.strip():
        message = err_message.strip()
        if secret and secret in message:
            message = message.replace(secret, "[REDACTED]")
        parts.append(message)
    return ": ".join(parts)


@register_provider_adapter(
    "openai_realtime_tts_api",
    "OpenAI Realtime TTS API",
    provider_type=ProviderType.TEXT_TO_SPEECH,
)
class ProviderOpenAIRealtimeTTSAPI(TTSProvider):
    """OpenAI TTS provider backed by the GA Realtime WebSocket API."""

    def __init__(
        self,
        provider_config: dict,
        provider_settings: dict,
    ) -> None:
        super().__init__(provider_config, provider_settings)
        api_key = provider_config.get("api_key", "")
        if not isinstance(api_key, str):
            raise ValueError("OpenAI Realtime TTS api_key must be a string")
        self.chosen_api_key = api_key

        raw_api_base = str(provider_config.get("api_base") or "").strip()
        self.api_base = raw_api_base or _DEFAULT_API_BASE
        parsed_base = urlsplit(self.api_base)
        ws_scheme = _WS_SCHEME_MAP.get(parsed_base.scheme.lower())
        if not ws_scheme or not parsed_base.netloc:
            raise ValueError(f"Invalid OpenAI Realtime API base URL: {self.api_base!r}")
        base_path = parsed_base.path.rstrip("/")
        if not base_path.endswith("/realtime"):
            base_path = f"{base_path}/realtime"
        self._base_ws_url = urlunsplit(
            (ws_scheme, parsed_base.netloc, base_path, parsed_base.query, "")
        )

        model = str(provider_config.get("model") or "").strip() or _DEFAULT_MODEL
        self.set_model(model)
        self.voice = (
            str(provider_config.get("openai-realtime-tts-voice") or "").strip()
            or _DEFAULT_VOICE
        )
        self.proxy = str(provider_config.get("proxy") or "").strip() or None

        raw_timeout = provider_config.get("timeout", _DEFAULT_TIMEOUT)
        if isinstance(raw_timeout, bool):
            raise ValueError("timeout must be finite and greater than 0")
        if isinstance(raw_timeout, str):
            raw_timeout = raw_timeout.strip()
        self.timeout = (
            _DEFAULT_TIMEOUT if raw_timeout in ("", None) else float(raw_timeout)
        )
        if not math.isfinite(self.timeout) or self.timeout <= 0:
            raise ValueError("timeout must be finite and greater than 0")

        self._active_connections: set[ClientConnection] = set()

    async def _recv_event(self, ws: ClientConnection) -> dict[str, Any]:
        raw_message = await ws.recv()
        if not isinstance(raw_message, str):
            raise OpenAIRealtimeTTSError(
                "OpenAI Realtime TTS received a non-text WebSocket frame"
            )
        try:
            event = json.loads(raw_message)
        except json.JSONDecodeError as exc:
            raise OpenAIRealtimeTTSError(
                "OpenAI Realtime TTS received invalid JSON"
            ) from exc
        if not isinstance(event, dict):
            raise OpenAIRealtimeTTSError(
                "OpenAI Realtime TTS received a malformed server event"
            )
        if event.get("type") == "error":
            detail = _format_error_payload(event.get("error"), self.chosen_api_key)
            suffix = f": {detail}" if detail else ""
            raise OpenAIRealtimeTTSError(f"OpenAI Realtime TTS session error{suffix}")
        return event

    async def _wait_for_event(
        self, ws: ClientConnection, expected_type: str
    ) -> dict[str, Any]:
        while True:
            event = await self._recv_event(ws)
            if event.get("type") == expected_type:
                return event

    async def get_audio(self, text: str) -> str:
        """Synthesize text into a local WAV file via the OpenAI Realtime API.

        Args:
            text: Text to synthesize.

        Returns:
            Path to the completed WAV file.

        Raises:
            ValueError: If the text is blank.
            OpenAIRealtimeTTSError: If connection, session negotiation, timeout,
                audio completion, or WAV writing fails.
        """
        if not text or not text.strip():
            raise ValueError("OpenAI Realtime TTS text must not be blank")

        parsed_ws = urlsplit(self._base_ws_url)
        query_items = parse_qsl(parsed_ws.query, keep_blank_values=True)
        if not any(key == "model" for key, _ in query_items):
            query_items.append(("model", self.model_name))
        ws_url = urlunsplit(
            (
                parsed_ws.scheme,
                parsed_ws.netloc,
                parsed_ws.path,
                urlencode(query_items),
                "",
            )
        )
        user_agent = self.request_headers.get("User-Agent")
        additional_headers = {
            key: value
            for key, value in self.request_headers.items()
            if key.lower() != "user-agent"
        }
        if self.chosen_api_key and not any(
            key.lower() == "authorization" for key in additional_headers
        ):
            additional_headers["Authorization"] = f"Bearer {self.chosen_api_key}"

        pcm_audio = bytearray()
        sample_rate = _PCM_SAMPLE_RATE
        try:
            async with asyncio.timeout(self.timeout):
                async with connect(
                    ws_url,
                    additional_headers=additional_headers,
                    user_agent_header=user_agent,
                    proxy=self.proxy or True,
                    open_timeout=self.timeout,
                    close_timeout=min(self.timeout, 1.0),
                    max_size=_MAX_WS_MESSAGE_SIZE,
                ) as ws:
                    self._active_connections.add(ws)
                    try:
                        await self._wait_for_event(ws, "session.created")
                        await ws.send(
                            json.dumps(
                                {
                                    "type": "session.update",
                                    "session": {
                                        "type": "realtime",
                                        "output_modalities": ["audio"],
                                        "instructions": _VERBATIM_INSTRUCTIONS,
                                        "audio": {
                                            "output": {
                                                "format": {
                                                    "type": "audio/pcm",
                                                    "rate": _PCM_SAMPLE_RATE,
                                                },
                                                "voice": self.voice,
                                            }
                                        },
                                    },
                                },
                                ensure_ascii=False,
                            )
                        )
                        updated_event = await self._wait_for_event(
                            ws, "session.updated"
                        )
                        session_obj = updated_event.get("session")
                        if isinstance(session_obj, dict):
                            audio_obj = session_obj.get("audio")
                            output_obj = (
                                audio_obj.get("output")
                                if isinstance(audio_obj, dict)
                                else None
                            )
                            fmt_obj = (
                                output_obj.get("format")
                                if isinstance(output_obj, dict)
                                else None
                            )
                            if isinstance(fmt_obj, dict):
                                fmt_type = fmt_obj.get("type")
                                if fmt_type is not None and fmt_type != "audio/pcm":
                                    raise OpenAIRealtimeTTSError(
                                        "OpenAI Realtime TTS returned unsupported "
                                        f"output audio format: {fmt_type!r}"
                                    )
                                fmt_rate = fmt_obj.get("rate")
                                if fmt_rate is not None:
                                    if (
                                        isinstance(fmt_rate, bool)
                                        or not isinstance(fmt_rate, int)
                                        or fmt_rate <= 0
                                    ):
                                        raise OpenAIRealtimeTTSError(
                                            "OpenAI Realtime TTS returned invalid "
                                            f"PCM sample rate: {fmt_rate!r}"
                                        )
                                    sample_rate = fmt_rate

                        await ws.send(
                            json.dumps(
                                {
                                    "type": "conversation.item.create",
                                    "item": {
                                        "type": "message",
                                        "role": "user",
                                        "content": [
                                            {
                                                "type": "input_text",
                                                "text": text,
                                            }
                                        ],
                                    },
                                },
                                ensure_ascii=False,
                            )
                        )
                        await ws.send(
                            json.dumps(
                                {
                                    "type": "response.create",
                                    "response": {
                                        "output_modalities": ["audio"],
                                    },
                                },
                                ensure_ascii=False,
                            )
                        )

                        while True:
                            event = await self._recv_event(ws)
                            event_type = event.get("type")
                            if event_type == "response.output_audio.delta":
                                delta = event.get("delta")
                                if not isinstance(delta, str):
                                    raise OpenAIRealtimeTTSError(
                                        "OpenAI Realtime TTS received invalid audio delta"
                                    )
                                try:
                                    pcm_audio.extend(
                                        base64.b64decode(delta, validate=True)
                                    )
                                except (binascii.Error, ValueError) as exc:
                                    raise OpenAIRealtimeTTSError(
                                        "OpenAI Realtime TTS received invalid base64 "
                                        "audio data"
                                    ) from exc
                            elif event_type == "response.done":
                                response_obj = event.get("response")
                                if not isinstance(response_obj, dict):
                                    raise OpenAIRealtimeTTSError(
                                        "OpenAI Realtime TTS returned a malformed "
                                        "response.done event"
                                    )
                                status = response_obj.get("status")
                                if status != "completed":
                                    status_details = response_obj.get("status_details")
                                    detail = ""
                                    if isinstance(status_details, dict):
                                        detail = _format_error_payload(
                                            status_details.get("error"),
                                            self.chosen_api_key,
                                        )
                                        if not detail:
                                            reason = status_details.get("reason")
                                            if isinstance(reason, str) and reason:
                                                detail = reason
                                    suffix = f": {detail}" if detail else ""
                                    raise OpenAIRealtimeTTSError(
                                        "OpenAI Realtime TTS response did not "
                                        f"complete (status={status!r}){suffix}"
                                    )
                                break
                    finally:
                        self._active_connections.discard(ws)
        except TimeoutError as exc:
            raise OpenAIRealtimeTTSError(
                f"OpenAI Realtime TTS timed out after {self.timeout:g}s"
            ) from exc
        except InvalidStatus as exc:
            raise OpenAIRealtimeTTSError(
                "OpenAI Realtime TTS handshake failed with HTTP "
                f"{exc.response.status_code}"
            ) from exc
        except ConnectionClosed as exc:
            raise OpenAIRealtimeTTSError(
                "OpenAI Realtime TTS connection closed before audio completed"
            ) from exc
        except (InvalidHandshake, WebSocketException, OSError) as exc:
            raise OpenAIRealtimeTTSError(
                "OpenAI Realtime TTS connection failed"
            ) from exc

        if not pcm_audio:
            raise OpenAIRealtimeTTSError(
                "OpenAI Realtime TTS completed without audio output"
            )
        if len(pcm_audio) % _PCM_SAMPLE_WIDTH != 0:
            raise OpenAIRealtimeTTSError(
                "OpenAI Realtime TTS returned incomplete PCM16 audio"
            )

        temp_dir = Path(get_astrbot_temp_path())
        temp_dir.mkdir(parents=True, exist_ok=True)
        output_path = temp_dir / f"openai_realtime_tts_api_{uuid.uuid4().hex}.wav"
        completed = False
        try:
            with output_path.open("wb") as raw_file:
                with wave.open(raw_file, "wb") as wav_file:
                    wav_file.setnchannels(_PCM_CHANNELS)
                    wav_file.setsampwidth(_PCM_SAMPLE_WIDTH)
                    wav_file.setframerate(sample_rate)
                    wav_file.writeframes(pcm_audio)
            completed = True
        except OSError as exc:
            raise OpenAIRealtimeTTSError(
                "Failed to write OpenAI Realtime TTS WAV output"
            ) from exc
        finally:
            if not completed:
                with suppress(OSError):
                    output_path.unlink(missing_ok=True)

        return str(output_path)

    async def terminate(self) -> None:
        """Close any active Realtime WebSocket connections."""
        connections = list(self._active_connections)
        self._active_connections.clear()
        for ws in connections:
            with suppress(Exception):
                await ws.close()
