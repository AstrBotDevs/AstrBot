"""Lossless content-addressed storage (CAS) for oversized tool outputs, images, and audio."""

from __future__ import annotations

import base64
import hashlib
import io
import json
import mimetypes
import os
import re
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from astrbot.core import logger
from astrbot.core.agent.context.token_counter import EstimateTokenCounter
from astrbot.core.agent.message import Message
from astrbot.core.utils.astrbot_path import get_astrbot_data_path

CAS_TOOL_OUTPUT_TOKEN_THRESHOLD = 12_288
CAS_TOOL_OUTPUT_PREVIEW_MAX_TOKENS = 3_000
CAS_EXEMPT_TOOL_NAMES: frozenset[str] = frozenset(
    {"read_tool_output", "inspect_history_image"}
)
CAS_IMAGE_OFFLOAD_MIN_BYTES = 4096
CAS_AUDIO_OFFLOAD_MIN_BYTES = 4096
CAS_MAX_READ_CHARS = 32_000
CAS_MAX_READ_LINES = 500
CAS_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
TOOL_OUTPUT_REF_PREFIX = "[tool_output_ref "
HISTORY_IMAGE_REF_PREFIX = "[history_image "
HISTORY_AUDIO_REF_PREFIX = "[history_audio "

_DATA_IMAGE_URI_RE = re.compile(
    r"^data:(image/[a-z0-9.+-]+)(?:;[^,;]+)*;base64,(.+)$",
    re.IGNORECASE | re.DOTALL,
)
_DATA_AUDIO_URI_RE = re.compile(
    r"^data:(audio/[a-z0-9.+-]+)(?:;[^,;]+)*;base64,(.+)$",
    re.IGNORECASE | re.DOTALL,
)
_MIME_TO_EXT: dict[str, str] = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/webp": ".webp",
    "image/gif": ".gif",
    "image/bmp": ".bmp",
    "image/svg+xml": ".svg",
}
_AUDIO_MIME_TO_EXT: dict[str, str] = {
    "audio/mpeg": ".mp3",
    "audio/mp3": ".mp3",
    "audio/wav": ".wav",
    "audio/x-wav": ".wav",
    "audio/wave": ".wav",
    "audio/ogg": ".ogg",
    "audio/opus": ".opus",
    "audio/flac": ".flac",
    "audio/mp4": ".m4a",
    "audio/x-m4a": ".m4a",
    "audio/aac": ".aac",
    "audio/webm": ".webm",
    "audio/amr": ".amr",
    "audio/silk": ".silk",
}
_ALLOWED_IMAGE_EXTS: frozenset[str] = frozenset(_MIME_TO_EXT.values()) | {".bin"}
_ALLOWED_AUDIO_EXTS: frozenset[str] = frozenset(_AUDIO_MIME_TO_EXT.values()) | {".bin"}
_CAS_MAX_ORIGINAL_IMAGE_BYTES = 64 * 1024 * 1024
_IMAGE_MAGIC_MIMES: tuple[tuple[bytes, str], ...] = (
    (b"\x89PNG\r\n\x1a\n", "image/png"),
    (b"\xff\xd8\xff", "image/jpeg"),
    (b"GIF87a", "image/gif"),
    (b"GIF89a", "image/gif"),
    (b"BM", "image/bmp"),
)
_TOKEN_COUNTER = EstimateTokenCounter()


def _sniff_image_mime_type(data: bytes, filename: str | None = None) -> str:
    """Detect image MIME type from raw magic bytes, falling back to filename."""
    for prefix, mime_type in _IMAGE_MAGIC_MIMES:
        if data.startswith(prefix):
            return mime_type
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if filename:
        guessed, _ = mimetypes.guess_type(filename)
        if guessed and guessed.startswith("image/"):
            return "image/jpeg" if guessed == "image/jpg" else guessed
    return "image/png"


@dataclass(frozen=True, slots=True)
class ToolOutputCASRef:
    """Metadata handle for a lossless content-addressed tool output."""

    sha256: str
    size_bytes: int
    char_count: int
    line_count: int
    estimated_tokens: int
    path: Path


@dataclass(frozen=True, slots=True)
class ImageCASRef:
    """Metadata handle for a lossless content-addressed history image."""

    sha256: str
    mime_type: str
    width: int | None
    height: int | None
    size_bytes: int
    path: Path


@dataclass(frozen=True, slots=True)
class AudioCASRef:
    """Metadata handle for a lossless content-addressed history audio clip."""

    sha256: str
    mime_type: str
    size_bytes: int
    path: Path


def _atomic_write_bytes(target: Path, data: bytes) -> None:
    """Write immutable bytes atomically, deduplicating concurrent identical writes."""
    if target.is_file():
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = target.with_name(f".{target.name}.{uuid.uuid4().hex}.tmp")
    try:
        tmp_path.write_bytes(data)
        try:
            os.replace(tmp_path, target)
        except OSError:
            if target.is_file():
                tmp_path.unlink(missing_ok=True)
                return
            raise
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise


def _probe_image_dimensions(data: bytes) -> tuple[int | None, int | None]:
    """Read image width and height without modifying original pixels."""
    try:
        from PIL import Image as PILImage

        with PILImage.open(io.BytesIO(data)) as img:
            width, height = img.size
            return int(width), int(height)
    except Exception:
        return None, None


class ContentAddressedStore:
    """Content-addressed local store for immutable tool outputs, images, and audio."""

    def __init__(self, base_dir: Path | str | None = None) -> None:
        """Initialize the store with an optional root directory override.

        Args:
            base_dir: Optional directory path; defaults to ``<data>/cas``.
        """
        self._base_dir = Path(base_dir) if base_dir is not None else None

    @property
    def root_dir(self) -> Path:
        """Return the resolved CAS root directory.

        Returns:
            Path to the CAS storage root.
        """
        if self._base_dir is not None:
            return self._base_dir
        return Path(get_astrbot_data_path()) / "cas"

    @property
    def tool_outputs_dir(self) -> Path:
        """Return the directory holding archived tool outputs."""
        return self.root_dir / "tool_outputs"

    @property
    def images_dir(self) -> Path:
        """Return the directory holding archived history images."""
        return self.root_dir / "images"

    @property
    def audio_dir(self) -> Path:
        """Return the directory holding archived history audio clips."""
        return self.root_dir / "audio"

    def put_tool_output(
        self,
        content: str,
        *,
        estimated_tokens: int | None = None,
    ) -> ToolOutputCASRef:
        """Persist a tool output losslessly under its UTF-8 SHA-256 digest.

        Args:
            content: Full UTF-8 tool output string.
            estimated_tokens: Precomputed token estimate if already available.

        Returns:
            Immutable reference describing the stored artifact.
        """
        raw = content.encode("utf-8")
        digest = hashlib.sha256(raw).hexdigest()
        target = self.tool_outputs_dir / f"{digest}.txt"
        _atomic_write_bytes(target, raw)
        tokens = (
            estimated_tokens
            if estimated_tokens is not None
            else _TOKEN_COUNTER.count_tokens([Message(role="tool", content=content)])
        )
        return ToolOutputCASRef(
            sha256=digest,
            size_bytes=len(raw),
            char_count=len(content),
            line_count=content.count("\n") + (1 if content else 0),
            estimated_tokens=tokens,
            path=target,
        )

    def read_tool_output(
        self,
        sha256: str,
        *,
        offset: int = 0,
        limit: int = 4000,
        unit: Literal["chars", "lines"] = "chars",
    ) -> dict[str, Any] | None:
        """Read a paginated lossless slice of an archived tool output.

        Args:
            sha256: 64-character lowercase hex SHA-256 handle.
            offset: Starting character or line offset (0-based).
            limit: Maximum number of characters or lines to return.
            unit: Pagination unit (``"chars"`` or ``"lines"``).

        Returns:
            Structured slice dictionary, or ``None`` when not found or invalid.
        """
        normalized = sha256.strip().lower()
        if not CAS_SHA256_RE.fullmatch(normalized):
            return None
        target = self.tool_outputs_dir / f"{normalized}.txt"
        if not target.is_file():
            return None

        text = target.read_text(encoding="utf-8")
        safe_offset = max(0, int(offset))
        if unit == "lines":
            lines = text.splitlines(keepends=True)
            total = len(lines)
            safe_limit = max(1, min(int(limit), CAS_MAX_READ_LINES))
            selected = lines[safe_offset : safe_offset + safe_limit]
            chunk = "".join(selected)
            returned = len(selected)
            next_offset = safe_offset + returned
            return {
                "sha256": normalized,
                "unit": "lines",
                "offset": safe_offset,
                "returned": returned,
                "total": total,
                "total_chars": len(text),
                "has_more": next_offset < total,
                "next_offset": next_offset if next_offset < total else None,
                "content": chunk,
            }

        total_chars = len(text)
        safe_limit = max(1, min(int(limit), CAS_MAX_READ_CHARS))
        chunk = text[safe_offset : safe_offset + safe_limit]
        returned = len(chunk)
        next_offset = safe_offset + returned
        return {
            "sha256": normalized,
            "unit": "chars",
            "offset": safe_offset,
            "returned": returned,
            "total": total_chars,
            "total_lines": text.count("\n") + (1 if text else 0),
            "has_more": next_offset < total_chars,
            "next_offset": next_offset if next_offset < total_chars else None,
            "content": chunk,
        }

    def put_image_bytes(
        self,
        data: bytes,
        mime_type: str = "image/png",
    ) -> ImageCASRef:
        """Persist raw image bytes losslessly under their SHA-256 digest.

        Args:
            data: Exact encoded image bytes.
            mime_type: Image MIME type (e.g. ``image/png`` or ``image/jpeg``).

        Returns:
            Immutable reference describing the archived image.
        """
        normalized_mime = mime_type.strip().lower() or "image/png"
        if normalized_mime == "image/jpg":
            normalized_mime = "image/jpeg"
        ext = _MIME_TO_EXT.get(normalized_mime, ".bin")
        digest = hashlib.sha256(data).hexdigest()
        image_path = self.images_dir / f"{digest}{ext}"
        meta_path = self.images_dir / f"{digest}.meta.json"
        _atomic_write_bytes(image_path, data)
        width, height = _probe_image_dimensions(data)
        meta = {
            "sha256": digest,
            "mime_type": normalized_mime,
            "width": width,
            "height": height,
            "size_bytes": len(data),
            "ext": ext,
        }
        _atomic_write_bytes(
            meta_path,
            json.dumps(meta, ensure_ascii=False, sort_keys=True).encode("utf-8"),
        )
        return ImageCASRef(
            sha256=digest,
            mime_type=normalized_mime,
            width=width,
            height=height,
            size_bytes=len(data),
            path=image_path,
        )

    def put_image_data_url(
        self, data_url: str, *, min_bytes: int = 0
    ) -> ImageCASRef | None:
        """Decode a base64 ``data:image/...`` URI and archive its bytes in CAS.

        Args:
            data_url: Base64 image data URI.
            min_bytes: Minimum decoded byte size required to archive; images
                smaller than this threshold return ``None`` without writing.

        Returns:
            ``ImageCASRef`` on success, or ``None`` if the input is not a valid
            base64 image data URI or is below ``min_bytes``.
        """
        match = _DATA_IMAGE_URI_RE.match(data_url.strip())
        if not match:
            return None
        mime_type, payload = match.group(1), match.group(2)
        try:
            raw = base64.b64decode(payload, validate=False)
        except Exception:
            return None
        if not raw or len(raw) < min_bytes:
            return None
        return self.put_image_bytes(raw, mime_type=mime_type)

    def put_image_file(
        self, file_path: str | Path, *, min_bytes: int = 0
    ) -> ImageCASRef | None:
        """Read a local image file and archive its exact lossless bytes in CAS.

        Args:
            file_path: Path to the local original image file.
            min_bytes: Minimum file byte size required to archive.

        Returns:
            Immutable reference if archived, else ``None``.
        """
        path = Path(file_path)
        try:
            if not path.is_file():
                return None
            file_size = path.stat().st_size
            if (
                file_size <= 0
                or file_size < min_bytes
                or file_size > _CAS_MAX_ORIGINAL_IMAGE_BYTES
            ):
                return None
            raw = path.read_bytes()
        except OSError:
            return None
        if not raw or len(raw) < min_bytes:
            return None
        mime_type = _sniff_image_mime_type(raw, path.name)
        return self.put_image_bytes(raw, mime_type=mime_type)

    def read_image(self, sha256: str) -> tuple[bytes, str, dict[str, Any]] | None:
        """Load exact lossless image bytes and metadata by SHA-256 handle.

        Args:
            sha256: 64-character lowercase hex SHA-256 handle.

        Returns:
            Tuple of ``(raw_bytes, mime_type, metadata)`` if present, else ``None``.
        """
        normalized = sha256.strip().lower()
        if not CAS_SHA256_RE.fullmatch(normalized):
            return None
        meta_path = self.images_dir / f"{normalized}.meta.json"
        if not meta_path.is_file():
            return None
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except Exception:
            return None
        ext = meta.get("ext")
        if not isinstance(ext, str) or ext not in _ALLOWED_IMAGE_EXTS:
            return None
        image_path = self.images_dir / f"{normalized}{ext}"
        if not image_path.is_file():
            return None
        mime_type = str(meta.get("mime_type") or "image/png")
        return image_path.read_bytes(), mime_type, meta

    def put_audio_bytes(
        self,
        data: bytes,
        mime_type: str = "audio/mpeg",
    ) -> AudioCASRef:
        """Persist raw audio bytes losslessly under their SHA-256 digest.

        Args:
            data: Exact encoded audio bytes.
            mime_type: Audio MIME type (e.g. ``audio/mpeg`` or ``audio/wav``).

        Returns:
            Immutable reference describing the archived audio clip.
        """
        normalized_mime = mime_type.strip().lower() or "audio/mpeg"
        if normalized_mime == "audio/mp3":
            normalized_mime = "audio/mpeg"
        ext = _AUDIO_MIME_TO_EXT.get(normalized_mime, ".bin")
        digest = hashlib.sha256(data).hexdigest()
        audio_path = self.audio_dir / f"{digest}{ext}"
        meta_path = self.audio_dir / f"{digest}.meta.json"
        _atomic_write_bytes(audio_path, data)
        meta = {
            "sha256": digest,
            "mime_type": normalized_mime,
            "size_bytes": len(data),
            "ext": ext,
        }
        _atomic_write_bytes(
            meta_path,
            json.dumps(meta, ensure_ascii=False, sort_keys=True).encode("utf-8"),
        )
        return AudioCASRef(
            sha256=digest,
            mime_type=normalized_mime,
            size_bytes=len(data),
            path=audio_path,
        )

    def put_audio_data_url(
        self, data_url: str, *, min_bytes: int = 0
    ) -> AudioCASRef | None:
        """Decode a base64 ``data:audio/...`` URI and archive its bytes in CAS.

        Args:
            data_url: Base64 audio data URI.
            min_bytes: Minimum decoded byte size required to archive.

        Returns:
            Immutable reference if archived, else ``None``.
        """
        match = _DATA_AUDIO_URI_RE.match(data_url.strip())
        if not match:
            return None
        mime_type, payload = match.group(1), match.group(2)
        try:
            raw = base64.b64decode(payload, validate=False)
        except Exception:
            return None
        if not raw or len(raw) < min_bytes:
            return None
        return self.put_audio_bytes(raw, mime_type=mime_type)

    def read_audio(self, sha256: str) -> tuple[bytes, str, dict[str, Any]] | None:
        """Load exact lossless audio bytes and metadata by SHA-256 handle.

        Args:
            sha256: 64-character lowercase hex SHA-256 handle.

        Returns:
            Tuple of ``(raw_bytes, mime_type, metadata)`` if present, else ``None``.
        """
        normalized = sha256.strip().lower()
        if not CAS_SHA256_RE.fullmatch(normalized):
            return None
        meta_path = self.audio_dir / f"{normalized}.meta.json"
        if not meta_path.is_file():
            return None
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except Exception:
            return None
        ext = meta.get("ext")
        if not isinstance(ext, str) or ext not in _ALLOWED_AUDIO_EXTS:
            return None
        audio_path = self.audio_dir / f"{normalized}{ext}"
        if not audio_path.is_file():
            return None
        mime_type = str(meta.get("mime_type") or "audio/mpeg")
        return audio_path.read_bytes(), mime_type, meta


_DEFAULT_STORE = ContentAddressedStore()


def get_cas_store() -> ContentAddressedStore:
    """Return the process-wide default content-addressed store.

    Returns:
        Default ``ContentAddressedStore`` backed by ``<data>/cas``.
    """
    return _DEFAULT_STORE


def format_tool_output_cas_handle(
    content: str,
    ref: ToolOutputCASRef,
    *,
    max_preview_tokens: int = CAS_TOOL_OUTPUT_PREVIEW_MAX_TOKENS,
) -> str:
    """Build a deterministic, bounded head+tail summary with a CAS handle.

    Args:
        content: Full original UTF-8 tool output.
        ref: Stored CAS reference for ``content``.
        max_preview_tokens: Estimated token budget for the rendered handle.

    Returns:
        Immutable summary text referencing ``ref.sha256`` and ``read_tool_output``.
    """
    header = (
        f"{TOOL_OUTPUT_REF_PREFIX}sha256={ref.sha256} "
        f"bytes={ref.size_bytes} chars={ref.char_count} "
        f"lines={ref.line_count} est_tokens={ref.estimated_tokens}]"
    )
    footer = (
        f'[Use `read_tool_output(sha256="{ref.sha256}", offset=0, limit=4000)` '
        "to read any slice of the original lossless output.]"
    )
    overhead_tokens = _TOKEN_COUNTER.count_tokens(
        [Message(role="tool", content=f"{header}\n\n{footer}")]
    )
    preview_budget = max(64, max_preview_tokens - overhead_tokens - 32)

    # Approximate char budget conservatively, then shrink only if needed.
    max_chars = min(len(content), max(256, preview_budget * 3))
    while max_chars >= 64:
        head_len = max(32, int(max_chars * 0.6))
        tail_len = max(32, max_chars - head_len)
        if head_len + tail_len >= len(content):
            head_len = len(content) // 2
            tail_len = len(content) - head_len
        head = content[:head_len]
        tail = content[len(content) - tail_len :] if tail_len else ""
        omitted_chars = max(0, len(content) - len(head) - len(tail))
        omitted_slice = content[len(head) : len(content) - len(tail)]
        omitted_lines = omitted_slice.count("\n")
        marker = (
            f"... [{omitted_chars} chars, {omitted_lines} newlines omitted; "
            f'call `read_tool_output(sha256="{ref.sha256}", offset={len(head)}, limit=4000)`] ...'
        )
        candidate = f"{header}\n{head}\n{marker}\n{tail}\n{footer}"
        if (
            _TOKEN_COUNTER.count_tokens([Message(role="tool", content=candidate)])
            <= max_preview_tokens
        ):
            return candidate
        max_chars //= 2

    return f"{header}\n{footer}"


def format_history_image_cas_handle(
    ref: ImageCASRef,
    *,
    image_id: str | None = None,
) -> str:
    """Build a deterministic, pure-text CAS handle for a persisted history image.

    Args:
        ref: Stored CAS reference for the archived image.
        image_id: Optional caller-provided identifier (non-data-URI).

    Returns:
        Immutable handle string referencing ``ref.sha256`` and
        ``inspect_history_image``.
    """
    dims = (
        f"{ref.width}x{ref.height}"
        if ref.width is not None and ref.height is not None
        else "unknown"
    )
    source_suffix = ""
    if (
        isinstance(image_id, str)
        and image_id.strip()
        and not image_id.strip().lower().startswith("data:")
    ):
        clean_id = " ".join(image_id.strip().split())[:120]
        source_suffix = f' source="{clean_id}"'
    return (
        f"{HISTORY_IMAGE_REF_PREFIX}sha256={ref.sha256} "
        f"mime={ref.mime_type} dims={dims} bytes={ref.size_bytes}{source_suffix}] "
        "(Original image archived losslessly. "
        f'Call `inspect_history_image(sha256="{ref.sha256}")` '
        "to view original pixels on demand.)"
    )


def format_history_audio_cas_handle(
    ref: AudioCASRef,
    *,
    audio_id: str | None = None,
) -> str:
    """Build a deterministic, pure-text CAS handle for a persisted history audio clip.

    Args:
        ref: Stored CAS reference for the archived audio clip.
        audio_id: Optional caller-provided identifier (non-data-URI).

    Returns:
        Immutable handle string referencing ``ref.sha256``.
    """
    source_suffix = ""
    if (
        isinstance(audio_id, str)
        and audio_id.strip()
        and not audio_id.strip().lower().startswith("data:")
    ):
        clean_id = " ".join(audio_id.strip().split())[:120]
        source_suffix = f' source="{clean_id}"'
    return (
        f"{HISTORY_AUDIO_REF_PREFIX}sha256={ref.sha256} "
        f"mime={ref.mime_type} bytes={ref.size_bytes}{source_suffix}] "
        "(Original audio archived losslessly in CAS.)"
    )


def offload_messages_for_history(
    messages: list[dict[str, Any]],
    *,
    store: ContentAddressedStore | None = None,
    tool_token_threshold: int = CAS_TOOL_OUTPUT_TOKEN_THRESHOLD,
    image_min_bytes: int = CAS_IMAGE_OFFLOAD_MIN_BYTES,
    audio_min_bytes: int = CAS_AUDIO_OFFLOAD_MIN_BYTES,
) -> list[dict[str, Any]]:
    """Deterministically offload oversized tool outputs, images, and audio to CAS.

    This transform is copy-on-write and idempotent: messages already containing
    CAS handles, tool outputs below ``tool_token_threshold``, and tiny media
    below ``image_min_bytes`` / ``audio_min_bytes`` are returned unchanged so
    event-backed ``reconcile_history()`` stays append-only and KV-cache prefixes
    remain byte-for-byte stable across turns.

    Args:
        messages: Serialized conversation messages about to be persisted.
        store: Optional CAS store override; defaults to ``get_cas_store()``.
        tool_token_threshold: Estimated token threshold above which tool outputs
            are archived into CAS.
        image_min_bytes: Minimum byte size required to archive persisted images
            into CAS.
        audio_min_bytes: Minimum decoded audio byte size required to archive
            persisted audio data URIs into CAS.

    Returns:
        History message list with oversized tool outputs and non-temporary
        persisted image/audio payloads replaced by lossless CAS handles.
    """
    cas = store or get_cas_store()
    changed_any = False
    result: list[dict[str, Any]] = []
    tool_call_names: dict[str, str] = {}

    for msg in messages:
        if not isinstance(msg, dict):
            result.append(msg)
            continue

        role = msg.get("role")
        content = msg.get("content")
        updated_msg = msg

        if role == "assistant":
            raw_tool_calls = msg.get("tool_calls")
            if isinstance(raw_tool_calls, list):
                for tool_call in raw_tool_calls:
                    if not isinstance(tool_call, dict):
                        continue
                    call_id = tool_call.get("id")
                    function = tool_call.get("function")
                    func_name = (
                        function.get("name") if isinstance(function, dict) else None
                    )
                    if (
                        isinstance(call_id, str)
                        and call_id
                        and isinstance(func_name, str)
                    ):
                        tool_call_names[call_id] = func_name

        tool_name = (
            msg.get("name") or tool_call_names.get(str(msg.get("tool_call_id") or ""))
            if role == "tool"
            else None
        )
        is_exempt_tool = role == "tool" and tool_name in CAS_EXEMPT_TOOL_NAMES

        if role == "tool" and isinstance(content, str):
            if (
                not is_exempt_tool
                and content
                and not content.startswith(TOOL_OUTPUT_REF_PREFIX)
            ):
                est = _TOKEN_COUNTER.count_tokens(
                    [Message(role="tool", content=content)]
                )
                if est > tool_token_threshold:
                    try:
                        ref = cas.put_tool_output(content, estimated_tokens=est)
                        updated_msg = {
                            **msg,
                            "content": format_tool_output_cas_handle(content, ref),
                        }
                        changed_any = True
                    except Exception as exc:
                        logger.warning(
                            "Failed to offload oversized tool output to CAS: %s", exc
                        )
        elif isinstance(content, list):
            new_parts: list[Any] | None = None
            for idx, part in enumerate(content):
                if not isinstance(part, dict) or part.get("_no_save"):
                    if isinstance(part, dict) and "_cas_original_path" in part:
                        cleaned_part = {
                            k: v for k, v in part.items() if k != "_cas_original_path"
                        }
                        if new_parts is None:
                            new_parts = list(content[:idx])
                        new_parts.append(cleaned_part)
                    elif new_parts is not None:
                        new_parts.append(part)
                    continue

                replacement: dict[str, Any] | None = None
                part_type = part.get("type")
                if part_type == "image_url":
                    img_obj = part.get("image_url")
                    url = (
                        img_obj.get("url")
                        if isinstance(img_obj, dict)
                        else img_obj
                        if isinstance(img_obj, str)
                        else None
                    )
                    image_id = img_obj.get("id") if isinstance(img_obj, dict) else None
                    orig_path = part.get("_cas_original_path")
                    ref = None
                    if isinstance(orig_path, str) and orig_path:
                        try:
                            ref = cas.put_image_file(
                                orig_path, min_bytes=image_min_bytes
                            )
                        except Exception as exc:
                            logger.warning(
                                "Failed to archive original history image to CAS: %s",
                                exc,
                            )
                            ref = None
                    if (
                        ref is None
                        and isinstance(url, str)
                        and url.strip().lower().startswith("data:image/")
                    ):
                        try:
                            ref = cas.put_image_data_url(url, min_bytes=image_min_bytes)
                        except Exception as exc:
                            logger.warning(
                                "Failed to archive history image to CAS: %s", exc
                            )
                            ref = None
                    if ref is not None:
                        replacement = {
                            "type": "text",
                            "text": format_history_image_cas_handle(
                                ref, image_id=image_id
                            ),
                        }
                    elif "_cas_original_path" in part:
                        replacement = {
                            k: v for k, v in part.items() if k != "_cas_original_path"
                        }
                elif part_type == "audio_url":
                    audio_obj = part.get("audio_url")
                    url = (
                        audio_obj.get("url")
                        if isinstance(audio_obj, dict)
                        else audio_obj
                        if isinstance(audio_obj, str)
                        else None
                    )
                    audio_id = (
                        audio_obj.get("id") if isinstance(audio_obj, dict) else None
                    )
                    if isinstance(url, str) and url.strip().lower().startswith(
                        "data:audio/"
                    ):
                        try:
                            audio_ref = cas.put_audio_data_url(
                                url, min_bytes=audio_min_bytes
                            )
                        except Exception as exc:
                            logger.warning(
                                "Failed to archive history audio to CAS: %s", exc
                            )
                            audio_ref = None
                        if audio_ref is not None:
                            replacement = {
                                "type": "text",
                                "text": format_history_audio_cas_handle(
                                    audio_ref, audio_id=audio_id
                                ),
                            }
                elif role == "tool" and not is_exempt_tool and part_type == "text":
                    text_val = part.get("text")
                    if (
                        isinstance(text_val, str)
                        and text_val
                        and not text_val.startswith(TOOL_OUTPUT_REF_PREFIX)
                    ):
                        est = _TOKEN_COUNTER.count_tokens(
                            [Message(role="tool", content=text_val)]
                        )
                        if est > tool_token_threshold:
                            try:
                                ref = cas.put_tool_output(
                                    text_val, estimated_tokens=est
                                )
                                replacement = {
                                    **part,
                                    "text": format_tool_output_cas_handle(
                                        text_val, ref
                                    ),
                                }
                            except Exception as exc:
                                logger.warning(
                                    "Failed to offload tool text part to CAS: %s", exc
                                )

                if replacement is not None:
                    if new_parts is None:
                        new_parts = list(content[:idx])
                    new_parts.append(replacement)
                elif new_parts is not None:
                    new_parts.append(part)

            if new_parts is not None:
                updated_msg = {**msg, "content": new_parts}
                changed_any = True

        result.append(updated_msg)

    return result if changed_any else messages
