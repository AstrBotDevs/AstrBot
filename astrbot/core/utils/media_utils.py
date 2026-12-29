"""Media file utilities.

Provides shared media reference materialization, format conversion, duration
probing, and image compression helpers.
"""

import asyncio
import base64
import binascii
import errno
import io
import math
import mimetypes
import os
import re
import shutil
import stat
import struct
import subprocess
import tempfile
from collections.abc import AsyncIterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import TypeAlias
from urllib.parse import unquote, urlparse, urlsplit
from urllib.request import url2pathname
from uuid import uuid4

from aiohttp import ClientError
from PIL import Image as PILImage
from PIL import ImageOps

from astrbot import logger
from astrbot.core.utils.astrbot_path import get_astrbot_temp_path
from astrbot.core.utils.datetime_utils import generate_timestamp_id
from astrbot.core.utils.io import DownloadFileHTTPError, download_file
from astrbot.core.utils.tencent_record_helper import (
    tencent_silk_to_wav,
    wav_to_tencent_silk,
)

IMAGE_COMPRESS_DEFAULT_MAX_SIZE = 1280
IMAGE_COMPRESS_DEFAULT_QUALITY = 95
IMAGE_COMPRESS_DEFAULT_OPTIMIZE = True
IMAGE_COMPRESS_DEFAULT_MIN_FILE_SIZE_MB = 1.0
# Model image inputs larger than this are skipped before decoding.
MODEL_IMAGE_MAX_INPUT_BYTES = 64 * 1024 * 1024
# Bound both compressed data and decoded pixels across concurrent agent turns.
INLINE_IMAGE_MAX_BYTES = 16 * 1024 * 1024
INLINE_IMAGE_MAX_PIXELS = 4096 * 4096
_IMAGE_VALIDATOR = ThreadPoolExecutor(max_workers=1, thread_name_prefix="inline-image")

MEDIA_MIME_EXTENSIONS = {
    "audio/wav": ".wav",
    "audio/wave": ".wav",
    "audio/x-wav": ".wav",
    "audio/mpeg": ".mp3",
    "audio/mp3": ".mp3",
    "audio/ogg": ".ogg",
    "audio/opus": ".opus",
    "audio/flac": ".flac",
    "audio/aac": ".aac",
    "audio/amr": ".amr",
    "audio/silk": ".silk",
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/gif": ".gif",
    "image/webp": ".webp",
    "image/bmp": ".bmp",
    "image/tiff": ".tiff",
    "image/avif": ".avif",
    "image/heic": ".heic",
    "image/heif": ".heif",
    "video/mp4": ".mp4",
    "video/webm": ".webm",
    "video/quicktime": ".mov",
}

# Magic-byte prefixes for O(1) image MIME sniffing; unknown headers fall
# back to the caller-provided default instead of decoding the file.
_IMAGE_HEADER_SIZE = 32
_IMAGE_MAGIC_MIME_TYPES = (
    (b"\x89PNG\r\n\x1a\n", "image/png"),
    (b"\xff\xd8\xff", "image/jpeg"),
    (b"GIF87a", "image/gif"),
    (b"GIF89a", "image/gif"),
    (b"BM", "image/bmp"),
    (b"II*\x00", "image/tiff"),
    (b"MM\x00*", "image/tiff"),
)

ANIMATED_MONTAGE_GRID = 3
"""Animated images become a grid x grid frame montage (contact sheet)."""

ANIMATED_MONTAGE_FRAME_COUNT = ANIMATED_MONTAGE_GRID * ANIMATED_MONTAGE_GRID

AUDIO_FORMAT_MIME_TYPES = {
    "aac": "audio/aac",
    "amr": "audio/amr",
    "flac": "audio/flac",
    "mp3": "audio/mp3",
    "mp4": "audio/mp4",
    "ogg": "audio/ogg",
    "opus": "audio/opus",
    "silk": "audio/silk",
    "tencent_silk": "audio/silk",
    "wav": "audio/wav",
}

DEFAULT_MEDIA_SUFFIXES = {
    "audio": ".wav",
    "image": ".bin",
    "video": ".mp4",
    "file": ".bin",
}


MediaRefStr: TypeAlias = str
"""
A media reference string accepted by MediaResolver: local path, file URI, HTTP(S),
base64://, data URI, or legacy bare base64.

Examples:
    Local path: ``/tmp/image.png``
    File URI: ``file:///tmp/image.png``
    HTTP(S) URL: ``https://example.com/image.png``
    base64:// payload: ``base64://iVBORw0KGgo...``
    Data URI: ``data:image/png;base64,iVBORw0KGgo...``
    Legacy bare base64: ``iVBORw0KGgo...``
"""


@dataclass(slots=True)
class _MediaDataFields:
    """Keep the public constructor, equality and serialization based on raw data."""

    base64_data: str
    mime_type: str
    format: str | None = None


class ResolvedMediaData(_MediaDataFields):
    """Base64 media bytes plus the metadata needed by provider payloads.

    Attributes:
        base64_data: Raw base64 payload without a ``data:`` URI prefix.
        mime_type: MIME type to send with provider payloads.
        format: Optional normalized media format, such as ``wav`` for audio.
    """

    __slots__ = ("_data",)

    @property
    def base64_data(self) -> str:
        """Split a verified inline URL only when a caller needs the bare payload."""
        if self._data.startswith("data:"):
            # Keep just one representation, even after repeated raw reads.
            self._data = self._data[self._data.index(",") + 1 :]
        return self._data

    @base64_data.setter
    def base64_data(self, value: str) -> None:
        self._data = value

    def to_bytes(self) -> bytes:
        """Decode the base64 payload, accepting missing padding."""
        return _decode_base64_payload(
            self.base64_data,
            error_message="invalid resolved media base64 data",
        )

    def to_data_url(self) -> str:
        """Return a ``data:<mime>;base64,...`` URL for multimodal providers."""
        prefix = f"data:{self.mime_type};base64,"
        if self._data.startswith(prefix):
            return self._data
        return prefix + self.base64_data


@dataclass(slots=True)
class _LocalMediaFile:
    path: Path
    mime_type: str | None = None
    cleanup_paths: list[Path] = field(default_factory=list)


@dataclass(slots=True)
class ResolvedMediaFile:
    """A media reference resolved to a local path.

    ``cleanup_paths`` contains temporary files owned by the resolver. Callers that
    use ``MediaResolver.as_path()`` get automatic cleanup; callers that need to
    keep a path after the resolver returns should use ``MediaResolver.to_path()``.
    """

    source_ref: MediaRefStr
    media_type: str
    path: Path
    mime_type: str | None = None
    format: str | None = None
    cleanup_paths: list[Path] = field(default_factory=list)

    def read_bytes(self) -> bytes:
        """Read the resolved local file."""
        return self.path.read_bytes()

    def to_base64(self) -> str:
        """Read the resolved local file and return raw base64 data."""
        return base64.b64encode(self.read_bytes()).decode("utf-8")

    def to_data_url(self) -> str:
        """Read the resolved local file and return a data URL."""
        mime_type = self.mime_type or "application/octet-stream"
        return f"data:{mime_type};base64,{self.to_base64()}"

    def open(self, mode: str = "rb"):
        """Open the resolved local file."""
        return self.path.open(mode)

    def detach(self) -> None:
        """Keep temporary files alive after resolver cleanup would normally run."""

        self.cleanup_paths.clear()

    def cleanup(self) -> None:
        _cleanup_paths(self.cleanup_paths)


# Rejection-only guard matching any prefix CPython's urlsplit() can normalize
# to the "file" scheme, keeping large data:/base64:// refs out of its LRU cache.
_FILE_SCHEME_PREFIX = re.compile(
    r"[\x00-\x20]*f[\t\r\n]*i[\t\r\n]*l[\t\r\n]*e[\t\r\n]*:",
    re.ASCII | re.IGNORECASE,
)


def is_file_uri(value: object) -> bool:
    """Return whether a value is a ``file:`` URI.

    Args:
        value: Candidate media reference or local path.

    Returns:
        ``True`` only for string values whose parsed URI scheme is ``file``.
    """

    if not isinstance(value, str):
        return False
    if not _FILE_SCHEME_PREFIX.match(value):
        return False
    try:
        return urlsplit(value).scheme.lower() == "file"
    except ValueError:
        return False


def file_uri_to_path(file_uri: MediaRefStr) -> str:
    """Normalize file URIs to local filesystem paths.

    Args:
        file_uri: A ``file:`` URI or a plain filesystem path.

    Returns:
        The local filesystem path decoded with standard-library URL path rules.
        Non-``file:`` inputs are returned unchanged for convenience.
    """

    if not is_file_uri(file_uri):
        return file_uri

    parsed = urlparse(file_uri)
    netloc = parsed.netloc or ""
    path = parsed.path or ""
    if netloc and netloc.lower() != "localhost":
        if len(netloc) == 2 and netloc[1] == ":" and netloc[0].isalpha():
            return str(Path(url2pathname(f"{netloc}{path}")))
        return str(Path(url2pathname(f"//{netloc}{path}")))

    path = url2pathname(path)
    # url2pathname keeps "/" on POSIX but converts it to "\" on Windows, so
    # accept both prefixes before the drive colon.
    if (
        len(path) >= 4
        and path[0] in ("/", "\\")
        and path[2] == ":"
        and path[1].isalpha()
    ):
        path = path[1:]
    elif os.name != "nt" and path.startswith("//"):
        # Older AstrBot builds generated file:////path for POSIX absolute paths.
        path = "/" + path.lstrip("/")
    return str(Path(path))


def _extension_from_mime_type(mime_type: str | None) -> str | None:
    """Return a filesystem suffix for a MIME type, if one is known."""
    if not mime_type:
        return None
    normalized = mime_type.split(";", 1)[0].strip().lower()
    if not normalized:
        return None
    return MEDIA_MIME_EXTENSIONS.get(normalized) or mimetypes.guess_extension(
        normalized
    )


def _temp_media_path(media_type: str, suffix: str) -> Path:
    """Create a unique path under AstrBot's temp directory for materialized media."""
    temp_dir = Path(get_astrbot_temp_path())
    temp_dir.mkdir(parents=True, exist_ok=True)
    safe_media_type = "".join(
        char if char.isalnum() or char in {"_", "-"} else "_" for char in media_type
    )
    return temp_dir / f"media_{safe_media_type}_{generate_timestamp_id()}{suffix}"


def _parse_base64_data_uri(data_uri: str) -> tuple[str | None, bytes]:
    """Parse a base64 data URI and return ``(mime_type, decoded_bytes)``."""
    separator = data_uri.find(",")
    if separator < 0 or data_uri[:5].lower() != "data:":
        raise ValueError("invalid data URI")

    header_body = data_uri[5:separator]
    header_parts = header_body.split(";") if header_body else []
    mime_type = header_parts[0].strip() if header_parts and header_parts[0] else None
    if not any(part.lower() == "base64" for part in header_parts[1:]):
        raise ValueError("data URI is not base64 encoded")

    return mime_type, _decode_base64_payload(
        data_uri,
        offset=separator + 1,
        error_message="invalid base64 data URI payload",
    )


def _decode_base64_payload(
    payload: str,
    *,
    error_message: str,
    validate: bool = False,
    offset: int = 0,
) -> bytes:
    """Decode a base64 payload while tolerating omitted padding.

    Args:
        payload: Base64 payload, optionally prefixed by a URI header.
        error_message: Message to use when decoding fails.
        validate: Whether to ask ``base64.b64decode`` to reject non-base64
            characters.
        offset: Payload start, to avoid copying the complete encoded input.

    Returns:
        Decoded bytes.

    Raises:
        ValueError: Raised when the payload cannot be decoded.
    """
    # CPython holds the GIL during b64decode, even on a worker thread.
    # Decode complete quartets in small batches. Keep the permissive decoder
    # below for whitespace, non-alphabet characters and unusual padding.
    chunk_size = 512 * 1024
    if len(payload) - offset > chunk_size:
        with io.BytesIO() as decoded:
            for start in range(offset, len(payload), chunk_size):
                block = payload[start : start + chunk_size]
                if start + chunk_size < len(payload) and "=" in block:
                    break
                if len(block) % 4:
                    block += "=" * (-len(block) % 4)
                try:
                    decoded.write(base64.b64decode(block, validate=True))
                except ValueError:
                    break
            else:
                return decoded.getvalue()

    payload = "".join(payload[offset:].split())
    missing_padding = len(payload) % 4
    if missing_padding:
        payload += "=" * (4 - missing_padding)

    try:
        return base64.b64decode(payload, validate=validate)
    except (binascii.Error, ValueError) as exc:
        raise ValueError(error_message) from exc


def describe_media_ref(media_ref: object | None) -> str:
    """Return a log-safe description of a media reference.

    Args:
        media_ref: Original media reference from a platform, plugin, or provider
            request. It may contain a signed URL or a large base64 payload.

    Returns:
        A short description that avoids logging query strings, tokens, and base64
        payload contents.
    """

    if not media_ref:
        return "<empty media ref>"
    if not isinstance(media_ref, str):
        return f"media ref type={type(media_ref).__name__}"

    ref_len = len(media_ref)
    if media_ref.startswith("data:"):
        comma_idx = media_ref.find(",")
        header = media_ref[:comma_idx] if comma_idx != -1 else media_ref
        payload_len = ref_len - comma_idx - 1 if comma_idx != -1 else 0
        mime_type = header[5:].split(";", 1)[0] or "unknown"
        return f"data URI mime={mime_type!r} payload_len={payload_len}"

    if media_ref.startswith("base64://"):
        return f"base64 media payload_len={ref_len - len('base64://')}"

    # Skip URL parsing (and its global LRU cache) for plain ASCII strings
    # without scheme or IPv6 delimiters, such as bare base64 payloads.
    if not (
        media_ref.isascii()
        and ":" not in media_ref
        and "[" not in media_ref
        and "]" not in media_ref
    ):
        parsed = urlparse(media_ref)
        if parsed.scheme in {"http", "https"}:
            filename = Path(unquote(parsed.path or "")).name
            suffix = f" file={filename!r}" if filename else ""
            return f"{parsed.scheme} URL host={parsed.netloc!r}{suffix} len={ref_len}"

        if is_file_uri(media_ref):
            filename = Path(file_uri_to_path(media_ref)).name
            return f"file URI name={filename!r} len={ref_len}"

    media_path_exists = False
    try:
        media_path_exists = Path(media_ref).exists()
    except OSError:
        pass
    if not media_path_exists:
        compact = "".join(media_ref.split())
        if compact:
            try:
                _decode_base64_payload(
                    compact,
                    error_message="invalid bare base64 media payload",
                    validate=True,
                )
            except ValueError:
                pass
            else:
                return f"bare base64 media payload_len={len(compact)}"

    if not media_path_exists:
        return f"unresolved media ref name={Path(media_ref).name!r} len={ref_len}"

    return f"local media path name={Path(media_ref).name!r} len={ref_len}"


def detect_image_mime_type(
    image_source: bytes | str | Path,
    *,
    default_mime_type: str | None = "image/jpeg",
) -> str | None:
    """Detect an image MIME type by sniffing the file header.

    Only the first bytes of the input are read, so detection cost and memory
    stay constant regardless of file size.

    Args:
        image_source: Encoded image bytes or a local image path to inspect.
        default_mime_type: MIME type to return when detection fails.

    Returns:
        The detected MIME type, or ``default_mime_type`` when the header does
        not match a known image format.
    """

    try:
        if isinstance(image_source, bytes):
            header = image_source[:_IMAGE_HEADER_SIZE]
        else:
            with open(image_source, "rb") as image_file:
                header = image_file.read(_IMAGE_HEADER_SIZE)
    except OSError:
        return default_mime_type

    if len(header) >= 12:
        if header[:4] == b"RIFF" and header[8:12] == b"WEBP":
            return "image/webp"
        if header[4:8] == b"ftyp" and (b"avif" in header[8:] or b"avis" in header[8:]):
            return "image/avif"
    for magic, mime_type in _IMAGE_MAGIC_MIME_TYPES:
        if header.startswith(magic):
            return mime_type
    return default_mime_type


def _heif_mime_type(raw: bytes) -> str | None:
    """Recognize HEIF containers even when Pillow has no HEIF decoder."""
    size = int.from_bytes(raw[:4], "big")
    if raw[4:8] != b"ftyp" or not 16 <= size <= len(raw) - 8 or size % 4:
        return None
    if raw[8:12] in (b"heic", b"heix", b"hevc", b"hevx"):
        mime = "image/heic"
    elif raw[8:12] in (b"mif1", b"msf1"):
        mime = "image/heif"
    else:
        return None

    # Require complete boxes, not just a recognizable file type header.
    offset = size
    has_meta = has_data = False
    while offset < len(raw):
        size, kind = struct.unpack_from(">I4s", raw, offset)
        header = 8
        if size == 1:
            size = struct.unpack_from(">Q", raw, offset + 8)[0]
            header = 16
        elif size == 0:
            size = len(raw) - offset
        if size < header or offset + size > len(raw):
            return None
        if kind == b"meta" and size > header + 4:
            has_meta = True
            has_data |= raw.find(b"idat", offset + header, offset + size) != -1
        elif kind == b"mdat" and size > header:
            has_data = True
        offset += size
    return mime if has_meta and has_data else None


def _tool_preview_mime_type(raw: bytes) -> str | None:
    """Check raster originals that require conversion before model review."""
    if raw.startswith(b"\x00\x00\x01\x00"):
        # Pillow decodes ICO during open(). Check the embedded PNG or DIB
        # dimensions first, since the directory's sizes can be misleading.
        (count,) = struct.unpack_from("<H", raw, 4)
        for index in range(count):
            size, start = struct.unpack_from("<II", raw, 14 + 16 * index)
            if start + size > len(raw):
                return None
            if raw.startswith(b"\x89PNG\r\n\x1a\n", start):
                width, height = struct.unpack_from(">II", raw, start + 16)
            else:
                # DIB height includes both the image and its transparency mask.
                (header,) = struct.unpack_from("<I", raw, start)
                width, height = struct.unpack_from(
                    "<HH" if header == 12 else "<Ii", raw, start + 4
                )
                height = abs(height) // 2
            if width * height > INLINE_IMAGE_MAX_PIXELS:
                return None

    # Do not try arbitrary Pillow plugins, such as EPS invoking Ghostscript.
    with PILImage.open(io.BytesIO(raw), formats=("ICO", "PPM")) as image:
        if image.width * image.height > INLINE_IMAGE_MAX_PIXELS:
            return None
        image.load()
        return image.get_format_mimetype()


def validate_inline_image(
    payload: str, for_tool_preview: bool = False
) -> ResolvedMediaData | None:
    """Check image data without trusting the supplied MIME label.

    Args:
        payload: Base64 data or a complete base64 data URI.
        for_tool_preview: Accept additional originals converted by prepare_model_image.

    Returns:
        Normalized image data, or None for invalid or oversized inputs.
        HEIC and HEIF are checked at the container level for remote decoders.
    """
    max_encoded = 4 * ((INLINE_IMAGE_MAX_BYTES + 2) // 3)
    offset = 0
    if payload[:5].lower() == "data:":
        offset = payload.find(",") + 1
        if offset < 13 or payload[offset - 8 : offset].lower() != ";base64,":
            return None
    if not 0 < len(payload) - offset <= max_encoded or not payload.isascii():
        return None
    try:
        # Keep canonical URLs intact, but still check their pixels for corruption.
        canonical_mime = _canonical_image_data_url_mime(payload)
        if not canonical_mime:
            payload = payload[offset:].translate(str.maketrans("", "", " \t\r\n\v\f"))
            payload += "=" * (-len(payload) % 4)
            offset = 0
        raw = _decode_base64_payload(
            payload, error_message="Invalid image", validate=True, offset=offset
        )
        if len(raw) > INLINE_IMAGE_MAX_BYTES:
            return None
        mime = canonical_mime or detect_image_mime_type(raw, default_mime_type=None)
        if mime is None:
            mime = _heif_mime_type(raw)
            if mime is None and for_tool_preview:
                mime = _tool_preview_mime_type(raw)
            if mime is None:
                return None
        else:
            with PILImage.open(io.BytesIO(raw)) as image:
                if image.width * image.height > INLINE_IMAGE_MAX_PIXELS:
                    return None
                if image.format == "PNG":
                    # verify() checks chunk CRCs, but does not decode IDAT.
                    image.verify()
                    with PILImage.open(io.BytesIO(raw)) as pixels:
                        pixels.load()
                else:
                    image.load()
        return ResolvedMediaData(base64_data=payload, mime_type=mime)
    except PILImage.DecompressionBombError:
        return None
    except Exception as exc:
        if is_recoverable_image_error(exc):
            return None
        raise


async def validate_inline_image_async(
    payload: str, *, for_tool_preview: bool = False
) -> ResolvedMediaData | None:
    """Validate one image off the event loop with bounded decoder concurrency.

    Args:
        payload: Base64 image data or a complete base64 data URI.
        for_tool_preview: Allow originals that the tool preview pipeline converts.

    Returns:
        The validated image, or None if validation failed.
    """
    return await asyncio.get_running_loop().run_in_executor(
        _IMAGE_VALIDATOR, validate_inline_image, payload, for_tool_preview
    )


def _canonical_image_data_url_mime(ref: str) -> str | None:
    """Identify inline images that would survive resolution byte for byte.

    Args:
        ref: Potential image data URL from a request or persisted history.

    Returns:
        The verified MIME type, or None if normal resolution is needed.
    """
    if not ref.startswith("data:image/"):
        return None
    # Scan the alphabet without slicing the full payload or caching the URL.
    match = re.fullmatch(
        r"data:image/[a-z0-9.+-]++;base64,([A-Za-z0-9+/]++={0,2})", ref
    )
    if not match:
        return None
    start = match.start(1)
    if (len(ref) - start) % 4:
        return None
    # Only the final quartet can contain non-canonical padding bits.
    if (
        ref.endswith("=")
        and base64.b64encode(base64.b64decode(ref[-4:])).decode() != ref[-4:]
    ):
        return None
    # Decode only enough complete base64 quartets for the MIME sniffer.
    header_chars = 4 * ((_IMAGE_HEADER_SIZE + 2) // 3)
    header = base64.b64decode(ref[start : start + header_chars])
    mime = detect_image_mime_type(header, default_mime_type=None)
    return mime if mime and ref.startswith(f"data:{mime};base64,") else None


async def detect_image_mime_type_async(
    image_source: bytes | str | Path,
    *,
    default_mime_type: str | None = "image/jpeg",
) -> str | None:
    """Detect an image MIME type without blocking the event loop.

    Args:
        image_source: Encoded image bytes or a local image path to inspect.
        default_mime_type: MIME type to return when detection fails.

    Returns:
        The detected MIME type, or ``default_mime_type`` when detection fails or
        the format is unknown.
    """

    return await asyncio.to_thread(
        detect_image_mime_type,
        image_source,
        default_mime_type=default_mime_type,
    )


def _guess_mime_type(path: Path, fallback: str | None = None) -> str | None:
    """Guess a MIME type from a filename, with an optional fallback."""
    return mimetypes.guess_type(path.name)[0] or fallback


_BASE64_AUDIO_HEADER_CHARS = 64
"""Base64 characters decoded for audio header sniffing (about 48 bytes)."""


def detect_audio_mime_type(
    data: bytes | None,
    *,
    default_mime_type: str = "audio/mpeg",
) -> str:
    """Detect an audio MIME type by sniffing the payload header.

    Only the first bytes of the payload are inspected, so detection cost and
    memory stay constant regardless of the payload size.

    Args:
        data: Encoded audio bytes, or ``None`` when no payload is available.
        default_mime_type: MIME type to return when detection fails.

    Returns:
        The detected MIME type, or ``default_mime_type`` when the header does
        not match a known audio format.
    """

    header = (data or b"")[:64]
    format_name = _detect_audio_format_from_header(header)
    if format_name == "mp3":
        # ``audio/mp3`` is a legacy alias; emit the registered type.
        return "audio/mpeg"
    return AUDIO_FORMAT_MIME_TYPES.get(format_name, default_mime_type)


def detect_audio_mime_type_from_base64(
    base64_data: str | None,
    *,
    default_mime_type: str = "audio/mpeg",
) -> str:
    """Detect an audio MIME type from the leading base64 characters.

    Decoding only the head keeps large payloads from being materialized twice.

    Args:
        base64_data: Raw base64 payload without a ``data:`` URI prefix.
        default_mime_type: MIME type to return when detection fails.

    Returns:
        The detected MIME type, or ``default_mime_type`` when the header does
        not match a known audio format.
    """

    prefix = (base64_data or "")[:_BASE64_AUDIO_HEADER_CHARS]
    if not prefix:
        return default_mime_type
    try:
        header = base64.b64decode(prefix + "=" * (-len(prefix) % 4))
    except (binascii.Error, ValueError):
        return default_mime_type
    return detect_audio_mime_type(header, default_mime_type=default_mime_type)


def _cleanup_paths(cleanup_paths: list[Path] | None) -> None:
    """Best-effort cleanup for temporary files created by the resolver."""
    for cleanup_path in cleanup_paths or []:
        try:
            cleanup_path.unlink(missing_ok=True)
        except Exception as exc:
            logger.warning("Failed to cleanup %s: %s", cleanup_path, exc)


async def _write_inline_media(path: Path, data: bytes) -> None:
    """Finish the pending file write before cleaning up on cancellation.

    Args:
        path: New resolver-owned temporary path.
        data: Decoded media payload.
    """
    write = asyncio.create_task(asyncio.to_thread(path.write_bytes, data))
    try:
        await asyncio.shield(write)
    except (Exception, asyncio.CancelledError):
        try:
            await write
        finally:
            _cleanup_paths([path])
        raise


async def _materialize_media_ref(
    media_ref: MediaRefStr,
    *,
    media_type: str = "file",
    default_suffix: str | None = None,
) -> _LocalMediaFile:
    """Resolve a plugin-facing media reference to a local file.

    Supported references: local paths, file:// URIs, http(s) URLs, base64://,
    data:*;base64,... URIs, and legacy bare base64 payloads.

    Image references are read as soon as they are resolved, so an image must
    resolve to a real file. Audio, video and generic file references may point to
    a local path that does not exist yet: platforms such as NapCat can hand over a
    path before the file is readable, and those callers convert or retry later.

    Args:
        media_ref: Original media reference from a platform, plugin, or history.
        media_type: Logical media family used for temp filenames and defaults.
        default_suffix: Suffix to use when the reference does not carry one.

    Raises:
        FileNotFoundError: If an image reference is neither an existing file nor a
            supported URL or base64 payload, or if an image file URI does not
            exist. Audio, video and file references do not raise for a missing
            path; they return it so the caller can retry later.
        ValueError: If the reference points to an existing path that is not a
            regular file.
    """

    cleanup_paths: list[Path] = []
    suffix = default_suffix or DEFAULT_MEDIA_SUFFIXES.get(media_type, ".bin")

    if media_ref.startswith(("http://", "https://")):
        if media_type == "image":
            target_path = _temp_media_path("image", ".bin")
        else:
            parsed = urlparse(media_ref)
            target_suffix = Path(parsed.path).suffix or suffix
            target_path = _temp_media_path(media_type, target_suffix)
        cleanup_paths.append(target_path)
        try:
            await download_file(media_ref, str(target_path))
            mime_type = _guess_mime_type(target_path)
            if media_type == "image":
                detected_mime_type = await detect_image_mime_type_async(
                    target_path,
                    default_mime_type=None,
                )
                if detected_mime_type:
                    mime_type = detected_mime_type
                    detected_suffix = _extension_from_mime_type(detected_mime_type)
                    if (
                        detected_suffix
                        and target_path.suffix.lower() != detected_suffix
                    ):
                        detected_path = _temp_media_path("image", detected_suffix)
                        target_path.rename(detected_path)
                        cleanup_paths[-1] = detected_path
                        target_path = detected_path
        except (Exception, asyncio.CancelledError):
            _cleanup_paths(cleanup_paths)
            raise
        return _LocalMediaFile(
            path=target_path,
            mime_type=mime_type,
            cleanup_paths=cleanup_paths,
        )

    if is_file_uri(media_ref):
        path = Path(file_uri_to_path(media_ref))
        try:
            file_stat = path.stat()
        except (OSError, ValueError):
            # Mirror pathlib's exists(): Windows raises ValueError for over-long
            # paths and embedded NUL bytes instead of an OSError.
            file_stat = None
        if file_stat is not None and not stat.S_ISREG(file_stat.st_mode):
            raise ValueError(f"media reference is not a regular file: {media_ref}")
        if file_stat is None and media_type == "image":
            raise FileNotFoundError(
                errno.ENOENT,
                "image file URI does not point to an existing file",
                media_ref,
            )
        return _LocalMediaFile(path=path, mime_type=_guess_mime_type(path))

    if media_ref.startswith("data:"):
        mime_type, media_bytes = await asyncio.to_thread(
            _parse_base64_data_uri, media_ref
        )
        target_suffix = _extension_from_mime_type(mime_type) or suffix
        if media_type == "image" and target_suffix == suffix:
            detected_mime_type = await detect_image_mime_type_async(
                media_bytes,
                default_mime_type=None,
            )
            if detected_mime_type:
                mime_type = detected_mime_type
                target_suffix = _extension_from_mime_type(detected_mime_type) or suffix
        target_path = _temp_media_path(media_type, target_suffix)
        cleanup_paths.append(target_path)
        await _write_inline_media(target_path, media_bytes)
        return _LocalMediaFile(
            path=target_path,
            mime_type=mime_type,
            cleanup_paths=cleanup_paths,
        )

    if media_ref.startswith("base64://"):
        media_bytes = await asyncio.to_thread(
            _decode_base64_payload,
            media_ref,
            offset=len("base64://"),
            error_message="invalid base64 media payload",
        )
        mime_type = None
        target_suffix = suffix
        if media_type == "image":
            mime_type = await detect_image_mime_type_async(
                media_bytes,
                default_mime_type=None,
            )
            target_suffix = _extension_from_mime_type(mime_type) or suffix
        target_path = _temp_media_path(media_type, target_suffix)
        cleanup_paths.append(target_path)
        await _write_inline_media(target_path, media_bytes)
        return _LocalMediaFile(
            path=target_path,
            mime_type=mime_type,
            cleanup_paths=cleanup_paths,
        )

    path = Path(media_ref)
    try:
        local_stat = path.stat()
    except (OSError, ValueError):
        # Mirror pathlib's exists(): Windows raises ValueError for over-long
        # paths and embedded NUL bytes instead of an OSError.
        local_stat = None
    if local_stat is not None:
        if not stat.S_ISREG(local_stat.st_mode):
            raise ValueError(f"media reference is not a regular file: {media_ref}")
        return _LocalMediaFile(path=path, mime_type=_guess_mime_type(path))

    if media_ref and not media_ref.isspace():
        try:
            media_bytes = await asyncio.to_thread(
                _decode_base64_payload,
                media_ref,
                error_message="invalid bare base64 media payload",
                validate=True,
            )
        except ValueError:
            pass
        else:
            mime_type = None
            target_suffix = suffix
            if media_type == "image":
                mime_type = await detect_image_mime_type_async(
                    media_bytes,
                    default_mime_type=None,
                )
                target_suffix = _extension_from_mime_type(mime_type) or suffix
            target_path = _temp_media_path(media_type, target_suffix)
            cleanup_paths.append(target_path)
            await _write_inline_media(target_path, media_bytes)
            return _LocalMediaFile(
                path=target_path,
                mime_type=mime_type,
                cleanup_paths=cleanup_paths,
            )

    if media_type == "image":
        # Images are read right after resolution, so a missing source is a
        # failure instead of a file that may appear later.
        raise FileNotFoundError(
            errno.ENOENT,
            "image reference is not an existing local file or a valid payload",
            media_ref,
        )

    logger.debug(
        "Media reference does not exist locally yet; returning it for the caller: %s",
        describe_media_ref(media_ref),
    )
    return _LocalMediaFile(path=path, mime_type=_guess_mime_type(path))


@dataclass(frozen=True, slots=True)
class MediaReference:
    """Metadata fixed when an input is first exposed, before any later reads."""

    id: str
    filename: str | None
    media_type: str | None
    size: int | None


@dataclass(slots=True, eq=False)
class EventMedia:
    """Share a single input and its conversions for the lifetime of one event."""

    source: str = field(repr=False)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    path: Path | None = None
    mime_type: str | None = None
    audio_variants: dict[str, Path] = field(default_factory=dict)
    local_stat: os.stat_result | None = None
    reference: MediaReference | None = None
    published: bool = False
    preserve_on_handoff: bool = False


class EventMediaStore:
    """Index inbound media by source and resolved path within one event."""

    __slots__ = ("_sources", "references")

    def __init__(self) -> None:
        self._sources: dict[str, EventMedia] = {}
        # Keep caller-visible IDs separate from potentially untrusted source strings.
        self.references: dict[str, EventMedia] = {}

    def register(self, source: str, *, preserve_on_handoff: bool = False) -> EventMedia:
        """Register an input without accessing its contents.

        Args:
            source: File path, URL or inline media from a message component.
            preserve_on_handoff: Keep the caller's usual to_path() ownership
                for newly registered sources. Existing ownership takes precedence.

        Returns:
            The shared entry for this source.
        """
        source = file_uri_to_path(source)
        if (entry := self._sources.get(source)) is None:
            self._sources[source] = entry = EventMedia(
                source, preserve_on_handoff=preserve_on_handoff
            )
        return entry

    def get(self, source: str) -> EventMedia | None:
        """Look up an input without registering outgoing or standalone media.

        Args:
            source: Original source or a resolved local path.

        Returns:
            The matching entry, if registered.
        """
        return self._sources.get(file_uri_to_path(source))

    def bind(self, entry: EventMedia, path: Path, mime_type: str | None) -> None:
        """Keep a source reusable after a component switches to its local path.

        Args:
            entry: Original input and its converted variants.
            path: Resolved file, possibly borrowed from a platform.
            mime_type: Detected or declared content type.
        """
        entry.path = path
        entry.mime_type = mime_type
        entry.audio_variants.clear()
        self._sources[str(path)] = entry

    def expose(
        self,
        entry: EventMedia,
        *,
        filename: str | None = None,
        media_type: str | None = None,
    ) -> MediaReference:
        """Issue a stable reference or share it with a waiting event.

        Args:
            entry: Validated input, published result or matched follow-up.
            filename: Display name available before reading the file.
            media_type: Declared MIME type, if known.

        Returns:
            The original snapshot even if a later read revealed more metadata.
        """
        if entry.reference is None:
            entry.reference = MediaReference(
                id=f"evt_{uuid4().hex}",
                filename=filename,
                media_type=media_type,
                size=entry.local_stat.st_size if entry.local_stat else None,
            )
        self.references[entry.reference.id] = entry
        return entry.reference

    def clear(self) -> None:
        """Expire all entries, including aliases held by in-flight readers."""
        self._sources.clear()
        self.references.clear()


class MediaResolver:
    """Resolve, convert, and export media references.

    The resolver accepts local paths, file:// URIs, http(s) URLs, base64:// payloads,
    data:*;base64,... URIs, and legacy bare base64 payloads. Temporary paths are
    cleaned when using as_path(), while to_path() intentionally leaves returned
    paths alive for callers that need to hand them to platform SDKs.

    Args:
        media_ref: Source media reference. It may be a local path, ``file://`` URI,
            HTTP(S) URL, ``base64://`` payload, base64 data URI, or legacy bare
            base64 payload.
        media_type: Logical media family. ``audio`` enables format conversion and
            defaults to WAV output; ``image`` enables image MIME detection.
        default_suffix: Fallback suffix for temporary files when the source does
            not expose one.
    """

    def __init__(
        self,
        media_ref: MediaRefStr,
        *,
        media_type: str = "file",
        default_suffix: str | None = None,
    ) -> None:
        self.media_ref = media_ref
        self.media_type = media_type
        self.default_suffix = default_suffix

    async def _resolve_path(
        self,
        *,
        target_format: str | None = None,
        preserve_mp3: bool = False,
        keep_path: bool = False,
    ) -> ResolvedMediaFile:
        """Materialize the source and apply media-type-specific conversion.

        For audio, ``target_format`` controls the output format, including the
        QQ / Wechat / Wecom ``tencent_silk`` upload format. When it is not set,
        audio resolves to WAV unless ``preserve_mp3`` is true and the payload
        itself is MP3, which is detected from the magic bytes rather than from
        the file name (``base64://`` payloads and suffix-less CDN URLs carry no
        usable extension).
        """
        from astrbot.core.platform.astr_message_event import current_message_event

        event = current_message_event.get()
        source = self.media_ref
        if event is None or (entry := event._media.get(source)) is None:
            local_file = await _materialize_media_ref(
                self.media_ref,
                media_type=self.media_type,
                default_suffix=self.default_suffix,
            )
            return await self._convert_file(local_file, target_format, preserve_mp3)

        # Only inbound sources opt in. Standalone resolves and outgoing files
        # retain their caller-owned as_path()/to_path() lifetime.
        async with entry.lock:
            if event._media.get(source) is not entry:
                raise ValueError("Media event has expired")
            if entry.path is None or not entry.path.is_file():
                local_file = await _materialize_media_ref(
                    self.media_ref,
                    media_type=self.media_type,
                    default_suffix=self.default_suffix,
                )
                if event._media.get(source) is not entry:
                    _cleanup_paths(local_file.cleanup_paths)
                    raise ValueError("Media event has expired")
                for path in local_file.cleanup_paths:
                    event.track_temporary_local_file(str(path.resolve()))
                event._media.bind(
                    entry, local_file.path.resolve(), local_file.mime_type
                )

            # The converter may dispose of intermediate files. It borrows the
            # original so cancellation or a second format cannot delete it.
            assert entry.path is not None
            resolved = await self._convert_file(
                _LocalMediaFile(entry.path, entry.mime_type),
                target_format,
                preserve_mp3,
                entry,
            )
            if event._media.get(source) is not entry:
                resolved.cleanup()
                raise ValueError("Media event has expired")
            for path in resolved.cleanup_paths:
                event.track_temporary_local_file(str(path.resolve()))
            if resolved.cleanup_paths:
                resolved.path = resolved.path.resolve()
            resolved.detach()
            # Observing an input through the Bridge must not shorten the lifetime
            # of a path handed to Core. Borrowed reads stay event-scoped.
            if keep_path and entry.preserve_on_handoff and source == entry.source:
                event.untrack_temporary_local_file(str(resolved.path))
            # Adapters can announce a file before it exists. Allow later retries.
            if (
                self.media_type == "audio"
                and resolved.format
                and resolved.path.is_file()
            ):
                entry.audio_variants[resolved.format] = resolved.path
            return resolved

    async def _convert_file(
        self,
        local_file: _LocalMediaFile,
        target_format: str | None,
        preserve_mp3: bool,
        entry: EventMedia | None = None,
    ) -> ResolvedMediaFile:
        """Convert a resolved input while tracking only files owned by this call.

        Args:
            local_file: Source with its owned temporary paths.
            target_format: Optional explicit audio format.
            preserve_mp3: Keep MP3 input if no format was requested.
            entry: Optional event cache for previously converted audio.

        Returns:
            The converted media and any files requiring cleanup.
        """
        cleanup_paths = list(local_file.cleanup_paths)
        resolved_path = local_file.path
        mime_type = local_file.mime_type or _guess_mime_type(resolved_path)
        resolved_format = resolved_path.suffix.lower().lstrip(".") or None

        try:
            if self.media_type == "audio":
                audio_format = target_format
                detected_source_format = ""
                if not audio_format:
                    if preserve_mp3:
                        detected_source_format = await asyncio.to_thread(
                            _get_audio_magic_type, str(resolved_path)
                        )
                        audio_format = (
                            "mp3" if detected_source_format == "mp3" else "wav"
                        )
                    else:
                        audio_format = "wav"

                # Explicit WAV, default audio and non-MP3 Record exports all
                # need the same output. Cache by format after probing the input.
                cached = entry.audio_variants.get(audio_format) if entry else None
                if detected_source_format == "mp3":
                    resolved_path = local_file.path
                elif cached is not None and cached.is_file():
                    resolved_path = cached
                elif audio_format == "tencent_silk":
                    intermediate_cleanup_paths = list(cleanup_paths)
                    silk_path = _temp_media_path("audio", ".silk")
                    try:
                        wav_path = Path(await ensure_wav(str(resolved_path)))
                        if wav_path != resolved_path:
                            intermediate_cleanup_paths.append(wav_path)
                        duration = await wav_to_tencent_silk(
                            str(wav_path), str(silk_path)
                        )
                        if duration <= 0:
                            raise ValueError(
                                "Tencent Silk conversion returned empty duration"
                            )
                    except (Exception, asyncio.CancelledError):
                        _cleanup_paths([*intermediate_cleanup_paths, silk_path])
                        raise

                    _cleanup_paths(intermediate_cleanup_paths)
                    cleanup_paths = [silk_path]
                    resolved_path = silk_path
                else:
                    if audio_format == "wav":
                        converted_audio_path = Path(
                            await ensure_wav(str(resolved_path))
                        )
                    elif resolved_format == audio_format:
                        converted_audio_path = resolved_path
                    else:
                        converted_audio_path = Path(
                            await convert_audio_format(
                                str(resolved_path),
                                output_format=audio_format,
                            )
                        )

                    if converted_audio_path != resolved_path:
                        cleanup_paths.append(converted_audio_path)
                    resolved_path = converted_audio_path
                resolved_format = audio_format
                mime_type = AUDIO_FORMAT_MIME_TYPES.get(resolved_format, "audio/wav")
        except (Exception, asyncio.CancelledError):
            _cleanup_paths(cleanup_paths)
            raise

        return ResolvedMediaFile(
            source_ref=self.media_ref,
            media_type=self.media_type,
            path=resolved_path,
            mime_type=mime_type,
            format=resolved_format,
            cleanup_paths=cleanup_paths,
        )

    @asynccontextmanager
    async def as_path(
        self,
        *,
        target_format: str | None = None,
        preserve_mp3: bool = False,
    ) -> AsyncIterator[ResolvedMediaFile]:
        """Yield a resolved local file and clean resolver-owned temp files on exit.

        Use this when the consumer only needs the file during the context manager.
        For audio, pass ``target_format`` to force a format such as ``wav`` or
        ``tencent_silk``.
        """
        resolved = await self._resolve_path(
            target_format=target_format,
            preserve_mp3=preserve_mp3,
        )
        try:
            yield resolved
        finally:
            resolved.cleanup()

    async def to_path(
        self,
        *,
        target_format: str | None = None,
        preserve_mp3: bool = False,
    ) -> str:
        """Return a resolved local path and keep temporary files alive.

        This is for message components and platform SDK calls that need a path
        after the resolver method returns. Callers or event cleanup should remove
        the returned temp file later.
        """
        resolved = await self._resolve_path(
            target_format=target_format,
            preserve_mp3=preserve_mp3,
            keep_path=True,
        )
        resolved.detach()
        return str(resolved.path.resolve())

    async def to_bytes(
        self,
        *,
        target_format: str | None = None,
        preserve_mp3: bool = False,
    ) -> bytes:
        """Resolve media, read bytes, and clean resolver-owned temp files."""
        async with self.as_path(
            target_format=target_format,
            preserve_mp3=preserve_mp3,
        ) as resolved:
            return resolved.read_bytes()

    async def to_base64(
        self,
        *,
        target_format: str | None = None,
        preserve_mp3: bool = False,
    ) -> str:
        """Resolve media to raw base64 data without a data URI prefix."""
        return base64.b64encode(
            await self.to_bytes(
                target_format=target_format,
                preserve_mp3=preserve_mp3,
            )
        ).decode("utf-8")

    async def to_base64_data(
        self,
        *,
        strict: bool = False,
        target_format: str | None = None,
        preserve_mp3: bool = False,
        default_mime_type: str | None = "image/jpeg",
    ) -> ResolvedMediaData | None:
        """Resolve media to base64 data plus MIME metadata.

        Args:
            strict: Raise on invalid or unreadable media instead of returning
                ``None`` where the resolver can safely ignore the reference.
            target_format: Optional output format for audio conversion.
            preserve_mp3: Keep MP3 payloads in their original container when no
                target format is provided. The format is detected from the payload
                magic bytes, so ``base64://`` payloads and suffix-less URLs are
                handled correctly; other audio is converted to WAV.
            default_mime_type: Fallback MIME type for legacy image base64 payloads
                whose bytes cannot be identified.
        """
        if self.media_type == "image":
            if mime_type := _canonical_image_data_url_mime(self.media_ref):
                return ResolvedMediaData(
                    base64_data=self.media_ref, mime_type=mime_type
                )
            # Resolve outside as_path(): an image reference that cannot be
            # materialized must degrade to None in non-strict mode, which payload
            # assembly relies on to skip bad image refs.
            try:
                resolved = await self._resolve_path(target_format=target_format)
            except Exception as exc:  # noqa: BLE001
                # Declared-recoverable image errors are not limited to OSError
                # and ValueError: DownloadFileHTTPError and aiohttp ClientError
                # are RuntimeError subclasses, and image sniffing can raise
                # SyntaxError, EOFError or struct.error. Anything outside that
                # set still propagates, strict or not.
                if strict or not is_recoverable_image_error(exc):
                    raise
                return None
            try:
                try:
                    media_bytes = await asyncio.to_thread(resolved.read_bytes)
                except OSError as exc:
                    if strict or not is_recoverable_image_error(exc):
                        raise
                    return None

                mime_type = await detect_image_mime_type_async(
                    media_bytes,
                    default_mime_type=None,
                )
                if (
                    not mime_type
                    and resolved.mime_type
                    and resolved.mime_type.startswith("image/")
                ):
                    mime_type = resolved.mime_type
                is_legacy_base64_ref = self.media_ref.startswith("base64://")
                is_remote_or_data_ref = self.media_ref.startswith(
                    ("http://", "https://", "data:")
                ) or is_file_uri(self.media_ref)
                if (
                    not mime_type
                    and not is_legacy_base64_ref
                    and not is_remote_or_data_ref
                ):
                    try:
                        await asyncio.to_thread(
                            _decode_base64_payload,
                            self.media_ref,
                            error_message="invalid bare base64 media payload",
                            validate=True,
                        )
                    except ValueError:
                        is_legacy_base64_ref = False
                    else:
                        is_legacy_base64_ref = True
                if not mime_type and is_legacy_base64_ref:
                    mime_type = default_mime_type
                if not mime_type:
                    if strict:
                        raise ValueError(
                            f"Invalid image file: {describe_media_ref(self.media_ref)}"
                        )
                    return None

                return ResolvedMediaData(
                    base64_data=base64.b64encode(media_bytes).decode("utf-8"),
                    mime_type=mime_type,
                )
            finally:
                resolved.cleanup()

        async with self.as_path(
            target_format=target_format,
            preserve_mp3=preserve_mp3,
        ) as resolved:
            try:
                media_bytes = resolved.read_bytes()
            except OSError:
                if strict:
                    raise
                return None

            mime_type = resolved.mime_type or "application/octet-stream"
            return ResolvedMediaData(
                base64_data=base64.b64encode(media_bytes).decode("utf-8"),
                mime_type=mime_type,
                format=resolved.format,
            )

    async def to_data_url(
        self,
        *,
        strict: bool = False,
        target_format: str | None = None,
        preserve_mp3: bool = False,
        default_mime_type: str | None = "image/jpeg",
    ) -> str | None:
        """Resolve media directly to a provider-ready data URL."""
        resolved = await self.to_base64_data(
            strict=strict,
            target_format=target_format,
            preserve_mp3=preserve_mp3,
            default_mime_type=default_mime_type,
        )
        return resolved.to_data_url() if resolved else None

    @asynccontextmanager
    async def open(
        self,
        mode: str = "rb",
        *,
        target_format: str | None = None,
        preserve_mp3: bool = False,
    ):
        """Open resolved media as a file object inside a cleanup context."""
        async with self.as_path(
            target_format=target_format,
            preserve_mp3=preserve_mp3,
        ) as resolved:
            with resolved.open(mode) as file_obj:
                yield file_obj


async def resolve_image_ref_to_base64_data(
    image_ref: MediaRefStr,
    *,
    strict: bool = False,
    default_mime_type: str | None = "image/jpeg",
) -> ResolvedMediaData | None:
    """Resolve an image reference to losslessly encoded base64 data.

    Only materializes the source and detects its MIME type; no
    provider-specific format conversion, frame extraction, or montage is
    performed here. Platform senders and generic request assembly rely on
    this to encode image bytes without transforming their content.

    ``strict=False`` returns ``None`` for invalid images so payload
    assembly can skip bad image refs without failing the whole request.
    """
    return await MediaResolver(
        image_ref,
        media_type="image",
        default_suffix=".bin",
    ).to_base64_data(
        strict=strict,
        default_mime_type=default_mime_type,
    )


def is_recoverable_image_error(error: Exception) -> bool:
    """Identify ordinary input, decoder, network and cache failures.

    Args:
        error: Exception raised while processing an image.

    Returns:
        Whether the image may be skipped. Resource exhaustion, Pillow's image
        safety limit and programming errors must propagate to the caller.
    """
    if isinstance(error, OSError) and error.errno in {
        errno.ENOMEM,
        errno.EMFILE,
        errno.ENFILE,
    }:
        return False
    return isinstance(
        error,
        (
            OSError,
            ValueError,
            SyntaxError,
            EOFError,
            struct.error,
            ClientError,
            DownloadFileHTTPError,
        ),
    )


MODEL_IMAGE_MAX_BYTES = 512 * 1024
"""Model input image files must be strictly smaller than this limit."""


def model_image_max_size(provider_settings: dict) -> int:
    """Resolve the same size limit for input and tool images.

    Args:
        provider_settings: Effective provider settings for this request.

    Returns:
        The normalized longest edge in pixels.
    """
    options = provider_settings.get("image_compress_options")
    return normalize_model_image_max_size(
        options.get("max_size") if isinstance(options, dict) else None
    )


def normalize_model_image_max_size(value: object) -> int:
    """Normalize the model image longest-edge cap.

    Accepts ints, integer-like floats, and integer strings. Booleans,
    non-finite numbers, unparseable values, and values below the smallest
    usable montage edge (the grid size) fall back to the default with a
    warning, so every entry shares one effective-size semantic and a
    configured cap is actually honored by the produced montage.

    Args:
        value: Raw configured cap. ``None`` means unset and silently uses
            the default.

    Returns:
        The effective longest-edge cap in pixels.
    """
    normalized: int | None = None
    if isinstance(value, bool):
        normalized = None
    elif value is None:
        normalized = None
    elif isinstance(value, int):
        normalized = value
    elif isinstance(value, float):
        normalized = int(value) if math.isfinite(value) and value.is_integer() else None
    elif isinstance(value, str):
        try:
            normalized = int(value.strip())
        except ValueError:
            normalized = None
    if normalized is None or normalized < ANIMATED_MONTAGE_GRID:
        if value is not None:
            logger.warning(
                "Invalid model image max size %r; falling back to %d.",
                value,
                IMAGE_COMPRESS_DEFAULT_MAX_SIZE,
            )
        return IMAGE_COMPRESS_DEFAULT_MAX_SIZE
    return normalized


def _encode_image_frame_bytes(
    image: PILImage.Image,
    max_size: int | None = None,
) -> bytes:
    """Encode an owned frame below the byte limit while preserving transparency.

    Args:
        image: Decoded frame owned by the caller; its pixels and metadata may change.
        max_size: Optional longest-edge limit; smaller images are not enlarged.

    Returns:
        JPEG or transparent PNG bytes strictly below MODEL_IMAGE_MAX_BYTES.

    Raises:
        ValueError: The image cannot fit the byte limit even at one pixel.
    """
    ImageOps.exif_transpose(image, in_place=True)
    has_alpha = "A" in image.getbands() or "transparency" in image.info
    icc_profile = image.info.get("icc_profile")
    if image.mode not in {"RGB", "RGBA", "L", "LA", "P", "1", "I", "I;16"}:
        # A source profile is invalid after a color-space conversion such as CMYK.
        icc_profile = None
    prepared = image
    try:
        if has_alpha:
            if image.mode != "RGBA":
                prepared = image.convert("RGBA")
        elif image.mode not in {"RGB", "L", "I", "I;16"}:
            prepared = image.convert("L" if image.mode == "1" else "RGB")
        if max_size is not None:
            prepared.thumbnail(
                (max_size, max_size),
                PILImage.Resampling.LANCZOS,
                reducing_gap=None if prepared.mode == "I;16" else 2.0,
            )
        if prepared.mode in {"I", "I;16"}:
            # Normalize high-bit-depth pixels instead of clipping them to 255.
            low, high = prepared.getextrema()
            if high > low:
                with prepared.point(
                    lambda v: (v - low) * (255.0 / (high - low))
                ) as scaled:
                    prepared = scaled.convert("L")
            else:
                prepared = prepared.convert("L")
        # Do not carry EXIF, text chunks, or other unbounded metadata into previews.
        prepared.info.clear()
        save_kwargs = {"icc_profile": icc_profile} if icc_profile else {}
        while True:
            with io.BytesIO() as buffer:
                if has_alpha:
                    prepared.save(buffer, "PNG", **save_kwargs)
                else:
                    prepared.save(
                        buffer, "JPEG", quality=85, optimize=True, **save_kwargs
                    )
                data = buffer.getvalue()
            if len(data) < MODEL_IMAGE_MAX_BYTES:
                return data
            if save_kwargs:
                # Oversized profiles must not defeat the byte limit.
                save_kwargs.clear()
                continue
            if prepared.size == (1, 1):
                raise ValueError("Image cannot fit the model input byte limit")
            scale = min(0.85, math.sqrt((MODEL_IMAGE_MAX_BYTES - 1) / len(data)) * 0.95)
            prepared.thumbnail(
                (
                    max(1, int(prepared.width * scale)),
                    max(1, int(prepared.height * scale)),
                ),
                PILImage.Resampling.LANCZOS,
            )
    finally:
        if prepared is not image:
            prepared.close()


def _prepare_model_image_sync(source_bytes: bytes, max_size: int) -> tuple[bytes, bool]:
    """Prepare a preview using a single opened source image.

    Args:
        source_bytes: Original encoded image content.
        max_size: Longest-edge limit for still images and animation montages.

    Returns:
        Encoded image bytes and whether they represent an animation montage.
    """
    with PILImage.open(io.BytesIO(source_bytes)) as image:
        if getattr(image, "n_frames", 1) > 1:
            return _extract_animation_montage_sync(image, max_size), True
        if (
            image.format in {"PNG", "JPEG"}
            and len(source_bytes) < MODEL_IMAGE_MAX_BYTES
            and max(image.size) <= max_size
            and image.getexif().get(274, 1) == 1
        ):
            # Validate even byte-identical passthroughs without decoding twice.
            image.load()
            return source_bytes, False
        return _encode_image_frame_bytes(image, max_size), False


def _even_frame_indices(total_frames: int, max_frames: int) -> list[int]:
    """Pick evenly spaced animation frames, including both endpoints.

    Args:
        total_frames: Number of animation frames, excluding an independent cover.
        max_frames: Maximum number of frames to select.

    Returns:
        Ascending, unique frame indices.
    """
    count = min(max_frames, total_frames)
    if count <= 1:
        return [0]
    return sorted({round(i * (total_frames - 1) / (count - 1)) for i in range(count)})


def _extract_animation_montage_sync(image: PILImage.Image, max_size: int) -> bytes:
    """Tile evenly spaced animation frames into one white 3x3 preview.

    Args:
        image: Opened animation owned by the caller.
        max_size: Longest-edge limit of the montage, without upscaling.

    Returns:
        JPEG bytes below the byte limit, with unused cells left white.
    """
    total_frames = getattr(image, "n_frames", 1)
    # APNG's independent default image is a cover, not an animation frame.
    first_frame = 1 if image.info.get("default_image", False) else 0
    frame_indices = [
        first_frame + index
        for index in _even_frame_indices(
            total_frames - first_frame, ANIMATED_MONTAGE_FRAME_COUNT
        )
    ]
    image.seek(first_frame)
    with ImageOps.exif_transpose(image) as oriented:
        display_size = oriented.size
    # Floor the per-cell scale so the montage never exceeds max_size.
    longest_edge = max(display_size) * ANIMATED_MONTAGE_GRID
    scale = min(1.0, max(max_size, 1) / longest_edge)
    cell_size = (
        max(1, int(display_size[0] * scale)),
        max(1, int(display_size[1] * scale)),
    )
    canvas = PILImage.new(
        "RGB",
        (
            cell_size[0] * ANIMATED_MONTAGE_GRID,
            cell_size[1] * ANIMATED_MONTAGE_GRID,
        ),
        (255, 255, 255),
    )
    try:
        for out_index, frame_index in enumerate(frame_indices):
            image.seek(frame_index)
            with (
                ImageOps.exif_transpose(image) as oriented,
                oriented.convert("RGBA") as frame,
            ):
                resized = frame
                try:
                    if frame.size != cell_size:
                        resized = frame.resize(cell_size, PILImage.Resampling.LANCZOS)
                    # Alpha shows the white canvas through transparent pixels.
                    canvas.paste(
                        resized,
                        (
                            (out_index % ANIMATED_MONTAGE_GRID) * cell_size[0],
                            (out_index // ANIMATED_MONTAGE_GRID) * cell_size[1],
                        ),
                        resized,
                    )
                finally:
                    if resized is not frame:
                        resized.close()
        encoded = _encode_image_frame_bytes(canvas)
    finally:
        canvas.close()
    return encoded


class ImageInputTooLargeError(ValueError):
    """Raised with the retained source path when an image exceeds the input cap."""


async def prepare_model_image(
    image_ref: str,
    *,
    max_size: int,
    output_dir: Path,
) -> tuple[str, bool, bool, str] | None:
    """Prepare an image, reusing compliant local files without copying them.

    Args:
        image_ref: Source reference accepted by MediaResolver.
        max_size: Longest-edge limit for both still images and montages.
        output_dir: Directory for event-owned working files.

    Returns:
        The image path, whether it is an animation montage, whether the caller must
        delete the preview after use, and the retained original path. Compliant
        originals are reused directly. Returns None for a recoverable failure.

    Raises:
        ImageInputTooLargeError: The input exceeds the size cap. Its original path
            is retained for file-tool access and returned as the error message.
    """
    try:
        async with MediaResolver(image_ref, media_type="image").as_path() as source:
            input_size = source.path.stat().st_size
            if input_size > MODEL_IMAGE_MAX_INPUT_BYTES:
                logger.warning(
                    "Skipping oversized image input (%d bytes): %s",
                    input_size,
                    source.path,
                )
                source.detach()
                raise ImageInputTooLargeError(str(source.path))
            image_bytes = await asyncio.to_thread(source.read_bytes)
            converted_bytes, is_montage = await asyncio.to_thread(
                _prepare_model_image_sync, image_bytes, max_size
            )
            original_path = str(source.path)
            # Final image labels expose this original for later file-tool access.
            source.detach()
            if converted_bytes is image_bytes:
                return original_path, is_montage, False, original_path
        # Publish the working file synchronously after encoding, so cancellation
        # cannot leave an untracked background write alive after this call.
        output_dir.mkdir(parents=True, exist_ok=True)
        suffix = ".jpg" if converted_bytes.startswith(b"\xff\xd8") else ".png"
        fd, name = tempfile.mkstemp(
            prefix="model_image_", suffix=suffix, dir=output_dir
        )
        output_path = Path(name)
        try:
            with os.fdopen(fd, "wb") as output:
                output.write(converted_bytes)
        except BaseException:
            output_path.unlink(missing_ok=True)
            raise
        return str(output_path), is_montage, True, original_path
    except ImageInputTooLargeError:
        raise
    except Exception as exc:
        if not is_recoverable_image_error(exc):
            raise
        logger.warning(
            "Model image preparation failed; skipping image (%s).", type(exc).__name__
        )
        return None


async def resolve_audio_ref_to_base64_data(
    audio_ref: MediaRefStr,
    *,
    preserve_mp3: bool = False,
    target_format: str | None = None,
) -> ResolvedMediaData:
    """Resolve an audio reference to base64 data.

    Audio is converted to WAV by default. Pass ``preserve_mp3=True`` for payloads
    that intentionally keep MP3 input unchanged (detected from the magic bytes,
    so references without a usable file name work too); ``target_format``
    overrides both defaults when provided.
    """

    audio_data = await MediaResolver(
        audio_ref,
        media_type="audio",
        default_suffix=".wav",
    ).to_base64_data(
        target_format=target_format,
        preserve_mp3=preserve_mp3,
        strict=True,
    )
    if audio_data is None:
        raise ValueError(f"Invalid audio data: {describe_media_ref(audio_ref)}")
    return audio_data


async def resolve_media_ref_to_base64_data(
    media_ref: MediaRefStr,
    *,
    media_type: str,
    strict: bool = False,
) -> ResolvedMediaData | None:
    """Resolve a media reference to base64 data through one shared entrypoint.

    This helper keeps provider sources from knowing whether a reference is local,
    HTTP(S), ``base64://``, a data URI, or a legacy bare base64 payload.
    """

    if media_type == "image":
        return await resolve_image_ref_to_base64_data(media_ref, strict=strict)
    if media_type == "audio":
        return await resolve_audio_ref_to_base64_data(media_ref)

    return await MediaResolver(
        media_ref,
        media_type=media_type,
    ).to_base64_data(
        strict=strict,
    )


async def get_media_duration(file_path: str) -> int | None:
    """Probe media duration with ffprobe.

    Args:
        file_path: Local media file path.

    Returns:
        Duration in milliseconds, or ``None`` when probing fails.
    """
    try:
        # Probe duration with ffprobe.
        process = await asyncio.create_subprocess_exec(
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "default=noprint_wrappers=1:nokey=1",
            file_path,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )

        stdout, stderr = await process.communicate()

        if process.returncode == 0 and stdout:
            duration_seconds = float(stdout.decode().strip())
            duration_ms = int(duration_seconds * 1000)
            logger.debug("Media duration detected: %sms", duration_ms)
            return duration_ms
        else:
            logger.warning("Failed to get media duration: %s", file_path)
            return None

    except FileNotFoundError:
        logger.warning(
            "ffprobe is not installed or not in PATH. "
            "Install ffmpeg: https://ffmpeg.org/"
        )
        return None
    except Exception as e:
        logger.warning("Error while probing media duration: %s", e)
        return None


async def convert_audio_to_opus(audio_path: str, output_path: str | None = None) -> str:
    """Convert an audio file to Opus format.

    Args:
        audio_path: Source audio file path.
        output_path: Optional output file path. When omitted, a temporary path is
            created under AstrBot's temp directory.

    Returns:
        The converted Opus file path.
    """
    return await convert_audio_format(
        audio_path=audio_path,
        output_format="opus",
        output_path=output_path,
    )


async def convert_video_format(
    video_path: str, output_format: str = "mp4", output_path: str | None = None
) -> str:
    """Convert a video file with ffmpeg.

    Args:
        video_path: Source video file path.
        output_format: Target format, such as ``mp4``.
        output_path: Optional output file path. When omitted, a temporary path is
            created under AstrBot's temp directory.

    Returns:
        The converted video file path.

    Raises:
        Exception: Raised when ffmpeg is unavailable or conversion fails.
    """
    # Return early when the source already appears to be in the target format.
    if video_path.lower().endswith(f".{output_format}"):
        return video_path

    # Create an output path when the caller does not provide one.
    if output_path is None:
        temp_dir = get_astrbot_temp_path()
        os.makedirs(temp_dir, exist_ok=True)
        output_path = os.path.join(
            temp_dir,
            f"media_video_{generate_timestamp_id()}.{output_format}",
        )

    try:
        # Convert the video with ffmpeg.
        process = await asyncio.create_subprocess_exec(
            "ffmpeg",
            "-y",
            "-i",
            video_path,
            "-c:v",
            "libx264",
            "-c:a",
            "aac",
            output_path,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )

        stdout, stderr = await process.communicate()

        if process.returncode != 0:
            # Remove a partial output file created by a failed ffmpeg run.
            if output_path and os.path.exists(output_path):
                try:
                    os.remove(output_path)
                    logger.debug(
                        "Removed failed %s output file: %s",
                        output_format,
                        output_path,
                    )
                except OSError as e:
                    logger.warning(
                        "Failed to remove failed %s output file: %s",
                        output_format,
                        e,
                    )

            error_msg = stderr.decode() if stderr else "unknown error"
            logger.error("ffmpeg video conversion failed: %s", error_msg)
            raise Exception(f"ffmpeg conversion failed: {error_msg}")

        logger.debug(
            "Video converted successfully: %s -> %s",
            video_path,
            output_path,
        )
        return output_path

    except FileNotFoundError:
        logger.error(
            "ffmpeg is not installed or not in PATH. "
            "Install ffmpeg: https://ffmpeg.org/"
        )
        raise Exception("ffmpeg not found")
    except Exception as e:
        logger.error("Error while converting video format: %s", e)
        raise


async def convert_audio_format(
    audio_path: str,
    output_format: str = "amr",
    output_path: str | None = None,
    *,
    sample_rate: int | None = None,
    channels: int | None = None,
) -> str:
    """Convert an audio file to the requested format with ffmpeg.

    Args:
        audio_path: Source audio file path.
        output_format: Target format, such as ``amr``, ``ogg``, ``opus``, or
            ``wav``.
        output_path: Optional output file path. When omitted, a temporary path is
            created under AstrBot's temp directory.
        sample_rate: Optional output sample rate in Hz. WAV output with explicit
            conversion options is encoded as 16-bit PCM.
        channels: Optional output channel count. WAV output with explicit
            conversion options is encoded as 16-bit PCM.

    Returns:
        The converted audio file path.

    Raises:
        Exception: Raised when ffmpeg is unavailable or conversion fails.
    """
    source_path = Path(audio_path)
    if (
        source_path.suffix.lower() == f".{output_format}"
        and sample_rate is None
        and channels is None
    ):
        # The magic-byte probe performs synchronous file I/O. Keep it off the
        # event loop because this helper is called while processing messages.
        if not source_path.exists():
            return audio_path

        detected_format = await asyncio.to_thread(_get_audio_magic_type, audio_path)
        if detected_format == output_format or (
            output_format == "ogg" and detected_format == "opus"
        ):
            return audio_path

    if output_path is None:
        temp_dir = Path(get_astrbot_temp_path())
        temp_dir.mkdir(parents=True, exist_ok=True)
        output_path = str(
            temp_dir / f"media_audio_{generate_timestamp_id()}.{output_format}"
        )

    args = ["ffmpeg", "-y", "-i", audio_path]
    if output_format == "amr":
        args.extend(
            [
                "-ac",
                "1",
                "-ar",
                "8000",
                "-ab",
                "12.2k",
                "-af",
                (
                    "highpass=f=310:poles=2,"
                    "lowpass=f=3720:poles=2,"
                    "equalizer=f=3150:width_type=h:width=1000:g=7.5,"
                    "loudnorm=I=-18.5:TP=-1.5:LRA=6,"
                    "aresample=8000"
                ),
            ]
        )
    elif output_format == "ogg":
        args.extend(["-acodec", "libopus", "-ac", "1", "-ar", "16000"])
    elif output_format == "opus":
        args.extend(["-acodec", "libopus", "-ac", "1", "-ar", "16000"])
    if output_format == "wav" and (sample_rate is not None or channels is not None):
        args.extend(["-acodec", "pcm_s16le"])
    if sample_rate is not None:
        args.extend(["-ar", str(sample_rate)])
    if channels is not None:
        args.extend(["-ac", str(channels)])
    args.append(output_path)

    try:
        process = await asyncio.create_subprocess_exec(
            *args,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        try:
            _, stderr = await process.communicate()
        except asyncio.CancelledError:
            if process.returncode is None:
                try:
                    process.kill()
                except ProcessLookupError:
                    pass
            await process.communicate()
            if output_path and os.path.exists(output_path):
                try:
                    os.remove(output_path)
                except OSError as e:
                    logger.warning(
                        "Failed to remove cancelled audio output file: %s",
                        e,
                    )
            raise
        if process.returncode != 0:
            if output_path and os.path.exists(output_path):
                try:
                    os.remove(output_path)
                except OSError as e:
                    logger.warning(
                        "Failed to remove failed audio output file: %s",
                        e,
                    )
            error_msg = stderr.decode() if stderr else "unknown error"
            raise Exception(f"ffmpeg conversion failed: {error_msg}")
        logger.debug(
            "Audio converted successfully: %s -> %s",
            audio_path,
            output_path,
        )
        return output_path
    except FileNotFoundError:
        raise Exception("ffmpeg not found")


async def convert_audio_to_amr(audio_path: str, output_path: str | None = None) -> str:
    """Convert an audio file to AMR format.

    Args:
        audio_path: Source audio file path.
        output_path: Optional output file path. When omitted, a temporary path is
            created under AstrBot's temp directory.

    Returns:
        The converted AMR file path.
    """
    return await convert_audio_format(
        audio_path=audio_path,
        output_format="amr",
        output_path=output_path,
    )


async def convert_audio_to_wav(
    audio_path: str,
    output_path: str | None = None,
    *,
    sample_rate: int | None = None,
    channels: int | None = None,
) -> str:
    """Convert an audio file to WAV format.

    Args:
        audio_path: Source audio file path.
        output_path: Optional output file path. When omitted, a temporary path is
            created under AstrBot's temp directory.
        sample_rate: Optional output sample rate in Hz.
        channels: Optional output channel count.

    Returns:
        The converted WAV file path.
    """
    return await convert_audio_format(
        audio_path=audio_path,
        output_format="wav",
        output_path=output_path,
        sample_rate=sample_rate,
        channels=channels,
    )


async def ensure_wav(
    audio_path: str,
    output_path: str | None = None,
    *,
    sample_rate: int | None = None,
    channels: int | None = None,
) -> str:
    """Ensure audio is WAV, optionally normalizing its PCM encoding.

    If the file appears to already be WAV and no conversion options are set,
    return it directly to avoid extra conversion. If the file does not exist yet,
    return the original path so upstream retry logic can handle platform races.

    Args:
        audio_path: Local audio path to inspect and convert when needed.
        output_path: Optional destination path. When omitted, conversion helpers
            create a temporary file under AstrBot's temp directory.
        sample_rate: Optional output sample rate in Hz. Setting conversion options
            forces WAV input to be re-encoded as 16-bit PCM.
        channels: Optional output channel count. Setting conversion options forces
            WAV input to be re-encoded as 16-bit PCM.

    Returns:
        The original path when it is already WAV or unavailable; otherwise the
        converted WAV path.

    Raises:
        Exception: Raised by the underlying conversion helper when conversion
            fails.
    """

    if not audio_path:
        return audio_path

    if not os.path.exists(audio_path):
        # File not available yet (e.g. napcat race condition);
        # return the path as-is so upstream retry logic can handle it later.
        return audio_path

    audio_type = _get_audio_magic_type(audio_path)
    if audio_type == "wav" and sample_rate is None and channels is None:
        return audio_path

    if audio_type == "silk":
        if output_path is None:
            temp_dir = get_astrbot_temp_path()
            os.makedirs(temp_dir, exist_ok=True)
            output_path = os.path.join(
                temp_dir, f"media_audio_{generate_timestamp_id()}.wav"
            )
        if sample_rate is None and channels is None:
            return await tencent_silk_to_wav(audio_path, output_path)
        return await tencent_silk_to_wav(
            audio_path,
            output_path,
            sample_rate=sample_rate or 24000,
        )

    if sample_rate is None and channels is None:
        return await convert_audio_to_wav(audio_path, output_path)
    return await convert_audio_to_wav(
        audio_path,
        output_path,
        sample_rate=sample_rate,
        channels=channels,
    )


async def ensure_jpeg(image_path: str, output_path: str | None = None) -> str:
    """Ensure JPEG-compatible still images point to a JPEG file.

    Args:
        image_path: Local image path to inspect and convert when needed.
        output_path: Optional destination path. When omitted, a temporary file under
            AstrBot's temp directory is created for converted JPEG output.

    Returns:
        The original path when the source is already a JPEG file with a jpg/jpeg
        suffix, cannot be found, has alpha transparency, or is animated. JPEG
        files with another suffix are copied without re-encoding; other still
        images are converted to JPEG.

    Raises:
        Exception: Raised by Pillow when the source file cannot be opened or saved as
            an image.
    """

    if not image_path:
        return image_path

    source_path = Path(image_path)
    if not source_path.exists():
        return image_path

    with PILImage.open(source_path) as opened_img:
        image_format = str(opened_img.format or "").upper()
        image_has_alpha = opened_img.mode in {"RGBA", "LA"} or (
            opened_img.mode == "P" and "transparency" in opened_img.info
        )
        image_is_animated = (
            getattr(opened_img, "is_animated", False)
            or getattr(
                opened_img,
                "n_frames",
                1,
            )
            > 1
        )

    if image_format == "JPEG" and source_path.suffix.lower() in {".jpg", ".jpeg"}:
        return image_path

    if image_has_alpha or image_is_animated:
        return image_path

    if output_path is None:
        temp_dir = Path(get_astrbot_temp_path())
        temp_dir.mkdir(parents=True, exist_ok=True)
        output_path = str(temp_dir / f"media_image_{generate_timestamp_id()}.jpg")
    jpeg_output_path = output_path

    try:
        if image_format == "JPEG":
            await asyncio.to_thread(shutil.copyfile, source_path, jpeg_output_path)
            return jpeg_output_path
    except Exception:
        if output_path and os.path.exists(output_path):
            try:
                os.remove(output_path)
            except OSError as e:
                logger.warning(
                    "Failed to remove failed image output file: %s",
                    e,
                )
        raise

    def convert_image_to_jpeg() -> str:
        converted_img: PILImage.Image | None = None

        with PILImage.open(image_path) as opened_img:
            try:
                working_img: PILImage.Image = opened_img
                if opened_img.mode != "RGB":
                    converted_img = opened_img.convert("RGB")
                    working_img = converted_img

                working_img.save(
                    jpeg_output_path,
                    "JPEG",
                    quality=IMAGE_COMPRESS_DEFAULT_QUALITY,
                    subsampling=0,
                )
                return jpeg_output_path
            finally:
                if converted_img is not None:
                    converted_img.close()

    try:
        return await asyncio.to_thread(convert_image_to_jpeg)
    except Exception:
        if output_path and os.path.exists(output_path):
            try:
                os.remove(output_path)
            except OSError as e:
                logger.warning(
                    "Failed to remove failed image output file: %s",
                    e,
                )
        raise


def _detect_audio_format_from_header(header: bytes) -> str:
    """Detect common audio formats from magic bytes.

    Args:
        header: Leading bytes of an audio payload (64 bytes is enough).

    Returns:
        A normalized format name such as ``wav``, ``mp3``, ``opus``, ``silk``, or
        an empty string when the type cannot be detected.
    """

    if len(header) < 12:
        return ""

    if header[:4] == b"RIFF" and header[8:12] == b"WAVE":
        return "wav"

    if header[:4] == b"#!AM":
        return "amr"

    if header[:4] == b"OggS":
        if b"OpusHead" in header:
            return "opus"
        return "ogg"

    if header[:3] == b"fLa":
        return "flac"

    if header[:3] == b"ID3":
        return "mp3"

    # MP4 family: the ``ftyp`` box starts at offset 4, and audio-only files use
    # brands such as ``M4A ``.
    if header[4:8] == b"ftyp":
        return "mp4"

    if header.startswith(b"#!SILK_V3"):
        return "silk"

    # Tencent SILK may have a leading 0x02 or 0x03 marker before the header.
    if header.startswith((b"\x02#!SILK_V3", b"\x03#!SILK_V3")):
        return "silk"

    if header[0] == 0xFF:
        # ADTS AAC and MPEG audio share the 0xFFF sync word; the layer bits in
        # the second byte tell them apart.
        if header[1] & 0xF6 == 0xF0:
            return "aac"
        if header[1] & 0xE0 == 0xE0:
            return "mp3"

    return ""


def _get_audio_magic_type(audio_path: str) -> str:
    """Detect common audio formats from a local file's magic bytes.

    Args:
        audio_path: Local audio path to inspect.

    Returns:
        A normalized format name such as ``wav``, ``mp3``, ``opus``, ``silk``, or
        an empty string when the type cannot be detected.
    """
    try:
        with open(audio_path, "rb") as f:
            header = f.read(64)
    except FileNotFoundError:
        logger.warning("WAV probe file not found: %s", audio_path)
        return ""
    except Exception as e:
        logger.warning(
            "WAV probe failed: %s, error: %s",
            audio_path,
            e,
        )
        return ""

    return _detect_audio_format_from_header(header)


async def extract_video_cover(
    video_path: str,
    output_path: str | None = None,
) -> str:
    """Extract a JPEG cover frame from a video.

    Args:
        video_path: Source video file path.
        output_path: Optional output image path. When omitted, a temporary JPEG
            path is created under AstrBot's temp directory.

    Returns:
        The extracted JPEG cover path.

    Raises:
        Exception: Raised when ffmpeg is unavailable or cover extraction fails.
    """
    if output_path is None:
        temp_dir = Path(get_astrbot_temp_path())
        temp_dir.mkdir(parents=True, exist_ok=True)
        output_path = str(temp_dir / f"media_cover_{generate_timestamp_id()}.jpg")

    try:
        process = await asyncio.create_subprocess_exec(
            "ffmpeg",
            "-y",
            "-i",
            video_path,
            "-ss",
            "00:00:00",
            "-frames:v",
            "1",
            output_path,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        _, stderr = await process.communicate()
        if process.returncode != 0:
            if output_path and os.path.exists(output_path):
                try:
                    os.remove(output_path)
                except OSError as e:
                    logger.warning(
                        "Failed to remove failed video cover file: %s",
                        e,
                    )
            error_msg = stderr.decode() if stderr else "unknown error"
            raise Exception(f"ffmpeg extract cover failed: {error_msg}")
        return output_path
    except FileNotFoundError:
        raise Exception("ffmpeg not found")


def _compress_image_sync(
    source: bytes | Path,
    temp_dir: Path,
    max_size: int,
    quality: int,
    optimize: bool,
) -> str | None:
    """Run image compression synchronously via ``asyncio.to_thread``.

    Args:
        source: Encoded image bytes or a local path to open inside the worker.
        temp_dir: Directory where the compressed image should be written.
        max_size: Longest edge of the compressed image in pixels.
        quality: JPEG output quality in the range 1-100.
        optimize: Whether Pillow should optimize the saved image.

    Returns:
        The compressed image path, or ``None`` when the image should be kept as-is.
    """
    fp = io.BytesIO(source) if isinstance(source, bytes) else source
    with PILImage.open(fp) as opened_img:
        converted_img: PILImage.Image | None = None

        try:
            if (
                getattr(opened_img, "is_animated", False)
                or getattr(opened_img, "n_frames", 1) > 1
            ):
                return None

            working_img = opened_img
            image_has_alpha = opened_img.mode in {"RGBA", "LA"} or (
                opened_img.mode == "P" and "transparency" in opened_img.info
            )
            output_format = "PNG" if image_has_alpha else "JPEG"
            output_suffix = ".png" if image_has_alpha else ".jpg"

            if image_has_alpha and opened_img.mode != "RGBA":
                converted_img = opened_img.convert("RGBA")
                working_img = converted_img
            elif not image_has_alpha and opened_img.mode != "RGB":
                converted_img = opened_img.convert("RGB")
                working_img = converted_img
            assert working_img is not None

            if max(working_img.size) > max_size:
                working_img.thumbnail((max_size, max_size), PILImage.Resampling.LANCZOS)

            save_path = (
                temp_dir / f"compressed_{generate_timestamp_id()}{output_suffix}"
            )
            save_kwargs: dict[str, int | bool] = {"optimize": optimize}
            if output_format == "JPEG":
                save_kwargs["quality"] = quality
            working_img.save(save_path, output_format, **save_kwargs)
            logger.debug(f"Image compressed successfully: {save_path}")
            return str(save_path)
        finally:
            if converted_img is not None:
                converted_img.close()


async def compress_image(
    url_or_path: str,
    max_size: int = IMAGE_COMPRESS_DEFAULT_MAX_SIZE,
    quality: int = IMAGE_COMPRESS_DEFAULT_QUALITY,
) -> str:
    """Compress large user-uploaded images.

    Args:
        url_or_path: Image path or URL.
        max_size: Longest edge of the compressed image in pixels.
        quality: JPEG output quality in the range 1-100.

    Returns:
        The compressed image path. Returns the original path if compression
        fails or the source does not need compression.
    """
    max_size = max(int(max_size), 1)
    quality = min(max(int(quality), 1), 100)
    optimize = IMAGE_COMPRESS_DEFAULT_OPTIMIZE
    min_file_size_bytes = int(IMAGE_COMPRESS_DEFAULT_MIN_FILE_SIZE_MB * 1024 * 1024)
    image_source: bytes | Path | None = None

    def _exceeds_max_size(source: bytes | Path) -> bool:
        try:
            fp = io.BytesIO(source) if isinstance(source, bytes) else source
            with PILImage.open(fp) as opened_img:
                return max(opened_img.size) > max_size
        except Exception:  # noqa: BLE001
            return False

    # Skip compression for remote images and return the original value.
    if url_or_path.startswith("http"):
        return url_or_path
    elif url_or_path.startswith("data:image"):
        _header, encoded = url_or_path.split(",", 1)
        image_source = _decode_base64_payload(
            encoded,
            error_message="invalid image data URI payload",
        )
        if len(image_source) < min_file_size_bytes and not _exceeds_max_size(
            image_source
        ):
            return url_or_path
    else:
        local_path = Path(url_or_path)
        if not local_path.exists():
            return url_or_path
        if local_path.stat().st_size < min_file_size_bytes and not _exceeds_max_size(
            local_path
        ):
            return url_or_path
        image_source = local_path

    if image_source is None:
        return url_or_path

    temp_dir = Path(get_astrbot_temp_path())
    temp_dir.mkdir(parents=True, exist_ok=True)

    # Offload the blocking image processing task to a thread.
    compressed_path = await asyncio.to_thread(
        _compress_image_sync,
        image_source,
        temp_dir,
        max_size,
        quality,
        optimize,
    )
    return compressed_path or url_or_path
