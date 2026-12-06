"""Tool image cache module for storing and retrieving images returned by tools.

This module allows LLM to review images before deciding whether to send them to users.
"""

import base64
import os
import time
from dataclasses import dataclass, field
from io import BytesIO
from pathlib import Path
from typing import ClassVar

from PIL import Image, ImageOps

from astrbot import logger
from astrbot.core.utils.astrbot_path import get_astrbot_temp_path

# A tool result may contain several screenshots. Keep each context copy well
# under the old multi-MB size, and cap the whole batch too.
MAX_CONTEXT_IMAGE_BYTES = 512 * 1024
MAX_CONTEXT_IMAGES_BYTES = 2 * 1024 * 1024
# 40 MP is above a full-page 4K screenshot but far below Pillow's default
# decompression-bomb threshold; the check runs before the pixels are decoded.
MAX_CONTEXT_IMAGE_PIXELS = 40_000_000

_HIGH_BIT_DEPTH_MODES = frozenset({"I", "I;16", "I;16B", "I;16L", "F"})


def _animation_montage(image: Image.Image, size: int) -> Image.Image:
    """Put up to four animation frames on one canvas for the model.

    Image inputs are still images; a single frame would silently drop the
    rest, while a grid keeps the visible states and still fits one JPEG budget.
    """
    count = min(getattr(image, "n_frames", 1), 4)
    cell = max(1, size // 2)
    canvas = Image.new("RGB", (size, size), "white")
    for index in range(count):
        image.seek(index)
        frame = _to_context_rgb(image.copy())
        frame.thumbnail((cell, cell), Image.Resampling.LANCZOS)
        column = index % 2
        row = index // 2
        x = column * cell + (cell - frame.width) // 2
        y = row * cell + (cell - frame.height) // 2
        canvas.paste(frame, (x, y))
    return canvas


def _to_context_rgb(image: Image.Image) -> Image.Image:
    """Flatten an image to 8-bit RGB without clipping high-bit-depth values.

    Pillow's plain ``convert("RGB")`` truncates 16-bit data, so normalize the
    observed range before dropping to 8 bits. Transparent images are composited
    on white, matching the JPEG context copy.
    """
    if image.mode in _HIGH_BIT_DEPTH_MODES:
        low, high = image.getextrema()
        if high > low:
            image = image.point(
                lambda value: (value - low) * 255.0 / (high - low)
            ).convert("L")
        else:
            image = image.convert("L")

    # A palette image keeps transparency only through its `transparency`
    # entry; converting P -> RGB directly drops it and the model sees opaque
    # colors where the image was transparent.
    if image.mode == "P" and "transparency" in image.info:
        image = image.convert("RGBA")

    if image.mode in ("RGBA", "LA"):
        alpha = image.getchannel("A")
        background = Image.new("RGB", image.size, "white")
        background.paste(image.convert("RGB"), mask=alpha)
        return background
    if image.mode != "RGB":
        return image.convert("RGB")
    return image


@dataclass
class CachedImage:
    """Represents a cached image from a tool call."""

    tool_call_id: str
    """The tool call ID that produced this image."""
    tool_name: str
    """The name of the tool that produced this image."""
    file_path: str
    """The file path where the image is stored."""
    mime_type: str
    """The MIME type of the image."""
    created_at: float = field(default_factory=time.time)
    """Timestamp when the image was cached."""


class ToolImageCache:
    """Manages cached images from tool calls.

    Images are stored in data/temp/tool_images/ and can be retrieved by file path.
    """

    _instance: ClassVar["ToolImageCache | None"] = None
    CACHE_DIR_NAME: ClassVar[str] = "tool_images"

    def __new__(cls) -> "ToolImageCache":
        if cls._instance is None:
            cls._instance = super().__new__(cls)
            cls._instance._initialized = False
        return cls._instance

    def __init__(self) -> None:
        if self._initialized:
            return
        self._initialized = True
        self._cache_dir = os.path.join(get_astrbot_temp_path(), self.CACHE_DIR_NAME)
        os.makedirs(self._cache_dir, exist_ok=True)

    def _get_file_extension(self, mime_type: str) -> str:
        """Get file extension from MIME type."""
        mime_to_ext = {
            "image/png": ".png",
            "image/jpeg": ".jpg",
            "image/jpg": ".jpg",
            "image/gif": ".gif",
            "image/webp": ".webp",
            "image/bmp": ".bmp",
            "image/svg+xml": ".svg",
        }
        return mime_to_ext.get(mime_type.lower(), ".png")

    def save_image(
        self,
        base64_data: str,
        tool_call_id: str,
        tool_name: str,
        index: int = 0,
        mime_type: str = "image/png",
    ) -> CachedImage:
        """Save an image to cache and return the cached image info.

        Args:
            base64_data: Base64 encoded image data.
            tool_call_id: The tool call ID that produced this image.
            tool_name: The name of the tool that produced this image.
            index: The index of the image (for multiple images from same tool call).
            mime_type: The MIME type of the image.

        Returns:
            CachedImage object with file path.
        """
        ext = self._get_file_extension(mime_type)
        file_name = f"{tool_call_id}_{index}{ext}"
        file_path = os.path.join(self._cache_dir, file_name)

        try:
            # Runtime cache cleanup may remove empty subdirectories.
            os.makedirs(self._cache_dir, exist_ok=True)
            image_bytes = base64.b64decode(base64_data)
            with open(file_path, "wb") as f:
                f.write(image_bytes)
            logger.debug(f"Saved tool image to: {file_path}")
        except Exception as e:
            logger.error(f"Failed to save tool image: {e}")
            raise

        return CachedImage(
            tool_call_id=tool_call_id,
            tool_name=tool_name,
            file_path=file_path,
            mime_type=mime_type,
        )

    def get_image_base64_for_context(
        self,
        file_path: str,
        mime_type: str = "image/png",
        max_size: int = 1280,
    ) -> tuple[str, str] | None:
        """Return base64 for the model context, bounded by longest edge.

        The cached file stays untouched so the user can still receive the
        original. Tool results such as full-page screenshots must not be
        persisted into the conversation at their original multi-megabyte size:
        every later turn would resend them.

        Args:
            file_path: Cached tool image path.
            mime_type: MIME type of the cached image.
            max_size: Longest edge allowed in the context copy.

        Returns:
            Base64 data and MIME type for the context image, or None when the
            image cannot be resized and is too large to embed safely.
        """
        try:
            with Image.open(file_path) as source:
                width, height = source.size
                if width * height > MAX_CONTEXT_IMAGE_PIXELS:
                    logger.warning(
                        "Skipping tool image %s: %dx%d exceeds the context pixel budget",
                        file_path,
                        width,
                        height,
                    )
                    return None
                if getattr(source, "n_frames", 1) > 1:
                    image = _animation_montage(source, max_size)
                else:
                    image = ImageOps.exif_transpose(source)
                width, height = image.size
                if (
                    max(width, height) <= max_size
                    and Path(file_path).stat().st_size <= MAX_CONTEXT_IMAGE_BYTES
                ):
                    return self.get_image_base64_by_path(file_path, mime_type)

                # Flatten alpha onto white and use JPEG: a 1280px page
                # screenshot lands far below the per-image budget, while a
                # PNG of a noisy page can exceed it even after resizing.
                image = _to_context_rgb(image)

                for edge, quality in ((max_size, 82), (max_size, 65), (1024, 65)):
                    candidate = image.copy()
                    candidate.thumbnail((edge, edge), Image.Resampling.LANCZOS)
                    output = BytesIO()
                    candidate.save(
                        output, format="JPEG", quality=quality, optimize=True
                    )
                    data = output.getvalue()
                    if len(data) <= MAX_CONTEXT_IMAGE_BYTES:
                        return base64.b64encode(data).decode("ascii"), "image/jpeg"
                logger.warning(
                    f"Skipping tool image {file_path}: cannot fit the context budget"
                )
                return None
        except Exception as e:
            logger.warning(f"Failed to resize tool image {file_path}: {e}")
            # A small image is still safe to embed; an image the resizer could
            # not handle must not fall back to its original multi-MB bytes, or
            # one bad format re-creates the context blow-up this method exists
            # to prevent.
            try:
                if Path(file_path).stat().st_size <= MAX_CONTEXT_IMAGE_BYTES:
                    with Image.open(file_path) as probe:
                        width, height = probe.size
                    if max(width, height) <= max_size:
                        return self.get_image_base64_by_path(file_path, mime_type)
            except (OSError, ValueError):
                pass
            logger.warning(
                f"Skipping tool image {file_path}: too large to embed unprocessed"
            )
            return None

    def get_image_base64_by_path(
        self, file_path: str, mime_type: str = "image/png"
    ) -> tuple[str, str] | None:
        """Read an image file and return its base64 encoded data.

        Args:
            file_path: The file path of the cached image.
            mime_type: The MIME type of the image.

        Returns:
            Tuple of (base64_data, mime_type) if found, None otherwise.
        """
        if not os.path.exists(file_path):
            return None

        try:
            with open(file_path, "rb") as f:
                image_bytes = f.read()
            base64_data = base64.b64encode(image_bytes).decode("utf-8")
            return base64_data, mime_type
        except Exception as e:
            logger.error(f"Failed to read cached image {file_path}: {e}")
            return None


# Global singleton instance
tool_image_cache = ToolImageCache()
