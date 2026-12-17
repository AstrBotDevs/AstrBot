from __future__ import annotations

import os
from urllib.parse import urlsplit

from astrbot.core.utils.image_ref_utils import (
    ALLOWED_IMAGE_EXTENSIONS,
    resolve_file_url_path,
)
from astrbot.core.utils.media_utils import detect_image_mime_type, is_file_uri

IMAGE_EXTENSIONS = ALLOWED_IMAGE_EXTENSIONS


def normalize_file_like_url(path: str | None) -> str | None:
    if path is None:
        return None
    if not isinstance(path, str):
        return None
    if "?" not in path and "#" not in path:
        return path
    try:
        split = urlsplit(path)
    except Exception:
        return path
    return split.path or path


def looks_like_image_file_name(name: str) -> bool:
    normalized_name = normalize_file_like_url(name)
    if not isinstance(normalized_name, str) or not normalized_name.strip():
        return False
    _, ext = os.path.splitext(normalized_name.strip().lower())
    return ext in IMAGE_EXTENSIONS


def convert_data_image_to_base64_ref(image_ref: str) -> str | None:
    if not isinstance(image_ref, str):
        return None
    value = image_ref.strip()
    if not value:
        return None
    if value[: len("data:image/")].lower() != "data:image/":
        return None

    comma_index = value.find(",")
    if comma_index <= 0:
        return None
    header = value[:comma_index].lower()
    payload = value[comma_index + 1 :].strip()
    if ";base64" not in header or not payload:
        return None
    return f"base64://{payload}"


def get_existing_local_path(value: str) -> str | None:
    if is_file_uri(value):
        file_path = resolve_file_url_path(value)
        if file_path and os.path.exists(file_path):
            return os.path.abspath(file_path)
        return None
    if os.path.exists(value):
        return os.path.abspath(value)
    return None


def normalize_image_ref(image_ref: str) -> str | None:
    if not isinstance(image_ref, str):
        return None
    value = image_ref.strip()
    if not value:
        return None
    prefix = value[: len("base64://")].lower()
    if prefix.startswith(("http://", "https://", "base64://")):
        return value

    data_image_ref = convert_data_image_to_base64_ref(value)
    if data_image_ref:
        return data_image_ref

    local_path = get_existing_local_path(value)
    if local_path and (
        looks_like_image_file_name(local_path)
        or (
            os.path.isfile(local_path)
            and detect_image_mime_type(local_path, default_mime_type=None) is not None
        )
    ):
        return local_path
    return None
