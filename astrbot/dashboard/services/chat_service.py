from __future__ import annotations

import asyncio
import json
import os
import re
import sqlite3
import uuid
from collections.abc import AsyncIterator
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path, PurePosixPath
from typing import Any

from astrbot.core import logger
from astrbot.core.core_lifecycle import AstrBotCoreLifecycle
from astrbot.core.db import BaseDatabase
from astrbot.core.db.conversation import ContextUnavailableError
from astrbot.core.platform.message_type import MessageType
from astrbot.core.platform.sources.webchat.message_parts_helper import (
    build_webchat_message_parts,
    create_attachment_part_from_existing_file,
    resolve_view,
    strip_message_parts_path_fields,
    webchat_message_parts_have_content,
)
from astrbot.core.platform.sources.webchat.request_flags import (
    resolve_webchat_request_flags,
)
from astrbot.core.platform.sources.webchat.webchat_queue_mgr import webchat_queue_mgr
from astrbot.core.provider.entities import ProviderType
from astrbot.core.storage import sp
from astrbot.core.utils.active_event_registry import active_event_registry
from astrbot.core.utils.astrbot_path import (
    get_astrbot_data_path,
    get_astrbot_system_tmp_path,
)
from astrbot.core.utils.datetime_utils import generate_timestamp_id, to_utc_isoformat
from astrbot.core.utils.event_id import new_event_id
from astrbot.core.utils.media_utils import (
    MEDIA_MIME_EXTENSIONS,
    convert_audio_to_wav,
    detect_image_mime_type_async,
)
from astrbot.core.utils.upload import UploadTooLargeError, save_upload_stream
from astrbot.dashboard.services.chunked_upload_service import (
    ChunkedUploadError,
    ChunkedUploadService,
)

SSE_HEARTBEAT = ": heartbeat\n\n"
CHAT_RUN_SUBSCRIBER_QUEUE_SIZE = 256
# Uploaded chat attachments larger than this are rejected.
MAX_UPLOAD_FILE_SIZE_MB = 512
MAX_UPLOAD_FILE_SIZE_BYTES = MAX_UPLOAD_FILE_SIZE_MB * 1024 * 1024
WEBCHAT_IMAGE_MIME_TYPES = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".gif": "image/gif",
    ".webp": "image/webp",
}
# Audio attachments keep the container they were written with (MP3 is no longer
# transcoded to WAV), so the served Content-Type follows the extension.
WEBCHAT_AUDIO_MIME_TYPES = {
    ".aac": "audio/aac",
    ".amr": "audio/amr",
    ".flac": "audio/flac",
    ".mp3": "audio/mpeg",
    ".ogg": "audio/ogg",
    ".opus": "audio/opus",
    ".silk": "audio/silk",
    ".wav": "audio/wav",
}


def sanitize_upload_filename(filename: str | None) -> str:
    if not filename:
        return generate_timestamp_id()
    normalized = filename.replace("\\", "/")
    name = PurePosixPath(normalized).name.replace("\x00", "").strip()
    if name in ("", ".", ".."):
        return generate_timestamp_id()
    return name


def unique_attachment_filename(filename: str) -> str:
    # Pasted screenshots are all named "image.png", so prefix the stored name
    # to keep uploads apart, and stay within the 255-byte filename limit.
    prefix = f"{generate_timestamp_id()}_"
    budget = 255 - len(prefix.encode())
    stem, suffix = os.path.splitext(filename)
    if len(suffix.encode()) >= budget:
        stem, suffix = filename, ""
    stem = stem.encode()[: budget - len(suffix.encode())].decode(errors="ignore")
    return f"{prefix}{stem}{suffix}"


class LocalUploadFile:
    """Adapt a merged local file to the upload contract save_uploaded_file() consumes.

    Mirrors UploadFileAdapter (api/multipart.py) but sources bytes from a
    local path; save() moves the file so the chunked-upload merge result
    lands in the attachments directory without a second full copy.
    """

    def __init__(self, path: Path, filename: str, content_type: str | None) -> None:
        self._path = path
        self.filename = filename
        self.content_type = content_type
        self.headers: dict = {}
        self.content_length = path.stat().st_size

    async def save(
        self, destination: str | Path, *, max_bytes: int | None = None
    ) -> int:
        if max_bytes is not None and self.content_length > max_bytes:
            raise UploadTooLargeError(max_bytes)
        await asyncio.to_thread(os.replace, self._path, destination)
        return self.content_length


def normalize_reasoning_message_parts(
    message_parts: list[dict] | None,
    reasoning: str = "",
) -> list[dict]:
    parts: list[dict] = []
    for part in message_parts or []:
        if not isinstance(part, dict):
            continue
        copied = dict(part)
        if copied.get("type") == "reasoning":
            copied = {"type": "think", "think": copied.get("text", "")}
        parts.append(copied)
    if reasoning and not any(part.get("type") == "think" for part in parts):
        parts.insert(0, {"type": "think", "think": reasoning})
    return parts


def extract_reasoning_from_message_parts(message_parts: list[dict]) -> str:
    reasoning_parts: list[str] = []
    for part in message_parts:
        if part.get("type") != "think":
            continue
        think = part.get("think")
        if isinstance(think, str) and think:
            reasoning_parts.append(think)
    return "".join(reasoning_parts)


def collect_plain_text_from_message_parts(message_parts: list[dict]) -> str:
    text_parts: list[str] = []
    for part in message_parts:
        if part.get("type") != "plain":
            continue
        text = part.get("text")
        if isinstance(text, str) and text:
            text_parts.append(text)
    return "".join(text_parts)


def build_bot_history_content(
    message_parts: list[dict],
    *,
    agent_stats: dict | None = None,
    refs: dict | None = None,
    include_reasoning_field: bool = True,
) -> dict[str, Any]:
    normalized_parts = normalize_reasoning_message_parts(message_parts)
    content: dict[str, Any] = {"type": "bot", "message": normalized_parts}
    reasoning = extract_reasoning_from_message_parts(normalized_parts)
    if reasoning and include_reasoning_field:
        content["reasoning"] = reasoning
    if agent_stats:
        content["agent_stats"] = agent_stats
    if refs:
        content["refs"] = refs
    return content


class BotMessageAccumulator:
    """Collect the bot output of one turn as WebChat history message parts.

    A tool call takes its place in ``parts`` when it starts and is completed in
    place when its result arrives, so later parts (such as an approval card)
    stay after it. ``record`` is the turn's history record once first saved;
    later saves update it, so a turn is one history entry.
    """

    def __init__(self) -> None:
        self.parts: list[dict] = []
        self.pending_text = ""
        self._plain_streaming = True
        self.pending_tool_calls: dict[str, dict] = {}
        self.record = None

    def has_content(self) -> bool:
        return bool(self.parts or self.pending_text or self.pending_tool_calls)

    def add_plain(
        self,
        result_text: str,
        *,
        chain_type: str | None,
        streaming: bool,
    ) -> str:
        """Accumulate a plain frame and return the text to send to subscribers.

        Args:
            result_text: Text or serialized tool payload.
            chain_type: Optional reasoning or tool event type.
            streaming: Whether this frame is an incremental text chunk.

        Returns:
            The frame text, including a paragraph break when a stream follows
            standalone text. Subscribers can then render it after reconnecting.
        """
        if chain_type == "tool_call":
            self._flush_pending_text()
            self._store_tool_call(result_text)
            return result_text

        if chain_type == "tool_call_result":
            self._flush_pending_text()
            self._store_tool_call_result(result_text)
            return result_text

        if chain_type == "reasoning":
            self._flush_pending_text()
            self._append_think_part(result_text)
            return result_text

        if not result_text:
            return result_text
        separator = ""
        if not streaming or not self._plain_streaming:
            self._flush_pending_text()
            if self.parts and self.parts[-1].get("type") == "plain":
                separator = "\n\n"
        self.pending_text += separator + result_text
        self._plain_streaming = streaming
        return separator + result_text if streaming else result_text

    def add_part(self, part: dict | None) -> None:
        """Append a structured non-text message part.

        Args:
            part: WebChat message part ready for history storage.
        """
        if not part:
            return
        self._flush_pending_text()
        self.parts.append(part)

    def build_message_parts(self, *, final: bool = False) -> list[dict]:
        """Return the message parts collected so far.

        Args:
            final: Whether the turn is over. Tool calls that never returned are
                then marked ``unknown``: whether their side effects happened
                (stop, timeout, or a failure mid-call) cannot be known.

        Returns:
            The message parts, including running tool calls.
        """
        self._flush_pending_text()
        if final:
            for tool_call in self.pending_tool_calls.values():
                tool_call["phase"] = "unknown"
            self.pending_tool_calls = {}
        return self.parts

    def plain_text(self) -> str:
        return collect_plain_text_from_message_parts(self.build_message_parts())

    def reasoning_text(self) -> str:
        return extract_reasoning_from_message_parts(self.build_message_parts())

    def _flush_pending_text(self) -> None:
        if not self.pending_text:
            return

        if self.parts and self.parts[-1].get("type") == "plain":
            last_text = self.parts[-1].get("text")
            self.parts[-1]["text"] = f"{last_text or ''}{self.pending_text}"
        else:
            self.parts.append({"type": "plain", "text": self.pending_text})
        self.pending_text = ""

    def _append_think_part(self, text: str) -> None:
        if not text:
            return

        if self.parts and self.parts[-1].get("type") == "think":
            last_text = self.parts[-1].get("think")
            self.parts[-1]["think"] = f"{last_text or ''}{text}"
        else:
            self.parts.append({"type": "think", "think": text})

    def _store_tool_call(self, result_text: str) -> None:
        tool_call = self._parse_json_object(result_text)
        if not tool_call:
            return
        tool_call_id = str(tool_call.get("id") or "")
        if not tool_call_id:
            return
        existing = self.pending_tool_calls.get(tool_call_id)
        if existing is not None:
            existing.update(tool_call)
        else:
            self.pending_tool_calls[tool_call_id] = tool_call
            self.parts.append({"type": "tool_call", "tool_calls": [tool_call]})

    def _store_tool_call_result(self, result_text: str) -> None:
        tool_result = self._parse_json_object(result_text)
        if not tool_result:
            return

        tool_call_id = str(tool_result.get("id") or "")
        if not tool_call_id:
            return

        tool_call = self.pending_tool_calls.pop(tool_call_id, None)
        if tool_call is None:
            # A result without a known call is stored on its own.
            tool_call = {"id": tool_call_id}
            self.parts.append({"type": "tool_call", "tool_calls": [tool_call]})
        tool_call["result"] = tool_result.get("result")
        tool_call["finished_ts"] = tool_result.get("ts")

    @staticmethod
    def _parse_json_object(raw_text: str) -> dict | None:
        try:
            parsed = json.loads(raw_text)
        except json.JSONDecodeError:
            return None
        return parsed if isinstance(parsed, dict) else None


def extract_web_search_refs(accumulated_text: str, accumulated_parts: list) -> dict:
    supported = [
        "web_search_baidu",
        "web_search_tavily",
        "web_search_bocha",
        "web_search_brave",
        "web_search_deepseek",
        "web_search_serpapi",
        "news_search_serpapi",
        "image_search_serpapi",
        "finance_search_serpapi",
        "scholar_search_serpapi",
    ]
    web_search_results = {}
    tool_call_parts = [
        p
        for p in accumulated_parts
        if p.get("type") == "tool_call" and p.get("tool_calls")
    ]

    for part in tool_call_parts:
        for tool_call in part["tool_calls"]:
            if tool_call.get("name") not in supported or not tool_call.get("result"):
                continue
            try:
                result_data = json.loads(tool_call["result"])
                for item in result_data.get("results", []):
                    if idx := item.get("index"):
                        web_search_results[idx] = {
                            "url": item.get("url"),
                            "title": item.get("title"),
                            "snippet": item.get("snippet"),
                        }
            except (json.JSONDecodeError, KeyError):
                pass

    if not web_search_results:
        return {}

    ref_indices = {m.strip() for m in re.findall(r"<ref>(.*?)</ref>", accumulated_text)}
    used_refs = []
    for ref_index in ref_indices:
        if ref_index not in web_search_results:
            continue
        payload = {"index": ref_index, **web_search_results[ref_index]}
        if favicon := sp.temporary_cache.get("_ws_favicon", {}).get(payload["url"]):
            payload["favicon"] = favicon
        used_refs.append(payload)

    return {"used": used_refs} if used_refs else {}


def sanitize_message_content(content: dict) -> dict:
    if not isinstance(content, dict):
        raise ValueError("Missing key: content")

    normalized = deepcopy(content)
    message_type = normalized.get("type")
    if message_type not in {"user", "bot"}:
        raise ValueError("Invalid key: content.type")

    message_parts = normalized.get("message")
    if not isinstance(message_parts, list):
        raise ValueError("Missing key: content.message")
    normalized["message"] = strip_message_parts_path_fields(message_parts)
    return normalized


def extract_platform_message_text(content: dict | None) -> str:
    if not isinstance(content, dict):
        return ""
    message_parts = content.get("message")
    if not isinstance(message_parts, list):
        return ""
    texts: list[str] = []
    for part in message_parts:
        if isinstance(part, dict) and part.get("type") == "plain":
            text = part.get("text")
            if isinstance(text, str):
                texts.append(text)
    return "".join(texts)


def build_webchat_unified_msg_origin(session) -> str:
    message_type = (
        MessageType.GROUP_MESSAGE.value
        if session.is_group
        else MessageType.FRIEND_MESSAGE.value
    )
    return (
        f"{session.platform_id}:{message_type}:"
        f"{session.platform_id}!{session.creator}!{session.session_id}"
    )


def build_thread_unified_msg_origin(creator: str, thread_id: str) -> str:
    return f"webchat:{MessageType.FRIEND_MESSAGE.value}:webchat!{creator}!{thread_id}"


def serialize_thread(thread) -> dict:
    from astrbot.core.utils.datetime_utils import to_utc_isoformat

    return {
        "thread_id": thread.thread_id,
        "parent_session_id": thread.parent_session_id,
        "parent_message_id": thread.parent_message_id,
        "base_event_id": thread.base_event_id,
        "selected_text": thread.selected_text,
        "created_at": to_utc_isoformat(thread.created_at),
        "updated_at": to_utc_isoformat(thread.updated_at),
    }


def serialize_history_entry(history) -> dict:
    """Serialize a PlatformMessageHistory record with UTC-aware timestamps.

    Args:
        history: A PlatformMessageHistory instance. Must not be None.

    Returns:
        Dict with all model fields plus created_at/updated_at serialized as
        UTC-aware ISO strings (e.g. ``2026-07-06T04:00:00+00:00``).
    """
    return {
        **history.model_dump(),
        "created_at": to_utc_isoformat(history.created_at),
        "updated_at": to_utc_isoformat(history.updated_at),
    }


def extract_attachment_ids(history_list) -> list[str]:
    attachment_ids = []
    for history in history_list:
        content = history.content
        if not content or "message" not in content:
            continue
        message_parts = content.get("message", [])
        for part in message_parts:
            if isinstance(part, dict) and "attachment_id" in part:
                attachment_ids.append(part["attachment_id"])
    return attachment_ids


class ChatServiceError(Exception):
    pass


@dataclass(slots=True)
class ChatRunState:
    """State owned by a WebChat generation independently of its subscribers."""

    run_id: str
    username: str
    session_id: str
    turn_id: str
    platform_history_id: str
    back_queue: asyncio.Queue
    user_message_created_at: datetime | None = None
    subscribers: set[asyncio.Queue] = field(default_factory=set)
    message_parts: list[dict] = field(default_factory=list)
    agent_stats: dict = field(default_factory=dict)
    refs: dict = field(default_factory=dict)
    revision: int = 0
    status: str = "running"
    task: asyncio.Task[None] | None = None


class ChatService:
    async def get_chat_view(self, username: str, view_id: str):
        """Authorize a live view against its source message and session config.

        Args:
            username: Authenticated user.
            view_id: Requested card instance.

        Returns:
            The persisted record, owning plugin, declaration, and entry path.

        Raises:
            ViewError: If the source or plugin is no longer accessible.
        """
        from astrbot.core.message.interactive_ui import ViewError, view_store

        record = await asyncio.to_thread(view_store.get, view_id)
        if record["platform_id"] != "webchat" or record["owner"] != username:
            raise ViewError("FORBIDDEN", "This view is not accessible.")
        if record["history_platform_id"] == "webchat_thread":
            session = await self.db.get_webchat_thread_by_id(record["session_id"])
            umo = build_thread_unified_msg_origin(username, record["session_id"])
        else:
            session = await self.db.get_platform_session_by_id(record["session_id"])
            umo = build_webchat_unified_msg_origin(session) if session else ""
        if not session or session.creator != username:
            raise ViewError(
                "VIEW_UNAVAILABLE", "The source conversation is unavailable."
            )
        if record["message_id"]:
            message = await self.db.get_platform_message_history_by_id(
                int(record["message_id"])
            )
            if (
                not message
                or not message.is_active
                or message.user_id != record["session_id"]
                or message.platform_id != record["history_platform_id"]
            ):
                raise ViewError(
                    "VIEW_UNAVAILABLE", "The source message is unavailable."
                )
            if not any(
                part.get("type") == "view" and part.get("id") == view_id
                for part in message.content.get("message", [])
            ):
                raise ViewError("VIEW_UNAVAILABLE", "The source card was removed.")
        elif record["run_id"] not in self.chat_runs:
            raise ViewError("VIEW_UNAVAILABLE", "The source message is unavailable.")
        plugin, spec, entry = resolve_view(
            record["module"], record["name"], record["version"]
        )
        config = self.core_lifecycle.plugin_manager.context.get_config(umo=umo)
        enabled = config.get("plugin_set", ["*"])
        if plugin.name in config.get("disabled_plugins", []) or (
            "*" not in enabled and plugin.name not in enabled
        ):
            raise ViewError(
                "FORBIDDEN", "This plugin is unavailable in this conversation."
            )
        return record, plugin, spec, entry

    def __init__(
        self,
        db: BaseDatabase,
        core_lifecycle: AstrBotCoreLifecycle,
    ) -> None:
        self.db = db
        self.core_lifecycle = core_lifecycle
        self.attachments_dir = os.path.join(get_astrbot_data_path(), "attachments")
        self.webchat_img_dir = os.path.join(get_astrbot_data_path(), "webchat", "imgs")
        os.makedirs(self.attachments_dir, exist_ok=True)

        self.conv_mgr = core_lifecycle.conversation_manager
        self.platform_history_mgr = core_lifecycle.platform_message_history_manager
        self.umop_config_router = core_lifecycle.umop_config_router
        self.running_convs: dict[str, bool] = {}
        self.chat_runs: dict[str, ChatRunState] = {}
        self.chat_runs_by_session: dict[str, set[str]] = {}

        self.chunked_uploads = ChunkedUploadService(
            os.path.join(get_astrbot_data_path(), "webchat", ".chunks")
        )

    async def build_user_message_parts(self, message: str | list) -> list[dict]:
        return await build_webchat_message_parts(
            message,
            get_attachment_by_id=self.db.get_attachment_by_id,
            strict=False,
        )

    async def create_attachment_from_file(
        self, filename: str, attach_type: str, display_name: str | None = None
    ) -> dict | None:
        return await create_attachment_part_from_existing_file(
            filename,
            attach_type=attach_type,
            insert_attachment=self.db.insert_attachment,
            attachments_dir=self.attachments_dir,
            fallback_dirs=[self.webchat_img_dir],
            display_name=display_name,
        )

    async def resolve_webchat_file(
        self, filename: str | None
    ) -> tuple[str, str | None]:
        if not filename:
            raise ChatServiceError("Missing key: filename")

        safe_name = os.path.basename(filename)
        attachments_dir = Path(self.attachments_dir).resolve(strict=False)
        file_path = (attachments_dir / safe_name).resolve(strict=False)
        file_root = attachments_dir

        if not file_path.exists():
            webchat_img_dir = Path(self.webchat_img_dir).resolve(strict=False)
            webchat_file_path = (webchat_img_dir / safe_name).resolve(strict=False)
            if webchat_file_path.exists():
                file_path = webchat_file_path
                file_root = webchat_img_dir

        if not file_path.is_relative_to(file_root):
            raise ChatServiceError("Invalid file path")
        if not file_path.exists():
            raise ChatServiceError("File access error")

        filename_ext = file_path.suffix.lower()
        if filename_ext in WEBCHAT_AUDIO_MIME_TYPES:
            return str(file_path), WEBCHAT_AUDIO_MIME_TYPES[filename_ext]
        if filename_ext in WEBCHAT_IMAGE_MIME_TYPES:
            return str(file_path), WEBCHAT_IMAGE_MIME_TYPES[filename_ext]
        return str(file_path), None

    async def resolve_webchat_file_from_dashboard_query(
        self,
        filename: str | None,
    ) -> tuple[str, str | None]:
        return await self.resolve_webchat_file(filename)

    async def resolve_attachment_file(
        self,
        attachment_id: str | None,
    ) -> tuple[str, str | None]:
        if not attachment_id:
            raise ChatServiceError("Missing key: attachment_id")

        attachment = await self.db.get_attachment_by_id(attachment_id)
        if not attachment:
            raise ChatServiceError("Attachment not found")

        file_path = Path(attachment.path).resolve(strict=False)
        if not file_path.exists():
            raise ChatServiceError("File access error")
        return str(file_path), attachment.mime_type

    async def resolve_attachment_file_from_dashboard_query(
        self,
        attachment_id: str | None,
    ) -> tuple[str, str | None]:
        return await self.resolve_attachment_file(attachment_id)

    async def transcribe_audio(self, file, provider_id: str = "") -> dict:
        """Transcribe a temporary recording without creating a chat message.

        Args:
            file: Uploaded audio with an asynchronous read interface.
            provider_id: Configured STT provider ID, or empty for the first provider.

        Returns:
            Recognized text and the provider ID used for transcription.

        Raises:
            ChatServiceError: If the provider, recording, or transcription is invalid.
        """
        providers = self.core_lifecycle.provider_manager.stt_provider_insts
        provider = (
            next((item for item in providers if item.meta().id == provider_id), None)
            if provider_id
            else next(iter(providers), None)
        )
        if provider is None:
            raise ChatServiceError(
                "No available STT provider"
                if not provider_id
                else "STT provider is unavailable"
            )
        if not (file.content_type or "").startswith("audio/"):
            raise ChatServiceError("An audio recording is required")

        temp_dir = Path(get_astrbot_system_tmp_path())
        temp_dir.mkdir(parents=True, exist_ok=True)
        recording_id = uuid.uuid4().hex
        source = temp_dir / f"transcription_{recording_id}.audio"
        wav = temp_dir / f"transcription_{recording_id}.wav"
        try:
            size = await save_upload_stream(file, source, max_bytes=25 * 1024 * 1024)
            if not size:
                raise ChatServiceError("Recording is empty")
            await convert_audio_to_wav(
                str(source), str(wav), sample_rate=16000, channels=1
            )
            text = await asyncio.wait_for(provider.get_text(str(wav)), timeout=120)
            if not isinstance(text, str) or not text.strip():
                raise ChatServiceError("No speech was recognized")
            return {"text": text.strip(), "provider_id": provider.meta().id}
        except UploadTooLargeError as exc:
            raise ChatServiceError("Recording exceeds the 25 MB limit") from exc
        except TimeoutError as exc:
            raise ChatServiceError("Audio transcription timed out") from exc
        except ChatServiceError:
            raise
        except Exception as exc:
            logger.exception("Audio transcription failed")
            raise ChatServiceError("Audio transcription failed") from exc
        finally:
            source.unlink(missing_ok=True)
            wav.unlink(missing_ok=True)

    async def save_uploaded_file(self, file) -> dict:
        if (file.content_length or 0) > MAX_UPLOAD_FILE_SIZE_BYTES:
            raise ChatServiceError(
                f"File too large (limit {MAX_UPLOAD_FILE_SIZE_MB} MB)"
            )
        filename = sanitize_upload_filename(file.filename)
        content_type = file.content_type or "application/octet-stream"

        if content_type.startswith("image"):
            attach_type = "image"
        elif content_type.startswith("audio"):
            attach_type = "record"
        elif content_type.startswith("video"):
            attach_type = "video"
        else:
            attach_type = "file"

        attachments_dir = Path(self.attachments_dir).resolve(strict=False)
        file_path = (attachments_dir / unique_attachment_filename(filename)).resolve(
            strict=False
        )
        if not file_path.is_relative_to(attachments_dir):
            raise ChatServiceError("Invalid filename")

        try:
            await file.save(str(file_path), max_bytes=MAX_UPLOAD_FILE_SIZE_BYTES)
        except UploadTooLargeError as exc:
            raise ChatServiceError(
                f"File too large (limit {MAX_UPLOAD_FILE_SIZE_MB} MB)"
            ) from exc
        if attach_type == "image":
            detected_mime_type = await detect_image_mime_type_async(
                file_path,
                default_mime_type=None,
            )
            if detected_mime_type:
                content_type = detected_mime_type
                detected_suffix = MEDIA_MIME_EXTENSIONS.get(detected_mime_type)
                if detected_suffix and file_path.suffix.lower() != detected_suffix:
                    target_path = file_path.with_suffix(detected_suffix)
                    if target_path.exists():
                        target_path = (
                            attachments_dir
                            / f"{generate_timestamp_id()}{detected_suffix}"
                        )
                    await asyncio.to_thread(file_path.rename, target_path)
                    file_path = target_path
                    filename = os.path.splitext(filename)[0] + detected_suffix
        attachment = await self.db.insert_attachment(
            path=str(file_path),
            type=attach_type,
            mime_type=content_type,
        )

        if not attachment:
            raise ChatServiceError("Failed to create attachment")

        return {
            "attachment_id": attachment.attachment_id,
            "filename": filename,
            "stored_filename": os.path.basename(attachment.path),
            "type": attach_type,
        }

    async def save_uploaded_file_from_dashboard_files(self, files) -> dict:
        if "file" not in files:
            raise ChatServiceError("Missing key: file")
        return await self.save_uploaded_file(files["file"])

    def upload_init(self, data: object, *, owner: str = "") -> dict:
        payload = data if isinstance(data, dict) else {}
        original_filename = str(payload.get("filename") or "")
        total_size = payload.get("total_size", 0)

        if not original_filename:
            raise ChatServiceError("Missing key: filename")
        if not isinstance(total_size, int) or total_size <= 0:
            raise ChatServiceError("Invalid file size")
        if total_size > MAX_UPLOAD_FILE_SIZE_BYTES:
            raise ChatServiceError(
                f"File too large (limit {MAX_UPLOAD_FILE_SIZE_MB} MB)"
            )

        self.chunked_uploads.ensure_cleanup_task_started()
        try:
            session = self.chunked_uploads.init_session(
                owner=owner,
                purpose="chat_attachment",
                filename=sanitize_upload_filename(original_filename),
                original_filename=original_filename,
                total_size=total_size,
                meta={
                    "content_type": payload.get("content_type")
                    or "application/octet-stream"
                },
            )
        except ChunkedUploadError as exc:
            raise ChatServiceError(str(exc)) from exc

        return {
            "upload_id": session.id,
            "chunk_size": session.chunk_size,
            "total_chunks": session.total_chunks,
        }

    async def upload_chunk(
        self,
        *,
        upload_id: str | None,
        chunk_index_str: str | None,
        chunk_file: Any | None,
        owner: str = "",
    ) -> dict:
        if not upload_id or chunk_index_str is None or not chunk_file:
            raise ChatServiceError("Missing required parameters")

        try:
            chunk_index = int(chunk_index_str)
        except ValueError as exc:
            raise ChatServiceError("Invalid chunk_index") from exc

        try:
            return await self.chunked_uploads.save_chunk(
                upload_id, chunk_index, chunk_file, owner=owner
            )
        except ChunkedUploadError as exc:
            raise ChatServiceError(str(exc)) from exc

    async def upload_complete(self, data: object, *, owner: str = "") -> dict:
        payload = data if isinstance(data, dict) else {}
        upload_id = payload.get("upload_id")
        if not upload_id:
            raise ChatServiceError("Missing key: upload_id")

        try:
            session = self.chunked_uploads.get_session(upload_id, owner=owner)
            # Merge outside the chunk dir: assemble() removes that dir on success.
            merged_path = self.chunked_uploads.chunks_root / f"{upload_id}.merged"
            await self.chunked_uploads.assemble(upload_id, merged_path, owner=owner)
        except ChunkedUploadError as exc:
            raise ChatServiceError(str(exc)) from exc

        try:
            upload = LocalUploadFile(
                merged_path,
                session.filename,
                session.meta.get("content_type"),
            )
            result = await self.save_uploaded_file(upload)
        finally:
            merged_path.unlink(missing_ok=True)

        logger.info(
            f"Chunked attachment upload completed: {session.filename}, "
            f"size={session.total_size}, chunks={session.total_chunks}"
        )
        return result

    async def upload_abort(self, data: object, *, owner: str = "") -> None:
        payload = data if isinstance(data, dict) else {}
        upload_id = payload.get("upload_id")
        if not upload_id:
            return

        try:
            if await self.chunked_uploads.abort(upload_id, owner=owner):
                logger.info(f"Aborted chunked attachment upload: {upload_id}")
        except ChunkedUploadError as exc:
            raise ChatServiceError(str(exc)) from exc

    def upload_status(self, data: object, *, owner: str = "") -> dict:
        payload = data if isinstance(data, dict) else {}
        upload_id = payload.get("upload_id")
        if not upload_id:
            raise ChatServiceError("Missing key: upload_id")

        try:
            return self.chunked_uploads.session_status(upload_id, owner=owner)
        except ChunkedUploadError as exc:
            raise ChatServiceError(str(exc)) from exc

    async def delete_threads_by_ids(self, thread_ids: list[str], creator: str) -> None:
        from astrbot.core.message.interactive_ui import view_store

        for thread_id in thread_ids:
            await asyncio.to_thread(view_store.delete_session, "webchat", thread_id)
            unified_msg_origin = build_thread_unified_msg_origin(creator, thread_id)
            active_event_registry.request_agent_stop_all(unified_msg_origin)
            tasks = []
            for run_id in list(self.chat_runs_by_session.get(thread_id, set())):
                run = self.chat_runs.get(run_id)
                if run and run.task and not run.task.done():
                    run.task.cancel()
                    tasks.append(run.task)
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)
            await self.conv_mgr.delete_conversations_by_user_id(unified_msg_origin)
            await self.platform_history_mgr.delete(
                platform_id="webchat_thread",
                user_id=thread_id,
                offset_sec=99999999,
            )
            webchat_queue_mgr.remove_queues(thread_id)
            self.running_convs.pop(thread_id, None)

    async def save_bot_message(
        self,
        webchat_conv_id: str,
        message_parts: list[dict],
        agent_stats: dict,
        refs: dict,
        turn_id: str | None = None,
        platform_history_id: str = "webchat",
        record=None,
    ):
        """Insert the bot message of a turn, or update its existing record.

        Args:
            webchat_conv_id: WebChat conversation ID.
            message_parts: Everything the bot sent in this turn so far.
            agent_stats: Latest agent statistics.
            refs: Web search references.
            turn_id: Turn the record belongs to.
            platform_history_id: History bucket (main chat or thread).
            record: This turn's record from an earlier save, if any.

        Returns:
            The turn's history record.
        """
        content = build_bot_history_content(
            message_parts,
            agent_stats=agent_stats,
            refs=refs,
        )
        if record is not None:
            await self.platform_history_mgr.update(record.id, content=content)
        else:
            record = await self.platform_history_mgr.insert(
                platform_id=platform_history_id,
                user_id=webchat_conv_id,
                content=content,
                sender_id="bot",
                sender_name="bot",
                turn_id=turn_id,
            )
        return record

    def get_active_chat_runs(self, username: str, session_id: str) -> list[dict]:
        """Return resumable runs owned by a user in one chat session.

        Args:
            username: Authenticated run owner.
            session_id: WebChat session or thread identifier.

        Returns:
            Active run snapshots in creation order.
        """
        snapshots = []
        for run in self.chat_runs.values():
            if run.username != username or run.session_id != session_id:
                continue
            snapshots.append(
                {
                    "run_id": run.run_id,
                    "session_id": run.session_id,
                    "turn_id": run.turn_id,
                    "status": run.status,
                    "revision": run.revision,
                    "content": build_bot_history_content(
                        deepcopy(run.message_parts),
                        agent_stats=deepcopy(run.agent_stats),
                        refs=deepcopy(run.refs),
                    ),
                }
            )
        return snapshots

    @staticmethod
    def _publish_chat_run(run: ChatRunState, payload: dict) -> None:
        """Publish one output event without coupling the run to subscribers.

        Args:
            run: Chat run producing the event.
            payload: Existing WebChat event payload.
        """
        run.revision += 1
        item = (run.revision, payload)
        for subscriber in list(run.subscribers):
            try:
                subscriber.put_nowait(item)
            except asyncio.QueueFull:
                # End slow streams so they can reconnect from a fresh snapshot.
                run.subscribers.discard(subscriber)
                while not subscriber.empty():
                    subscriber.get_nowait()
                subscriber.put_nowait(None)

    def _subscribe_chat_run(
        self,
        run: ChatRunState,
        *,
        include_snapshot: bool,
        saved_user_record=None,
    ) -> AsyncIterator[str]:
        """Create an SSE subscriber for a running chat generation.

        Args:
            run: Chat run to observe.
            include_snapshot: Whether to begin with accumulated run state.
            saved_user_record: Newly persisted user record for the legacy stream.

        Returns:
            SSE iterator detached from the generation task lifecycle.
        """
        subscriber: asyncio.Queue = asyncio.Queue(
            maxsize=CHAT_RUN_SUBSCRIBER_QUEUE_SIZE
        )
        run.subscribers.add(subscriber)
        snapshot = None
        if include_snapshot:
            snapshot = {
                "run_id": run.run_id,
                "session_id": run.session_id,
                "turn_id": run.turn_id,
                "status": run.status,
                "revision": run.revision,
                "content": build_bot_history_content(
                    deepcopy(run.message_parts),
                    agent_stats=deepcopy(run.agent_stats),
                    refs=deepcopy(run.refs),
                ),
            }
        snapshot_revision = run.revision

        async def stream():
            try:
                if snapshot is not None:
                    payload = {"type": "run_snapshot", "data": snapshot}
                    yield f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"
                else:
                    session_info = {
                        "type": "session_id",
                        "data": None,
                        "session_id": run.session_id,
                    }
                    yield f"data: {json.dumps(session_info, ensure_ascii=False)}\n\n"
                    if saved_user_record:
                        user_saved_info = {
                            "type": "user_message_saved",
                            "data": {
                                "id": saved_user_record.id,
                                "created_at": to_utc_isoformat(
                                    saved_user_record.created_at
                                ),
                                "turn_id": run.turn_id,
                            },
                        }
                        yield f"data: {json.dumps(user_saved_info, ensure_ascii=False)}\n\n"

                while True:
                    if subscriber not in run.subscribers and subscriber.empty():
                        break
                    try:
                        item = await asyncio.wait_for(subscriber.get(), timeout=1)
                    except TimeoutError:
                        yield SSE_HEARTBEAT
                        continue
                    if item is None:
                        break
                    revision, payload = item
                    if include_snapshot and revision <= snapshot_revision:
                        continue
                    yield f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"
            finally:
                run.subscribers.discard(subscriber)

        return stream()

    async def build_chat_run_stream(
        self,
        username: str,
        run_id: str,
    ) -> AsyncIterator[str]:
        """Attach a new SSE subscriber to an active chat run.

        Args:
            username: Authenticated run owner.
            run_id: Active run identifier.

        Returns:
            SSE iterator beginning with a full accumulated snapshot.

        Raises:
            ChatServiceError: If the run is absent or owned by another user.
        """
        run = self.chat_runs.get(run_id)
        if run is None:
            raise ChatServiceError(f"Chat run {run_id} not found")
        if run.username != username:
            raise ChatServiceError("Permission denied")
        return self._subscribe_chat_run(run, include_snapshot=True)

    async def _consume_chat_run(self, run: ChatRunState) -> None:
        """Drain runner output, persist it, and fan it out to subscribers.

        Args:
            run: Chat run owning the producer queue and durable state.
        """
        reply = BotMessageAccumulator()
        bound_view_ids: set[str] = set()
        end_frame = {
            "type": "end",
            "data": "",
            "streaming": False,
            "message_id": run.run_id,
        }

        async def save_reply(*, final: bool = False) -> None:
            """Persist the reply and publish its history record.

            Args:
                final: Whether pending tool calls should be marked interrupted.
            """
            parts = reply.build_message_parts(final=final)
            if final:
                run.message_parts = deepcopy(parts)
            if webchat_queue_mgr.is_back_queue_deleted(run.back_queue):
                return
            if not (parts or run.refs or run.agent_stats):
                return

            try:
                run.refs = extract_web_search_refs(
                    collect_plain_text_from_message_parts(parts), parts
                )
            except Exception as exc:
                logger.exception(
                    f"Failed to extract web search refs: {exc}",
                    exc_info=True,
                )

            record = await self.save_bot_message(
                run.session_id,
                parts,
                run.agent_stats,
                run.refs,
                run.turn_id,
                run.platform_history_id,
                record=reply.record,
            )
            reply.record = record
            if record is None:
                return

            from astrbot.core.message.interactive_ui import view_store

            for part in parts:
                if part.get("type") != "view":
                    continue
                view_id = part["id"]
                if view_id in bound_view_ids:
                    continue
                try:
                    await asyncio.to_thread(
                        view_store.bind_message,
                        view_id,
                        str(record.id),
                        platform_id="webchat",
                        session_id=run.session_id,
                        history_platform_id=run.platform_history_id,
                    )
                except (sqlite3.Error, OSError) as exc:
                    logger.warning(
                        "Could not bind ChatUI view %s to history message %s: %s",
                        view_id,
                        record.id,
                        exc,
                    )
                else:
                    bound_view_ids.add(view_id)
            self._publish_chat_run(
                run,
                {
                    "type": "message_saved",
                    "data": {
                        "id": record.id,
                        "created_at": to_utc_isoformat(record.created_at),
                        "turn_id": run.turn_id,
                    },
                },
            )

        finalized = False
        self.running_convs[run.session_id] = True
        try:
            while True:
                ok, result = await webchat_queue_mgr.get_back_queue(run.back_queue)
                if not ok:
                    break
                if not result or not isinstance(result, dict):
                    continue
                if result.get("message_id") and str(result["message_id"]) != run.run_id:
                    logger.warning("webchat stream message_id mismatch")
                    continue

                result_text = result.get("data", "")
                msg_type = result.get("type")
                streaming = result.get("streaming", False)
                chain_type = result.get("chain_type")

                if msg_type == "end":
                    end_frame = result
                    if run.platform_history_id == "webchat_thread":
                        thread_umo = build_thread_unified_msg_origin(
                            run.username, run.session_id
                        )
                        end_frame = {
                            **result,
                            "thread_id": run.session_id,
                            **await self._resolve_chat_provider(thread_umo),
                        }
                    await save_reply(final=True)
                    finalized = True
                    if run.status != "failed":
                        run.status = "completed"
                    break

                if chain_type == "agent_stats":
                    try:
                        run.agent_stats = json.loads(result_text)
                    except (TypeError, json.JSONDecodeError):
                        run.agent_stats = {}
                    self._publish_chat_run(
                        run,
                        {"type": "agent_stats", "data": run.agent_stats},
                    )
                    continue

                attachment_saved_payload = None
                if msg_type == "plain":
                    outgoing_text = reply.add_plain(
                        result_text, chain_type=chain_type, streaming=streaming
                    )
                    if outgoing_text != result_text:
                        result = {**result, "data": outgoing_text}
                elif msg_type in {"image", "record", "file", "video"}:
                    prefix = {
                        "image": "[IMAGE]",
                        "record": "[RECORD]",
                        "file": "[FILE]",
                        "video": "[VIDEO]",
                    }[msg_type]
                    filename = str(result_text).replace(prefix, "", 1)
                    display_name = None
                    if msg_type in {"file", "video"} and "|" in filename:
                        filename, display_name = filename.split("|", 1)
                    part = await self.create_attachment_from_file(
                        filename,
                        msg_type,
                        display_name=display_name,
                    )
                    reply.add_part(part)
                    if part and part.get("attachment_id") and part.get("type"):
                        attachment_saved_payload = {
                            "type": "attachment_saved",
                            "data": {
                                "id": part["attachment_id"],
                                "type": part["type"],
                            },
                        }
                elif msg_type == "error":
                    run.status = "failed"
                    error = (
                        result_text
                        if isinstance(result_text, dict)
                        else {"code": "agent_error", "message": str(result_text)}
                    )
                    reply.add_part({**error, "type": "error"})
                elif msg_type in {"actionrow", "view"} and isinstance(
                    result_text, dict
                ):
                    reply.add_part({**result_text, "type": msg_type})
                elif msg_type == "follow_up_captured" and isinstance(result_text, dict):
                    target_turn_id = result_text.pop("_target_turn_id", None)
                    if target_turn_id and run.user_message_created_at is not None:
                        from sqlalchemy import update

                        from astrbot.core.db.po import PlatformMessageHistory

                        # Move an already-saved reply below this follow-up.
                        # A first insert after this transaction is already in order.
                        display_at = run.user_message_created_at + timedelta(
                            microseconds=1
                        )
                        async with self.db.write_transaction() as session:
                            await session.execute(
                                update(PlatformMessageHistory)
                                .where(
                                    PlatformMessageHistory.platform_id
                                    == run.platform_history_id,
                                    PlatformMessageHistory.user_id == run.session_id,
                                    PlatformMessageHistory.turn_id == target_turn_id,
                                    PlatformMessageHistory.content["type"].as_string()
                                    == "bot",
                                    PlatformMessageHistory.is_active.is_(True),
                                    PlatformMessageHistory.created_at < display_at,
                                )
                                .values(created_at=display_at)
                            )

                run.message_parts = deepcopy(reply.build_message_parts())
                self._publish_chat_run(run, result)
                if attachment_saved_payload:
                    self._publish_chat_run(run, attachment_saved_payload)

                if (
                    msg_type not in {"ui_action_result", "run_started"}
                    and (not streaming or msg_type in {"complete", "view"})
                    and chain_type not in ("tool_call", "tool_call_result")
                ):
                    await save_reply()
        except asyncio.CancelledError:
            run.status = "stopped"
        except Exception as exc:
            run.status = "failed"
            logger.exception(f"WebChat run unexpected error: {exc}", exc_info=True)
            error = {"code": "agent_error", "message": "WebChat run failed"}
            reply.add_part({**error, "type": "error"})
            run.message_parts = deepcopy(reply.build_message_parts(final=True))
            self._publish_chat_run(run, {"type": "error", "data": error})
        finally:
            try:
                if not finalized:
                    await save_reply(final=True)
            except Exception as exc:
                logger.exception(
                    f"Failed to persist pending webchat message: {exc}",
                    exc_info=True,
                )

            finally:
                self._release_chat_run(run, end_frame)

    def _release_chat_run(
        self, run: ChatRunState, end_frame: dict[str, Any] | None = None
    ) -> None:
        if end_frame is None:
            if self.chat_runs.get(run.run_id) is not run:
                return
            run.status = "stopped"
            end_frame = {
                "type": "end",
                "data": "",
                "streaming": False,
                "message_id": run.run_id,
            }
        self._publish_chat_run(run, end_frame)
        webchat_queue_mgr.remove_back_queue(run.run_id)
        if self.chat_runs.get(run.run_id) is run:
            self.chat_runs.pop(run.run_id, None)
        run_ids = self.chat_runs_by_session.get(run.session_id)
        if run_ids is not None:
            run_ids.discard(run.run_id)
            if not run_ids:
                self.chat_runs_by_session.pop(run.session_id, None)
                self.running_convs.pop(run.session_id, None)
        for subscriber in run.subscribers:
            # Preserve final output; a full queue closes after it has drained.
            if not subscriber.full():
                subscriber.put_nowait(None)
        run.subscribers.clear()

    async def build_chat_stream(
        self,
        username: str,
        post_data: dict,
        *,
        ui_interaction=None,
        ui_plugin_module: str | None = None,
    ) -> AsyncIterator[str]:
        if "message" not in post_data and "files" not in post_data:
            raise ChatServiceError("Missing key: message or files")
        if "session_id" not in post_data and "conversation_id" not in post_data:
            raise ChatServiceError("Missing key: session_id or conversation_id")

        message = post_data.get("message", post_data.get("files", []))
        session_id = post_data.get("session_id", post_data.get("conversation_id"))
        selected_provider = post_data.get("selected_provider")
        selected_model = post_data.get("selected_model")
        flags = resolve_webchat_request_flags(post_data)
        platform_history_id = post_data.get("_platform_history_id") or "webchat"
        thread_selected_text = post_data.get("_thread_selected_text")

        if not session_id:
            raise ChatServiceError("session_id is empty")

        webchat_conv_id = session_id
        message_parts = await self.build_user_message_parts(message)
        if not webchat_message_parts_have_content(message_parts):
            raise ChatServiceError(
                "Message content is empty (reply only is not allowed)"
            )

        if platform_history_id == "webchat":
            platform_session = await self.db.get_platform_session_by_id(webchat_conv_id)
            if platform_session is not None and platform_session.creator != username:
                raise ChatServiceError("Permission denied")
            if platform_session is None:
                try:
                    await self.db.create_platform_session(
                        creator=username,
                        platform_id="webchat",
                        session_id=webchat_conv_id,
                        is_group=0,
                    )
                except Exception as exc:
                    logger.warning(
                        "Failed to create WebChat platform session %s: %s",
                        webchat_conv_id,
                        exc,
                    )

        message_id = str(uuid.uuid4())
        turn_id = post_data.get("_turn_id") or new_event_id()
        skip_user_history = bool(post_data.get("_skip_user_history"))
        saved_user_record = None

        message_parts_for_storage = strip_message_parts_path_fields(message_parts)
        if not skip_user_history:
            saved_user_record = await self.platform_history_mgr.insert(
                platform_id=platform_history_id,
                user_id=webchat_conv_id,
                content={"type": "user", "message": message_parts_for_storage},
                sender_id=username,
                sender_name=username,
                turn_id=turn_id,
            )

        if skip_user_history:
            from sqlmodel import select

            from astrbot.core.db.po import PlatformMessageHistory

            async with self.db.get_db() as db_session:
                saved_user_record = (
                    await db_session.execute(
                        select(PlatformMessageHistory)
                        .where(
                            PlatformMessageHistory.turn_id == turn_id,
                            PlatformMessageHistory.user_id == webchat_conv_id,
                            PlatformMessageHistory.platform_id == platform_history_id,
                            PlatformMessageHistory.is_active.is_(True),
                            PlatformMessageHistory.content["type"].as_string()
                            == "user",
                        )
                        .limit(1)
                    )
                ).scalar_one_or_none()

        back_queue = webchat_queue_mgr.get_or_create_back_queue(
            message_id,
            webchat_conv_id,
        )
        run = ChatRunState(
            run_id=message_id,
            username=username,
            session_id=webchat_conv_id,
            turn_id=turn_id,
            platform_history_id=platform_history_id,
            back_queue=back_queue,
            user_message_created_at=(
                saved_user_record.created_at
                if saved_user_record is not None and not skip_user_history
                else None
            ),
        )
        self.chat_runs[message_id] = run
        self.chat_runs_by_session.setdefault(webchat_conv_id, set()).add(message_id)
        stream = self._subscribe_chat_run(
            run,
            include_snapshot=False,
            saved_user_record=saved_user_record,
        )
        run.task = asyncio.create_task(
            self._consume_chat_run(run),
            name=f"webchat_run_{message_id}",
        )
        run.task.add_done_callback(
            lambda _t, current_run=run: self._release_chat_run(current_run)
        )

        try:
            chat_queue = webchat_queue_mgr.get_or_create_queue(webchat_conv_id)
            await chat_queue.put(
                (
                    username,
                    webchat_conv_id,
                    {
                        "message": message_parts,
                        "selected_provider": selected_provider,
                        "selected_model": selected_model,
                        "selected_stt_provider": post_data.get("selected_stt_provider"),
                        "selected_tts_provider": post_data.get("selected_tts_provider"),
                        "persona_prompt": post_data.get("persona_prompt"),
                        "show_reasoning": post_data.get("show_reasoning"),
                        "flags": flags,
                        "locale": post_data.get("locale"),
                        "message_id": message_id,
                        "turn_id": turn_id,
                        "thread_selected_text": thread_selected_text,
                        "_platform_history_id": platform_history_id,
                        "_ui_interaction": ui_interaction,
                        "_ui_plugin_module": ui_plugin_module,
                        "_api_key_allow_admin_role": post_data.get(
                            "_api_key_allow_admin_role"
                        ),
                    },
                ),
            )
        except BaseException:
            run.task.cancel()
            await asyncio.gather(run.task, return_exceptions=True)
            self._release_chat_run(run)
            raise

        return stream

    async def stop_session(self, username: str, session_id: str) -> dict:
        session = await self.db.get_platform_session_by_id(session_id)
        if not session:
            raise ChatServiceError(f"Session {session_id} not found")
        if session.creator != username:
            raise ChatServiceError("Permission denied")

        unified_msg_origin = build_webchat_unified_msg_origin(session)
        stopped_count = active_event_registry.request_agent_stop_all(unified_msg_origin)
        return {"stopped_count": stopped_count}

    async def stop_session_from_dashboard_payload(
        self,
        username: str,
        payload: object,
    ) -> dict:
        data = self._dashboard_payload(payload)
        session_id = data.get("session_id")
        if not session_id:
            raise ChatServiceError("Missing key: session_id")
        return await self.stop_session(username, session_id)

    async def delete_session_internal(self, session, username: str) -> None:
        from astrbot.core.message.interactive_ui import view_store

        session_id = session.session_id
        message_type = "GroupMessage" if session.is_group else "FriendMessage"
        unified_msg_origin = (
            f"{session.platform_id}:{message_type}:"
            f"{session.platform_id}!{username}!{session_id}"
        )
        active_event_registry.request_agent_stop_all(unified_msg_origin)
        tasks = []
        for run_id in list(self.chat_runs_by_session.get(session_id, set())):
            run = self.chat_runs.get(run_id)
            if run and run.task and not run.task.done():
                run.task.cancel()
                tasks.append(run.task)
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        thread_ids = await self.db.delete_webchat_threads_by_parent_session(session_id)
        await self.delete_threads_by_ids(thread_ids, username)
        await self.conv_mgr.delete_conversations_by_user_id(unified_msg_origin)

        history_list = await self.platform_history_mgr.get(
            platform_id=session.platform_id,
            user_id=session_id,
            page=1,
            page_size=100000,
        )
        attachment_ids = extract_attachment_ids(history_list)
        if attachment_ids:
            await self.delete_attachments(attachment_ids)

        await self.platform_history_mgr.delete(
            platform_id=session.platform_id,
            user_id=session_id,
            offset_sec=99999999,
        )

        try:
            await self.umop_config_router.delete_route(unified_msg_origin)
        except ValueError as exc:
            logger.warning(
                "Failed to delete UMO route %s during session cleanup: %s",
                unified_msg_origin,
                exc,
            )

        if session.platform_id == "webchat":
            webchat_queue_mgr.remove_queues(session_id)

        await self.db.delete_platform_session(session_id)
        await asyncio.to_thread(
            view_store.delete_session, session.platform_id, session_id
        )

    async def delete_webchat_session(self, username: str, session_id: str) -> None:
        session = await self.db.get_platform_session_by_id(session_id)
        if not session:
            raise ChatServiceError(f"Session {session_id} not found")
        if session.creator != username:
            raise ChatServiceError("Permission denied")
        await self.delete_session_internal(session, username)

    async def delete_webchat_session_from_dashboard_query(
        self,
        username: str,
        session_id: str | None,
    ) -> None:
        if not session_id:
            raise ChatServiceError("Missing key: session_id")
        await self.delete_webchat_session(username, session_id)

    async def batch_delete_sessions(
        self,
        username: str,
        session_ids: list,
        delete_session=None,
    ) -> dict:
        delete_session = delete_session or self.delete_session_internal
        sessions = await self.db.get_platform_sessions_by_ids(session_ids)
        sessions_by_id = {session.session_id: session for session in sessions}
        deleted_count = 0
        failed_items = []

        for session_id in session_ids:
            session = sessions_by_id.get(session_id)
            if not session:
                failed_items.append({"session_id": session_id, "reason": "not found"})
                continue
            if session.creator != username:
                failed_items.append(
                    {"session_id": session_id, "reason": "permission denied"}
                )
                continue

            try:
                await delete_session(session, username)
                deleted_count += 1
                sessions_by_id.pop(session_id, None)
            except Exception:
                logger.warning("Failed to delete session %s", session_id)
                failed_items.append(
                    {"session_id": session_id, "reason": "internal_error"}
                )

        return {
            "deleted_count": deleted_count,
            "failed_count": len(failed_items),
            "failed_items": failed_items,
        }

    async def batch_delete_sessions_from_dashboard_payload(
        self,
        username: str,
        payload: object,
        delete_session=None,
    ) -> dict:
        data = self._dashboard_payload(payload)
        session_ids = data.get("session_ids")
        if not session_ids or not isinstance(session_ids, list):
            raise ChatServiceError("Missing or invalid key: session_ids")
        return await self.batch_delete_sessions(username, session_ids, delete_session)

    async def delete_attachments(self, attachment_ids: list[str]) -> None:
        try:
            attachments = await self.db.get_attachments(attachment_ids)
            for attachment in attachments:
                if not os.path.exists(attachment.path):
                    continue
                try:
                    os.remove(attachment.path)
                except OSError as e:
                    logger.warning(
                        f"Failed to delete attachment file {attachment.path}: {e}"
                    )
        except Exception as e:
            logger.warning(f"Failed to get attachments: {e}")

        try:
            await self.db.delete_attachments(attachment_ids)
        except Exception as e:
            logger.warning(f"Failed to delete attachments: {e}")

    async def new_session(self, username: str, platform_id: str) -> dict:
        session = await self.db.create_platform_session(
            creator=username,
            platform_id=platform_id,
            is_group=0,
        )
        return {
            "session_id": session.session_id,
            "platform_id": session.platform_id,
        }

    async def new_session_from_dashboard_query(
        self,
        username: str,
        platform_id: str | None,
    ) -> dict:
        return await self.new_session(username, platform_id or "webchat")

    async def get_sessions(self, username: str, platform_id: str | None) -> list[dict]:
        sessions, _ = await self.db.get_platform_sessions_by_creator_paginated(
            creator=username,
            platform_id=platform_id,
            page=1,
            page_size=100,
            exclude_project_sessions=True,
        )

        sessions_data = []
        for item in sessions:
            session = item["session"]
            sessions_data.append(
                {
                    "session_id": session.session_id,
                    "platform_id": session.platform_id,
                    "creator": session.creator,
                    "display_name": session.display_name,
                    "is_group": session.is_group,
                    "created_at": to_utc_isoformat(session.created_at),
                    "updated_at": to_utc_isoformat(session.updated_at),
                }
            )
        return sessions_data

    async def get_sessions_from_dashboard_query(
        self,
        username: str,
        platform_id: str | None,
    ) -> list[dict]:
        return await self.get_sessions(username, platform_id)

    async def add_history_capabilities(
        self, history: list[dict], umo: str | None, *, running: bool
    ) -> None:
        """Annotate a page using batched metadata lookups, without replaying history.

        Args:
            history: Serialized display records to annotate in place.
            umo: Authorized session owner, or None for unlinked records.
            running: Whether a request currently prevents editing and retrying.
        """
        from sqlalchemy import select

        from astrbot.core.db.po import ConversationEvent, ConversationV3

        cid = await self.conv_mgr.get_curr_conversation_id(umo) if umo else None
        turns = {}
        availability = {}
        if cid:
            turn_ids = list({row["turn_id"] for row in history if row.get("turn_id")})
            async with self.db.get_db() as session:
                for start in range(0, len(turn_ids), 400):
                    result = await session.execute(
                        select(ConversationEvent.event_id, ConversationEvent.payload)
                        .join(
                            ConversationV3,
                            ConversationEvent.conversation_ref == ConversationV3.id,
                        )
                        .where(
                            ConversationV3.conversation_id == cid,
                            ConversationEvent.type == "turn.started",
                            ConversationEvent.event_id.in_(
                                turn_ids[start : start + 400]
                            ),
                        )
                    )
                    turns.update(
                        (event_id, payload["base_leaf_event_id"])
                        for event_id, payload in result
                        if isinstance(payload, dict) and "base_leaf_event_id" in payload
                    )
            targets = set(turns.values())
            targets.update(
                row["context_event_id"]
                for row in history
                if row.get("context_event_id")
            )
            availability = await self.db.conversation_store.get_context_availability(
                cid, list(targets)
            )
        for row in history:
            role = (row.get("content") or {}).get("type")
            turn_id = row.get("turn_id")
            for action, eligible, target, linked in (
                (
                    "fork",
                    role == "bot",
                    row.get("context_event_id"),
                    bool(row.get("context_event_id")),
                ),
                ("edit", role == "user", turns.get(turn_id), turn_id in turns),
                ("retry", role == "bot", turns.get(turn_id), turn_id in turns),
            ):
                reason = None
                status = availability.get(target, "missing") if linked else "missing"
                if not eligible:
                    reason = "unsupported_message"
                elif action != "fork" and not row.get("is_active", True):
                    reason = "inactive_message"
                elif action != "fork" and running:
                    reason = "run_active"
                elif status != "available":
                    reason = (
                        "context_pruned"
                        if status == "pruned"
                        else "context_unavailable"
                    )
                row[f"can_{action}"] = reason is None
                row[f"{action}_unavailable_reason"] = reason

    async def _resolve_chat_provider(self, umo: str) -> dict[str, str]:
        """Resolve the runtime and default chat provider for a conversation.

        Args:
            umo: Unified message origin used for configuration and provider routing.

        Returns:
            Runtime and effective provider ID for the WebChat client.
        """
        config = self.core_lifecycle.astrbot_config_mgr.get_conf(umo)
        runtime = config.get("agent", {}).get("runtime", "astrbot")
        provider_id = ""
        if runtime == "astrbot":
            provider = (
                await self.core_lifecycle.provider_manager.get_using_provider_async(
                    ProviderType.CHAT_COMPLETION, umo=umo
                )
            )
            if provider is not None:
                provider_id = provider.provider_config["id"]
        return {"agent_runner_type": runtime, "default_provider_id": provider_id}

    async def get_session(
        self,
        username: str,
        session_id: str,
        page: int = 1,
        page_size: int = 1000,
    ) -> dict:
        """Get one WebChat session and a page of its history.

        Args:
            username: Authenticated dashboard username.
            session_id: WebChat session identifier.
            page: One-based history page, with page one containing the newest rows.
            page_size: Number of history records to return (at most 1000).

        Returns:
            Session metadata, history page, and pagination metadata.

        Raises:
            ChatServiceError: If pagination is invalid or the session is inaccessible.
        """
        if page < 1:
            raise ChatServiceError("page must be at least 1")
        if page_size < 1 or page_size > 1000:
            raise ChatServiceError("page_size must be between 1 and 1000")
        session = await self.db.get_platform_session_by_id(session_id)
        if not session:
            raise ChatServiceError(f"Session {session_id} not found")
        if session.creator != username:
            raise ChatServiceError("Permission denied")
        platform_id = session.platform_id

        project_info = await self.db.get_project_by_session(
            session_id=session_id, creator=username
        )
        history_ls = await self.platform_history_mgr.get(
            platform_id=platform_id,
            user_id=session_id,
            page=page,
            page_size=page_size,
        )
        total = await self.platform_history_mgr.count(
            platform_id=platform_id,
            user_id=session_id,
        )
        threads = await self.db.get_webchat_threads_by_parent_session(
            parent_session_id=session_id,
            creator=username,
        )

        history = [serialize_history_entry(record) for record in history_ls]
        linked = any(
            row.get("turn_id") or row.get("context_event_id") for row in history
        )
        session_umo = build_webchat_unified_msg_origin(session)
        await self.add_history_capabilities(
            history,
            session_umo if linked else None,
            running=self.running_convs.get(session_id, False),
        )
        response_data = {
            "session": {
                "session_id": session.session_id,
                "platform_id": session.platform_id,
                "creator": session.creator,
                "display_name": session.display_name,
                "is_group": session.is_group,
                "created_at": to_utc_isoformat(session.created_at),
                "updated_at": to_utc_isoformat(session.updated_at),
            },
            "history": history,
            "total": total,
            "page": page,
            "page_size": page_size,
            "has_more": (page - 1) * page_size + len(history_ls) < total,
            "threads": [serialize_thread(thread) for thread in threads],
            "is_running": self.running_convs.get(session_id, False),
            "active_runs": self.get_active_chat_runs(username, session_id),
            **await self._resolve_chat_provider(session_umo),
        }
        if project_info:
            response_data["project"] = {
                "project_id": project_info.project_id,
                "title": project_info.title,
                "emoji": project_info.emoji,
            }
        return response_data

    async def get_session_from_dashboard_query(
        self,
        username: str,
        session_id: str | None,
    ) -> dict:
        if not session_id:
            raise ChatServiceError("Missing key: session_id")
        return await self.get_session(username, session_id)

    async def create_thread(self, username: str, data: dict) -> dict:
        session_id = data.get("session_id")
        parent_message_id = data.get("parent_message_id")
        selected_text = str(data.get("selected_text") or "").strip()
        if not session_id:
            raise ChatServiceError("Missing key: session_id")
        if parent_message_id is None:
            raise ChatServiceError("Missing key: parent_message_id")
        if not selected_text:
            raise ChatServiceError("Missing key: selected_text")

        try:
            parent_message_id = int(parent_message_id)
        except (TypeError, ValueError) as exc:
            raise ChatServiceError("Invalid key: parent_message_id") from exc

        session = await self.db.get_platform_session_by_id(session_id)
        if not session:
            raise ChatServiceError(f"Session {session_id} not found")
        if session.creator != username:
            raise ChatServiceError("Permission denied")

        parent_record = await self.db.get_platform_message_history_by_id(
            parent_message_id
        )
        if (
            not parent_record
            or parent_record.platform_id != session.platform_id
            or parent_record.user_id != session_id
        ):
            raise ChatServiceError("Parent message not found")
        if not isinstance(parent_record.content, dict):
            raise ChatServiceError("Invalid parent message content")
        if parent_record.content.get("type") != "bot":
            raise ChatServiceError("Only bot messages can create threads")

        source_event_id = parent_record.context_event_id
        if not source_event_id:
            raise ChatServiceError("Parent message is not linked to a context event")

        existing = await self.db.get_webchat_thread_by_parent_message_and_text(
            parent_session_id=session_id,
            parent_message_id=parent_message_id,
            selected_text=selected_text,
            creator=username,
        )
        if existing:
            return serialize_thread(existing)

        thread = await self.db.create_webchat_thread(
            creator=username,
            parent_session_id=session_id,
            parent_message_id=parent_message_id,
            base_event_id=source_event_id,
            selected_text=selected_text,
        )
        thread_umo = build_thread_unified_msg_origin(username, thread.thread_id)
        try:
            cid = await self.conv_mgr.fork_conversation(thread_umo, source_event_id)
            await self.conv_mgr.switch_conversation(thread_umo, cid)
        except ContextUnavailableError as exc:
            await self.db.delete_webchat_thread(thread.thread_id)
            raise ChatServiceError(
                "Historical context has been cleared; this action is unavailable."
            ) from exc
        except Exception:
            await self.db.delete_webchat_thread(thread.thread_id)
            raise
        return serialize_thread(thread)

    async def create_thread_from_dashboard_payload(
        self,
        username: str,
        payload: object,
    ) -> dict:
        return await self.create_thread(username, self._dashboard_payload(payload))

    async def get_thread(self, username: str, thread_id: str) -> dict:
        thread = await self.db.get_webchat_thread_by_id(thread_id)
        if not thread:
            raise ChatServiceError(f"Thread {thread_id} not found")
        if thread.creator != username:
            raise ChatServiceError("Permission denied")

        history_ls = await self.platform_history_mgr.get(
            platform_id="webchat_thread",
            user_id=thread_id,
            page=1,
            page_size=1000,
        )
        history = [serialize_history_entry(record) for record in history_ls]
        linked = any(
            row.get("turn_id") or row.get("context_event_id") for row in history
        )
        thread_umo = build_thread_unified_msg_origin(username, thread_id)
        await self.add_history_capabilities(
            history,
            thread_umo if linked else None,
            running=self.running_convs.get(thread_id, False),
        )
        return {
            "thread": serialize_thread(thread),
            "history": history,
            "is_running": self.running_convs.get(thread_id, False),
            "active_runs": self.get_active_chat_runs(username, thread_id),
            **await self._resolve_chat_provider(thread_umo),
        }

    async def get_thread_from_dashboard_query(
        self,
        username: str,
        thread_id: str | None,
    ) -> dict:
        if not thread_id:
            raise ChatServiceError("Missing key: thread_id")
        return await self.get_thread(username, thread_id)

    async def prepare_thread_chat_payload(self, username: str, data: dict) -> dict:
        thread_id = data.get("thread_id")
        if not thread_id:
            raise ChatServiceError("Missing key: thread_id")

        thread = await self.db.get_webchat_thread_by_id(thread_id)
        if not thread:
            raise ChatServiceError(f"Thread {thread_id} not found")
        if thread.creator != username:
            raise ChatServiceError("Permission denied")

        message = data.get("message", [])
        is_button_interaction = (
            isinstance(message, list)
            and len(message) == 1
            and isinstance(message[0], dict)
            and message[0].get("type") == "button_interaction"
        )
        return {
            "session_id": thread.thread_id,
            "message": message,
            "flags": resolve_webchat_request_flags(data),
            "locale": data.get("locale"),
            "selected_provider": data.get("selected_provider"),
            "selected_model": data.get("selected_model"),
            "_platform_history_id": "webchat_thread",
            "_thread_selected_text": thread.selected_text,
            "_skip_user_history": is_button_interaction,
        }

    async def prepare_thread_chat_payload_from_dashboard_payload(
        self,
        username: str,
        payload: object,
    ) -> dict:
        return await self.prepare_thread_chat_payload(
            username,
            self._dashboard_payload(payload),
        )

    async def delete_thread(self, username: str, thread_id: str) -> dict:
        thread = await self.db.get_webchat_thread_by_id(thread_id)
        if not thread:
            raise ChatServiceError(f"Thread {thread_id} not found")
        if thread.creator != username:
            raise ChatServiceError("Permission denied")

        await self.db.delete_webchat_thread(thread_id)
        await self.delete_threads_by_ids([thread_id], username)
        return {"thread_id": thread_id}

    async def delete_thread_from_dashboard_payload(
        self,
        username: str,
        payload: object,
    ) -> dict:
        data = self._dashboard_payload(payload)
        thread_id = data.get("thread_id")
        if not thread_id:
            raise ChatServiceError("Missing key: thread_id")
        return await self.delete_thread(username, thread_id)

    async def update_message(self, username: str, data: dict) -> dict:
        session_id = data.get("session_id")
        message_id = data.get("message_id")
        content = data.get("content")
        if not session_id:
            raise ChatServiceError("Missing key: session_id")
        if message_id is None:
            raise ChatServiceError("Missing key: message_id")

        try:
            message_id = int(message_id)
            if not isinstance(content, dict):
                raise ValueError("Missing key: content")
            content = sanitize_message_content(content)
        except (TypeError, ValueError) as exc:
            raise ChatServiceError(str(exc)) from exc

        session = await self.db.get_platform_session_by_id(session_id)
        if not session:
            raise ChatServiceError(f"Session {session_id} not found")
        if session.creator != username:
            raise ChatServiceError("Permission denied")

        record = await self.db.get_platform_message_history_by_id(message_id)
        if not record:
            raise ChatServiceError(f"Message {message_id} not found")
        if record.platform_id != session.platform_id or record.user_id != session_id:
            raise ChatServiceError("Message does not belong to the session")
        if not isinstance(record.content, dict):
            raise ChatServiceError("Invalid message content")
        if record.content.get("type") != content.get("type"):
            raise ChatServiceError("Message type cannot be changed")
        if content.get("type") != "user":
            raise ChatServiceError("Only user messages can be edited")

        if self.running_convs.get(session_id, False):
            raise ChatServiceError("Stop the active run before editing")
        umo = build_webchat_unified_msg_origin(session)
        conversation_id = await self.conv_mgr.get_curr_conversation_id(umo)
        snapshot = (
            await self.db.conversation_store.read(conversation_id)
            if conversation_id
            else None
        )
        if snapshot is None:
            raise ChatServiceError("Conversation not found")
        try:
            replacement = await self.db.conversation_store.rewind_webchat(
                conversation_id,
                message_id,
                content=content,
                expected_head=snapshot.revision.head_seq,
                expected_leaf=snapshot.revision.leaf_event_id,
            )
        except ContextUnavailableError as exc:
            raise ChatServiceError(
                "Historical context has been cleared; this action is unavailable."
            ) from exc
        except ValueError as exc:
            raise ChatServiceError(str(exc)) from exc
        await self.db.update_platform_session(session_id=session_id)
        return {
            "message": serialize_history_entry(replacement),
            "needs_regenerate": True,
            "truncated_after_message": True,
        }

    async def update_message_from_dashboard_payload(
        self,
        username: str,
        payload: object,
    ) -> dict:
        return await self.update_message(username, self._dashboard_payload(payload))

    async def prepare_regenerate_message_payload(
        self,
        username: str,
        data: dict,
    ) -> dict:
        session_id = data.get("session_id")
        message_id = data.get("message_id")
        if not session_id:
            raise ChatServiceError("Missing key: session_id")
        if message_id is None:
            raise ChatServiceError("Missing key: message_id")

        try:
            message_id = int(message_id)
        except (TypeError, ValueError) as exc:
            raise ChatServiceError("Invalid key: message_id") from exc

        session = await self.db.get_platform_session_by_id(session_id)
        if not session:
            raise ChatServiceError(f"Session {session_id} not found")
        if session.creator != username:
            raise ChatServiceError("Permission denied")

        target_record = await self.db.get_platform_message_history_by_id(message_id)
        if not target_record:
            raise ChatServiceError(f"Message {message_id} not found")
        if (
            target_record.platform_id != session.platform_id
            or target_record.user_id != session_id
        ):
            raise ChatServiceError("Message does not belong to the session")
        if not isinstance(target_record.content, dict):
            raise ChatServiceError("Invalid message content")
        if target_record.content.get("type") != "bot":
            raise ChatServiceError("Only bot messages can be regenerated")

        if self.running_convs.get(session_id, False):
            raise ChatServiceError("Stop the active run before regenerating")
        umo = build_webchat_unified_msg_origin(session)
        conversation_id = await self.conv_mgr.get_curr_conversation_id(umo)
        snapshot = (
            await self.db.conversation_store.read(conversation_id)
            if conversation_id
            else None
        )
        if snapshot is None:
            raise ChatServiceError("Conversation not found")
        try:
            replacement = await self.db.conversation_store.rewind_webchat(
                conversation_id,
                message_id,
                expected_head=snapshot.revision.head_seq,
                expected_leaf=snapshot.revision.leaf_event_id,
            )
        except ContextUnavailableError as exc:
            raise ChatServiceError(
                "Historical context has been cleared; this action is unavailable."
            ) from exc
        except ValueError as exc:
            raise ChatServiceError(str(exc)) from exc
        return {
            "session_id": session_id,
            "message": replacement.content.get("message", []),
            "flags": resolve_webchat_request_flags(data),
            "locale": data.get("locale"),
            "selected_provider": data.get("selected_provider"),
            "selected_model": data.get("selected_model"),
            "_skip_user_history": True,
            "_turn_id": replacement.turn_id,
        }

    async def prepare_regenerate_message_payload_from_dashboard_payload(
        self,
        username: str,
        payload: object,
    ) -> dict:
        return await self.prepare_regenerate_message_payload(
            username,
            self._dashboard_payload(payload),
        )

    async def update_session_display_name(
        self,
        username: str,
        session_id: str,
        display_name,
    ) -> dict:
        session = await self.db.get_platform_session_by_id(session_id)
        if not session:
            raise ChatServiceError(f"Session {session_id} not found")
        if session.creator != username:
            raise ChatServiceError("Permission denied")

        await self.db.update_platform_session(
            session_id=session_id,
            display_name=display_name,
        )
        return {}

    async def update_session_display_name_from_dashboard_payload(
        self,
        username: str,
        payload: object,
    ) -> dict:
        data = self._dashboard_payload(payload)
        session_id = data.get("session_id")
        display_name = data.get("display_name")
        if not session_id:
            raise ChatServiceError("Missing key: session_id")
        if display_name is None:
            raise ChatServiceError("Missing key: display_name")
        return await self.update_session_display_name(
            username, session_id, display_name
        )

    @staticmethod
    def _dashboard_payload(payload: object) -> dict:
        if payload is None:
            raise ChatServiceError("Missing JSON body")
        if not isinstance(payload, dict):
            raise ChatServiceError("Invalid JSON body: expected object")
        return payload
