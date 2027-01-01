from __future__ import annotations

import os
from collections.abc import Sequence
from pathlib import Path
from urllib.parse import urlsplit

from astrbot.core.utils.media_utils import file_uri_to_path, is_file_uri

ALLOWED_IMAGE_EXTENSIONS = {
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".webp",
    ".bmp",
    ".tif",
    ".tiff",
    ".svg",
    ".heic",
}


def resolve_file_url_path(image_ref: str) -> str:
    if not is_file_uri(image_ref):
        return image_ref
    return file_uri_to_path(image_ref)


def _is_path_within_roots(path: str, roots: Sequence[str]) -> bool:
    try:
        candidate = Path(path).resolve(strict=False)
    except Exception:
        return False

    for root in roots:
        try:
            root_path = Path(root).resolve(strict=False)
            candidate.relative_to(root_path)
            return True
        except Exception:
            continue
    return False


def normalize_external_image_url(value: str, *, allow_data: bool = True) -> str | None:
    """Validate and normalize an explicit remote or inline image URL.

    Accepts ``http://``, ``https://`` (with a valid hostname and no whitespace
    or control characters), ``base64://``, and optionally ``data:`` references,
    normalizing the scheme prefix to lowercase so downstream resolvers never
    fall through to local filesystem lookup.

    Args:
        value: Candidate image URL string.
        allow_data: Whether ``data:`` URIs are accepted.

    Returns:
        Normalized URL string if valid, otherwise ``None``.
    """
    normalized = value.strip()
    if not normalized:
        return None
    prefix = normalized[:9].lower()
    if prefix.startswith(("http://", "https://")):
        if any(c.isspace() or ord(c) < 0x20 or ord(c) == 0x7F for c in normalized):
            return None
        try:
            parsed = urlsplit(normalized)
            _ = parsed.port
        except ValueError:
            return None
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            return None
        if normalized.startswith(f"{parsed.scheme}://"):
            return normalized
        return f"{parsed.scheme}:{normalized.partition(':')[2]}"
    if allow_data and prefix.startswith("data:"):
        return (
            normalized if normalized.startswith("data:") else f"data:{normalized[5:]}"
        )
    if prefix.startswith("base64://"):
        return (
            normalized
            if normalized.startswith("base64://")
            else f"base64://{normalized[9:]}"
        )
    return None


def is_supported_image_ref(
    image_ref: str,
    *,
    allow_extensionless_existing_local_file: bool = False,
    extensionless_local_roots: Sequence[str] | None = None,
) -> bool:
    if not image_ref:
        return False

    # Scheme prefixes are ASCII and at most 9 characters; avoid copying and
    # lowercasing large payloads.
    if image_ref[:9].lower().startswith(("http://", "https://", "base64://")):
        return True

    file_path = (
        resolve_file_url_path(image_ref) if is_file_uri(image_ref) else image_ref
    )
    ext = os.path.splitext(file_path)[1].lower()
    if ext in ALLOWED_IMAGE_EXTENSIONS:
        return True
    if not allow_extensionless_existing_local_file:
        return False
    if not extensionless_local_roots:
        return False
    # Keep support for extension-less temp files returned by image converters.
    return (
        ext == ""
        and os.path.exists(file_path)
        and _is_path_within_roots(file_path, extensionless_local_roots)
    )
