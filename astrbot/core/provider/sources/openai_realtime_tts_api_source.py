from __future__ import annotations

import asyncio
import base64
import binascii
import ipaddress
import json
import logging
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
from websockets.uri import parse_uri

from astrbot import logger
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
# Cap streamed PCM16 output at 128 MiB (~46 minutes at 24 kHz mono PCM16).
_MAX_AUDIO_BYTES = 128 * 1024 * 1024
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


_WS_LOGGER = logging.getLogger("astrbot.openai_realtime_tts.ws")
_WS_LOGGER.setLevel(logging.WARNING)


class OpenAIRealtimeTTSError(Exception):
    """Raised when OpenAI Realtime TTS cannot produce a complete WAV response."""


class _SameOriginConnect(connect):
    """WebSocket connector that refuses cross-origin redirects."""

    def process_redirect(self, exc: Exception) -> Exception | str:
        result = super().process_redirect(exc)
        if isinstance(result, str):
            old_uri = parse_uri(self.uri)
            new_uri = parse_uri(result)
            if (old_uri.secure, old_uri.host, old_uri.port) != (
                new_uri.secure,
                new_uri.host,
                new_uri.port,
            ):
                # Return the original InvalidStatus so credentials in
                # additional_headers are never forwarded to another origin.
                return exc
        return result


def _redact_secrets(text: str, secrets: tuple[str, ...]) -> str:
    redacted = text
    for secret in secrets:
        if secret and secret in redacted:
            redacted = redacted.replace(secret, "[REDACTED]")
    return redacted


def _format_error_payload(payload: Any, secrets: tuple[str, ...]) -> str:
    if not isinstance(payload, dict):
        return ""
    parts: list[str] = []
    for field in ("type", "code", "message"):
        value = payload.get(field)
        if isinstance(value, str) and value.strip():
            parts.append(_redact_secrets(value.strip(), secrets))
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
        hostname = (parsed_base.hostname or "").strip().lower()
        if not ws_scheme or not parsed_base.netloc or not hostname:
            raise ValueError("Invalid OpenAI Realtime API base URL")
        if ws_scheme == "ws":
            is_loopback = hostname == "localhost"
            if not is_loopback:
                try:
                    is_loopback = ipaddress.ip_address(hostname).is_loopback
                except ValueError:
                    is_loopback = False
            if not is_loopback:
                logger.warning(
                    "[OpenAI Realtime TTS] Connecting to non-loopback host %r "
                    "over plaintext ws://; use https:// or wss:// when "
                    "crossing untrusted networks.",
                    hostname,
                )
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

        secrets: list[str] = []
        if self.chosen_api_key:
            secrets.append(self.chosen_api_key)
        for header_name, header_value in self.request_headers.items():
            if header_name.lower() == "authorization" and header_value.strip():
                raw_auth = header_value.strip()
                secrets.append(raw_auth)
                if raw_auth.lower().startswith("bearer "):
                    token = raw_auth[7:].strip()
                    if token:
                        secrets.append(token)
        # Redact longer values before shorter substrings.
        self._redacted_secrets = tuple(sorted(set(secrets), key=len, reverse=True))
        self._active_connections: set[ClientConnection] = set()
        self._pending_handshakes: set[asyncio.Task[ClientConnection]] = set()
        self._terminated = False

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
            detail = _format_error_payload(event.get("error"), self._redacted_secrets)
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
        if self._terminated:
            raise OpenAIRealtimeTTSError("OpenAI Realtime TTS provider is terminated")

        parsed_ws = urlsplit(self._base_ws_url)
        query_items = [
            (key, value)
            for key, value in parse_qsl(parsed_ws.query, keep_blank_values=True)
            if key != "model"
        ]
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

        temp_dir = Path(get_astrbot_temp_path())
        output_path = temp_dir / f"openai_realtime_tts_api_{uuid.uuid4().hex}.wav"
        raw_file = None
        wav_file: wave.Wave_write | None = None
        sample_rate = _PCM_SAMPLE_RATE
        total_pcm_bytes = 0
        trailing_byte = b""
        completed = False

        try:
            try:
                async with asyncio.timeout(self.timeout):
                    connector = _SameOriginConnect(
                        ws_url,
                        additional_headers=additional_headers,
                        user_agent_header=user_agent,
                        proxy=self.proxy or True,
                        open_timeout=self.timeout,
                        close_timeout=min(self.timeout, 1.0),
                        max_size=_MAX_WS_MESSAGE_SIZE,
                        logger=_WS_LOGGER,
                    )
                    handshake_task = asyncio.create_task(connector.__aenter__())
                    self._pending_handshakes.add(handshake_task)
                    ws_assigned = False
                    try:
                        ws = await handshake_task
                        ws_assigned = True
                    except asyncio.CancelledError:
                        current_task = asyncio.current_task()
                        if self._terminated and (
                            current_task is None or current_task.cancelling() == 0
                        ):
                            raise OpenAIRealtimeTTSError(
                                "OpenAI Realtime TTS provider is terminated"
                            ) from None
                        raise
                    finally:
                        self._pending_handshakes.discard(handshake_task)
                        if not handshake_task.done():
                            handshake_task.cancel()
                            with suppress(asyncio.CancelledError, Exception):
                                await handshake_task
                        elif (
                            not ws_assigned
                            and not handshake_task.cancelled()
                            and handshake_task.exception() is None
                        ):
                            with suppress(Exception):
                                await handshake_task.result().close()

                    self._active_connections.add(ws)
                    try:
                        # terminate() may run while the handshake is finishing.
                        if self._terminated:
                            raise OpenAIRealtimeTTSError(
                                "OpenAI Realtime TTS provider is terminated"
                            )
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
                                    safe_type = _redact_secrets(
                                        repr(fmt_type), self._redacted_secrets
                                    )
                                    raise OpenAIRealtimeTTSError(
                                        "OpenAI Realtime TTS returned unsupported "
                                        f"output audio format: {safe_type}"
                                    )
                                fmt_rate = fmt_obj.get("rate")
                                if fmt_rate is not None:
                                    if (
                                        isinstance(fmt_rate, bool)
                                        or not isinstance(fmt_rate, int)
                                        or fmt_rate <= 0
                                    ):
                                        safe_rate = _redact_secrets(
                                            repr(fmt_rate), self._redacted_secrets
                                        )
                                        raise OpenAIRealtimeTTSError(
                                            "OpenAI Realtime TTS returned invalid "
                                            f"PCM sample rate: {safe_rate}"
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
                                        "OpenAI Realtime TTS received invalid "
                                        "audio delta"
                                    )
                                try:
                                    decoded = base64.b64decode(delta, validate=True)
                                except (binascii.Error, ValueError) as exc:
                                    raise OpenAIRealtimeTTSError(
                                        "OpenAI Realtime TTS received invalid "
                                        "base64 audio data"
                                    ) from exc
                                if not decoded:
                                    continue
                                total_pcm_bytes += len(decoded)
                                if total_pcm_bytes > _MAX_AUDIO_BYTES:
                                    raise OpenAIRealtimeTTSError(
                                        "OpenAI Realtime TTS audio exceeded "
                                        f"maximum size ({_MAX_AUDIO_BYTES} bytes)"
                                    )
                                chunk = trailing_byte + decoded
                                even_len = len(chunk) - (len(chunk) % _PCM_SAMPLE_WIDTH)
                                trailing_byte = chunk[even_len:]
                                if even_len:
                                    try:
                                        if wav_file is None:
                                            temp_dir.mkdir(parents=True, exist_ok=True)
                                            raw_file = output_path.open("wb")
                                            wav_file = wave.open(raw_file, "wb")
                                            wav_file.setnchannels(_PCM_CHANNELS)
                                            wav_file.setsampwidth(_PCM_SAMPLE_WIDTH)
                                            wav_file.setframerate(sample_rate)
                                        wav_file.writeframes(chunk[:even_len])
                                    except (OSError, wave.Error) as exc:
                                        raise OpenAIRealtimeTTSError(
                                            "Failed to write OpenAI Realtime TTS "
                                            "WAV output"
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
                                            self._redacted_secrets,
                                        )
                                        if not detail:
                                            reason = status_details.get("reason")
                                            if (
                                                isinstance(reason, str)
                                                and reason.strip()
                                            ):
                                                detail = _redact_secrets(
                                                    reason.strip(),
                                                    self._redacted_secrets,
                                                )
                                    safe_status = _redact_secrets(
                                        repr(status), self._redacted_secrets
                                    )
                                    suffix = f": {detail}" if detail else ""
                                    raise OpenAIRealtimeTTSError(
                                        "OpenAI Realtime TTS response did not "
                                        f"complete (status={safe_status}){suffix}"
                                    )
                                break
                    finally:
                        self._active_connections.discard(ws)
                        with suppress(Exception):
                            await ws.close()
            except TimeoutError:
                raise OpenAIRealtimeTTSError(
                    f"OpenAI Realtime TTS timed out after {self.timeout:g}s"
                ) from None
            except InvalidStatus as exc:
                raise OpenAIRealtimeTTSError(
                    "OpenAI Realtime TTS handshake failed with HTTP "
                    f"{exc.response.status_code}"
                ) from None
            except ConnectionClosed as exc:
                # Do not chain: the close reason is server-controlled and may
                # echo credentials into formatted tracebacks.
                close_frame = exc.rcvd
                close_detail = ""
                if close_frame is not None:
                    safe_reason = _redact_secrets(
                        close_frame.reason, self._redacted_secrets
                    )
                    close_detail = f" (code={close_frame.code}, reason={safe_reason!r})"
                raise OpenAIRealtimeTTSError(
                    "OpenAI Realtime TTS connection closed before audio "
                    f"completed{close_detail}"
                ) from None
            except (InvalidHandshake, WebSocketException, OSError) as exc:
                # Do not chain: proxy/handshake exceptions can embed credentials
                # from proxy URLs or server headers into formatted tracebacks.
                raise OpenAIRealtimeTTSError(
                    f"OpenAI Realtime TTS connection failed ({type(exc).__name__})"
                ) from None

            if total_pcm_bytes == 0:
                raise OpenAIRealtimeTTSError(
                    "OpenAI Realtime TTS completed without audio output"
                )
            if trailing_byte:
                raise OpenAIRealtimeTTSError(
                    "OpenAI Realtime TTS returned incomplete PCM16 audio"
                )

            try:
                if wav_file is not None:
                    wav_file.close()
                    wav_file = None
                if raw_file is not None:
                    raw_file.close()
                    raw_file = None
            except (OSError, wave.Error) as exc:
                raise OpenAIRealtimeTTSError(
                    "Failed to finalize OpenAI Realtime TTS WAV output"
                ) from exc

            completed = True
            return str(output_path)
        finally:
            if wav_file is not None:
                with suppress(OSError, wave.Error):
                    wav_file.close()
            if raw_file is not None:
                with suppress(OSError):
                    raw_file.close()
            if not completed:
                with suppress(OSError):
                    output_path.unlink(missing_ok=True)

    async def terminate(self) -> None:
        """Close active Realtime WebSocket connections and reject new syntheses."""
        self._terminated = True
        handshakes = list(self._pending_handshakes)
        self._pending_handshakes.clear()
        for task in handshakes:
            task.cancel()
        connections = list(self._active_connections)
        self._active_connections.clear()
        for ws in connections:
            with suppress(Exception):
                await ws.close()
