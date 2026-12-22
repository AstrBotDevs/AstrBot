import asyncio
import base64
import math
import os
import struct
import sys
import threading
import wave
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from urllib.parse import quote

import pytest

import astrbot.core.utils.media_utils as media_utils
from astrbot.core.file_token_service import FileTokenService
from astrbot.core.message.components import File, Image, Record, Video
from astrbot.core.platform.astr_message_event import AstrMessageEvent, event_context
from astrbot.core.platform.astrbot_message import AstrBotMessage
from astrbot.core.platform.message_type import MessageType
from astrbot.core.platform.platform_metadata import PlatformMetadata
from astrbot.core.provider.entities import ProviderRequest
from astrbot.core.utils.path_util import path_Mapping
from astrbot.core.utils.tencent_record_helper import wav_to_tencent_silk


@pytest.mark.asyncio
async def test_resolve_audio_ref_to_base64_data_decodes_data_uri(tmp_path, monkeypatch):
    monkeypatch.setattr(media_utils, "get_astrbot_temp_path", lambda: str(tmp_path))
    audio_bytes = b"RIFF\x24\x00\x00\x00WAVEfmt " + b"\x00" * 16
    audio_ref = f"data:audio/wav;base64,{base64.b64encode(audio_bytes).decode()}"

    resolved = await media_utils.resolve_media_ref_to_base64_data(
        audio_ref,
        media_type="audio",
    )

    assert resolved is not None
    assert resolved.base64_data == base64.b64encode(audio_bytes).decode()
    assert resolved.mime_type == "audio/wav"
    assert resolved.format == "wav"
    assert not list(tmp_path.iterdir())


@pytest.mark.asyncio
async def test_media_resolver_context_cleans_materialized_audio(tmp_path, monkeypatch):
    monkeypatch.setattr(media_utils, "get_astrbot_temp_path", lambda: str(tmp_path))
    audio_bytes = b"RIFF\x24\x00\x00\x00WAVEfmt " + b"\x00" * 16
    audio_ref = f"data:audio/wav;base64,{base64.b64encode(audio_bytes).decode()}"

    async with media_utils.MediaResolver(
        audio_ref,
        media_type="audio",
    ).as_path(target_format="wav") as resolved:
        resolved_path = resolved.path
        assert resolved_path.exists()
        assert resolved.format == "wav"
        assert resolved.read_bytes() == audio_bytes

    assert not resolved_path.exists()
    assert not list(tmp_path.iterdir())


@pytest.mark.asyncio
@pytest.mark.parametrize("header", [b"OggS", b"ID3"])
async def test_event_reuses_wav_without_replacing_original_mp3(
    tmp_path, monkeypatch, header
):
    source = tmp_path / "voice.bin"
    source.write_bytes(header + bytes(32))
    record = Record.fromFileSystem(source)
    message = AstrBotMessage()
    message.type = MessageType.FRIEND_MESSAGE
    message.message = [record]
    event = AstrMessageEvent("", message, PlatformMetadata("test", "", "test"), "audio")
    wav = tmp_path / "converted.wav"
    wav.write_bytes(b"RIFF" + bytes(4) + b"WAVE")
    convert = AsyncMock(return_value=str(wav))
    monkeypatch.setattr(media_utils, "ensure_wav", convert)

    with event_context(event):
        event._media.register(record.file)
        assert await record.convert_to_file_path() == str(wav.resolve())
        resolver = media_utils.MediaResolver(str(source.resolve()), media_type="audio")
        assert await resolver.to_path() == str(wav.resolve())
        expected = source if header == b"ID3" else wav
        assert base64.b64decode(await record.convert_to_base64()) == expected.read_bytes()
        convert.assert_awaited_once()

    assert source.is_file() and not wav.exists()


@pytest.mark.asyncio
async def test_media_resolver_to_path_detaches_for_component_lifetimes(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(media_utils, "get_astrbot_temp_path", lambda: str(tmp_path))
    image_ref = "base64://abcd"

    image_path = await media_utils.MediaResolver(
        image_ref,
        media_type="image",
    ).to_path()

    try:
        assert (tmp_path / Path(image_path).name).exists()
        assert Path(image_path).read_bytes() == base64.b64decode("abcd")
    finally:
        Path(image_path).unlink(missing_ok=True)


@pytest.mark.asyncio
async def test_image_from_base64_uses_detected_image_suffix(tmp_path, monkeypatch):
    from PIL import Image as PILImage

    monkeypatch.setattr(media_utils, "get_astrbot_temp_path", lambda: str(tmp_path))
    image_buffer = BytesIO()
    PILImage.new("RGBA", (1, 1), (255, 0, 0, 128)).save(image_buffer, format="PNG")
    image_base64 = base64.b64encode(image_buffer.getvalue()).decode()

    image_path = await Image.fromBase64(image_base64).convert_to_file_path()

    try:
        assert Path(image_path).suffix == ".png"
        with PILImage.open(image_path) as resolved_img:
            assert resolved_img.format == "PNG"
    finally:
        Path(image_path).unlink(missing_ok=True)


@pytest.mark.asyncio
async def test_http_image_without_suffix_uses_detected_image_suffix(
    tmp_path,
    monkeypatch,
):
    from PIL import Image as PILImage

    monkeypatch.setattr(media_utils, "get_astrbot_temp_path", lambda: str(tmp_path))
    image_buffer = BytesIO()
    PILImage.new("RGBA", (1, 1), (255, 0, 0, 128)).save(image_buffer, format="PNG")

    async def fake_download_file(_url: str, target_path: str) -> None:
        Path(target_path).write_bytes(image_buffer.getvalue())

    monkeypatch.setattr(media_utils, "download_file", fake_download_file)

    image_path = await media_utils.MediaResolver(
        "https://example.com/image?id=123",
        media_type="image",
    ).to_path()

    try:
        assert Path(image_path).suffix == ".png"
        with PILImage.open(image_path) as resolved_img:
            assert resolved_img.format == "PNG"
    finally:
        Path(image_path).unlink(missing_ok=True)


@pytest.mark.asyncio
async def test_resolve_audio_ref_to_base64_data_decodes_base64_scheme(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(media_utils, "get_astrbot_temp_path", lambda: str(tmp_path))
    audio_bytes = b"RIFF\x24\x00\x00\x00WAVEfmt " + b"\x00" * 16
    audio_ref = f"base64://{base64.b64encode(audio_bytes).decode()}"

    resolved = await media_utils.resolve_media_ref_to_base64_data(
        audio_ref,
        media_type="audio",
    )

    assert resolved is not None
    assert resolved.base64_data == base64.b64encode(audio_bytes).decode()
    assert resolved.mime_type == "audio/wav"
    assert resolved.format == "wav"
    assert not list(tmp_path.iterdir())


@pytest.mark.asyncio
async def test_resolve_audio_ref_to_base64_data_ignores_internal_whitespace(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(media_utils, "get_astrbot_temp_path", lambda: str(tmp_path))
    audio_bytes = b"RIFF\x24\x00\x00\x00WAVEfmt " + b"\x00" * 16
    audio_base64 = base64.b64encode(audio_bytes).decode().rstrip("=")
    audio_ref = f"base64://{audio_base64[:8]}\n {audio_base64[8:]}"

    resolved = await media_utils.resolve_media_ref_to_base64_data(
        audio_ref,
        media_type="audio",
    )

    assert resolved is not None
    assert resolved.base64_data == base64.b64encode(audio_bytes).decode()
    assert resolved.mime_type == "audio/wav"
    assert resolved.format == "wav"
    assert not list(tmp_path.iterdir())


@pytest.mark.asyncio
async def test_record_convert_to_file_path_accepts_bare_base64(tmp_path, monkeypatch):
    monkeypatch.setattr(media_utils, "get_astrbot_temp_path", lambda: str(tmp_path))
    audio_bytes = b"RIFF\x24\x00\x00\x00WAVEfmt " + b"\x00" * 16
    audio_base64 = base64.b64encode(audio_bytes).decode()

    audio_path = await Record(file=audio_base64).convert_to_file_path()

    try:
        assert Path(audio_path).exists()
        assert Path(audio_path).read_bytes() == audio_bytes
    finally:
        Path(audio_path).unlink(missing_ok=True)


@pytest.mark.asyncio
async def test_resolve_image_ref_to_base64_data_detects_png(tmp_path):
    from PIL import Image as PILImage

    image_path = tmp_path / "image.png"
    PILImage.new("RGBA", (1, 1), (255, 0, 0, 255)).save(image_path)

    resolved = await media_utils.resolve_media_ref_to_base64_data(
        str(image_path),
        media_type="image",
    )

    assert resolved is not None
    assert resolved.mime_type == "image/png"
    assert resolved.to_data_url().startswith("data:image/png;base64,")


def test_detect_image_mime_type_accepts_path(tmp_path):
    from PIL import Image as PILImage

    image_path = tmp_path / "image.png"
    PILImage.new("RGBA", (1, 1), (255, 0, 0, 255)).save(image_path)

    assert (
        media_utils.detect_image_mime_type(image_path, default_mime_type=None)
        == "image/png"
    )


def test_detect_image_mime_type_sniffs_common_headers():
    """Header sniffing recognizes common formats from bytes alone."""
    assert (
        media_utils.detect_image_mime_type(b"\x89PNG\r\n\x1a\n" + b"\x00" * 24)
        == "image/png"
    )
    assert (
        media_utils.detect_image_mime_type(b"\xff\xd8\xff\xe0" + b"\x00" * 28)
        == "image/jpeg"
    )
    assert media_utils.detect_image_mime_type(b"GIF89a" + b"\x00" * 26) == "image/gif"
    assert (
        media_utils.detect_image_mime_type(b"RIFF\x00\x00\x00\x00WEBPVP8 ")
        == "image/webp"
    )
    assert (
        media_utils.detect_image_mime_type(b"\x00\x00\x00\x20ftypavif" + b"\x00" * 20)
        == "image/avif"
    )


def test_detect_image_mime_type_returns_default_for_unknown_input():
    """Unknown or empty headers fall back to the provided default."""
    assert (
        media_utils.detect_image_mime_type(
            b"definitely not an image", default_mime_type=None
        )
        is None
    )
    assert (
        media_utils.detect_image_mime_type(b"", default_mime_type="image/jpeg")
        == "image/jpeg"
    )


@pytest.mark.asyncio
async def test_resolve_image_ref_to_base64_data_decodes_data_uri(tmp_path, monkeypatch):
    from PIL import Image as PILImage

    monkeypatch.setattr(media_utils, "get_astrbot_temp_path", lambda: str(tmp_path))
    image_buffer = BytesIO()
    PILImage.new("RGBA", (1, 1), (255, 0, 0, 255)).save(image_buffer, format="PNG")
    image_base64 = base64.b64encode(image_buffer.getvalue()).decode()
    image_ref = f"data:image/png;base64,{image_base64}"

    resolved = await media_utils.resolve_media_ref_to_base64_data(
        image_ref,
        media_type="image",
    )

    assert resolved is not None
    assert resolved.to_data_url() is image_ref
    assert resolved.base64_data == image_base64
    assert resolved.mime_type == "image/png"
    assert resolved.to_bytes() == image_buffer.getvalue()
    assert resolved.to_data_url() == image_ref
    assert not list(tmp_path.iterdir())


@pytest.mark.asyncio
async def test_ensure_jpeg_converts_png_to_temp_jpg(tmp_path, monkeypatch):
    from PIL import Image as PILImage

    temp_dir = tmp_path / "temp"
    monkeypatch.setattr(media_utils, "get_astrbot_temp_path", lambda: str(temp_dir))
    image_path = tmp_path / "image.png"
    PILImage.new("RGB", (2, 2), (255, 0, 0)).save(image_path)

    converted_path = Path(await media_utils.ensure_jpeg(str(image_path)))

    assert converted_path.suffix == ".jpg"
    assert converted_path.parent == temp_dir
    assert converted_path.exists()
    with PILImage.open(converted_path) as converted_img:
        assert converted_img.format == "JPEG"


@pytest.mark.asyncio
async def test_ensure_jpeg_keeps_alpha_png(tmp_path, monkeypatch):
    from PIL import Image as PILImage

    temp_dir = tmp_path / "temp"
    monkeypatch.setattr(media_utils, "get_astrbot_temp_path", lambda: str(temp_dir))
    image_path = tmp_path / "transparent.png"
    PILImage.new("RGBA", (2, 2), (255, 0, 0, 128)).save(image_path)

    converted_path = await media_utils.ensure_jpeg(str(image_path))

    assert converted_path == str(image_path)
    assert not temp_dir.exists()


@pytest.mark.asyncio
async def test_ensure_jpeg_keeps_animated_gif(tmp_path, monkeypatch):
    from PIL import Image as PILImage

    temp_dir = tmp_path / "temp"
    monkeypatch.setattr(media_utils, "get_astrbot_temp_path", lambda: str(temp_dir))
    image_path = tmp_path / "animated.gif"
    PILImage.new("RGB", (2, 2), (255, 0, 0)).save(
        image_path,
        format="GIF",
        save_all=True,
        append_images=[PILImage.new("RGB", (2, 2), (0, 0, 255))],
        duration=100,
        loop=0,
    )

    converted_path = await media_utils.ensure_jpeg(str(image_path))

    assert converted_path == str(image_path)
    assert not temp_dir.exists()


@pytest.mark.asyncio
async def test_ensure_jpeg_keeps_existing_jpg(tmp_path, monkeypatch):
    from PIL import Image as PILImage

    temp_dir = tmp_path / "temp"
    monkeypatch.setattr(media_utils, "get_astrbot_temp_path", lambda: str(temp_dir))
    image_path = tmp_path / "image.jpg"
    PILImage.new("RGB", (2, 2), (255, 0, 0)).save(image_path)

    converted_path = await media_utils.ensure_jpeg(str(image_path))

    assert converted_path == str(image_path)
    assert not temp_dir.exists()


@pytest.mark.asyncio
async def test_compress_image_preserves_alpha_png(tmp_path, monkeypatch):
    from PIL import Image as PILImage

    temp_dir = tmp_path / "temp"
    monkeypatch.setattr(media_utils, "get_astrbot_temp_path", lambda: str(temp_dir))
    image_path = tmp_path / "transparent.png"
    PILImage.new("RGBA", (8, 8), (255, 0, 0, 128)).save(image_path)

    compressed_path = Path(
        await media_utils.compress_image(str(image_path), max_size=2)
    )

    try:
        assert compressed_path != image_path
        assert compressed_path.suffix == ".png"
        assert compressed_path.parent == temp_dir
        with PILImage.open(compressed_path) as compressed_img:
            assert compressed_img.format == "PNG"
            assert compressed_img.mode == "RGBA"
            assert max(compressed_img.size) <= 2
            assert compressed_img.getpixel((0, 0))[3] == 128
    finally:
        compressed_path.unlink(missing_ok=True)


@pytest.mark.asyncio
async def test_compress_image_keeps_animated_gif(tmp_path, monkeypatch):
    from PIL import Image as PILImage

    temp_dir = tmp_path / "temp"
    monkeypatch.setattr(media_utils, "get_astrbot_temp_path", lambda: str(temp_dir))
    image_path = tmp_path / "animated.gif"
    PILImage.new("RGB", (8, 8), (255, 0, 0)).save(
        image_path,
        format="GIF",
        save_all=True,
        append_images=[PILImage.new("RGB", (8, 8), (0, 0, 255))],
        duration=100,
        loop=0,
    )

    compressed_path = await media_utils.compress_image(str(image_path), max_size=2)

    assert compressed_path == str(image_path)
    assert not list(temp_dir.iterdir())


@pytest.mark.asyncio
async def test_resolve_image_ref_to_base64_data_keeps_base64_scheme_fallback(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(media_utils, "get_astrbot_temp_path", lambda: str(tmp_path))

    resolved = await media_utils.resolve_media_ref_to_base64_data(
        "base64://abcd",
        media_type="image",
    )

    assert resolved is not None
    assert resolved.base64_data == "abcd"
    assert resolved.mime_type == "image/jpeg"
    assert not list(tmp_path.iterdir())


@pytest.mark.asyncio
async def test_resolve_image_ref_to_base64_data_accepts_bare_base64(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(media_utils, "get_astrbot_temp_path", lambda: str(tmp_path))

    resolved = await media_utils.resolve_media_ref_to_base64_data(
        "abcd",
        media_type="image",
    )

    assert resolved is not None
    assert resolved.base64_data == "abcd"
    assert resolved.mime_type == "image/jpeg"
    assert not list(tmp_path.iterdir())


@pytest.mark.asyncio
async def test_media_resolver_accepts_unpadded_base64_payloads(tmp_path, monkeypatch):
    monkeypatch.setattr(media_utils, "get_astrbot_temp_path", lambda: str(tmp_path))
    payload = base64.b64encode(b"abcd").decode().rstrip("=")

    image_data = await media_utils.resolve_media_ref_to_base64_data(
        f"base64://{payload}",
        media_type="image",
    )
    file_bytes = await media_utils.MediaResolver(
        f"data:application/octet-stream;base64,{payload}",
    ).to_bytes()

    assert image_data is not None
    assert image_data.base64_data == base64.b64encode(b"abcd").decode()
    assert file_bytes == b"abcd"
    assert not list(tmp_path.iterdir())


@pytest.mark.asyncio
async def test_media_resolver_cleans_materialized_file_when_audio_conversion_fails(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(media_utils, "get_astrbot_temp_path", lambda: str(tmp_path))

    async def fail_ensure_wav(*args, **kwargs):
        raise RuntimeError("ffmpeg failed")

    monkeypatch.setattr(media_utils, "ensure_wav", fail_ensure_wav)

    with pytest.raises(RuntimeError, match="ffmpeg failed"):
        await media_utils.MediaResolver(
            f"base64://{base64.b64encode(b'not wav').decode()}",
            media_type="audio",
        ).to_base64_data(strict=True)

    assert not list(tmp_path.iterdir())


@pytest.mark.asyncio
async def test_convert_audio_format_transcodes_amr_bytes_misnamed_as_wav(
    tmp_path, monkeypatch
):
    source_path = tmp_path / "voice.wav"
    source_path.write_bytes(b"#!AMR\n" + b"\x00" * 32)
    converted_path = tmp_path / "converted.wav"
    calls = []

    class FakeProcess:
        returncode = 0

        async def communicate(self):
            converted_path.write_bytes(b"RIFF\x24\x00\x00\x00WAVEfmt " + b"\x00" * 16)
            return b"", b""

    async def fake_create_subprocess_exec(*args, **kwargs):
        calls.append((args, kwargs))
        return FakeProcess()

    monkeypatch.setattr(
        media_utils.asyncio,
        "create_subprocess_exec",
        fake_create_subprocess_exec,
    )

    result = await media_utils.convert_audio_format(
        str(source_path),
        output_format="wav",
        output_path=str(converted_path),
    )

    assert result == str(converted_path)
    assert calls
    assert calls[0][0][:4] == ("ffmpeg", "-y", "-i", str(source_path))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "source_bytes",
    [b"#!AMR\n" + b"\x00" * 32, b"RIFF\x24\x00\x00\x00WAVEfmt " + b"\x00" * 16],
)
async def test_ensure_wav_passes_pcm_normalization_options_to_ffmpeg(
    tmp_path, monkeypatch, source_bytes
):
    source_path = tmp_path / "voice.wav"
    source_path.write_bytes(source_bytes)
    converted_path = tmp_path / "converted.wav"
    calls = []

    class FakeProcess:
        returncode = 0

        async def communicate(self):
            return b"", b""

    async def fake_create_subprocess_exec(*args, **kwargs):
        calls.append(args)
        return FakeProcess()

    monkeypatch.setattr(
        media_utils.asyncio, "create_subprocess_exec", fake_create_subprocess_exec
    )

    result = await media_utils.ensure_wav(
        str(source_path), str(converted_path), sample_rate=16000, channels=1
    )

    assert result == str(converted_path)
    assert calls == [
        (
            "ffmpeg", "-y", "-i", str(source_path),
            "-acodec", "pcm_s16le", "-ar", "16000", "-ac", "1",
            str(converted_path),
        )
    ]


@pytest.mark.asyncio
async def test_convert_audio_format_rewrites_misnamed_target_format(
    tmp_path, monkeypatch
):
    source_path = tmp_path / "voice.wav"
    source_path.write_bytes(b"#!AMR\n" + b"\x00" * 32)
    converted_path = tmp_path / "converted.amr"
    calls = []

    class FakeProcess:
        returncode = 0

        async def communicate(self):
            converted_path.write_bytes(b"#!AMR\n" + b"\x00" * 32)
            return b"", b""

    async def fake_create_subprocess_exec(*args, **kwargs):
        calls.append((args, kwargs))
        return FakeProcess()

    monkeypatch.setattr(
        media_utils.asyncio,
        "create_subprocess_exec",
        fake_create_subprocess_exec,
    )

    result = await media_utils.convert_audio_format(
        str(source_path),
        output_format="amr",
        output_path=str(converted_path),
    )

    assert result == str(converted_path)
    assert calls


@pytest.mark.asyncio
async def test_convert_audio_format_keeps_missing_target_path():
    missing_path = "missing.wav"

    result = await media_utils.convert_audio_format(
        missing_path,
        output_format="wav",
    )

    assert result == missing_path


@pytest.mark.asyncio
async def test_convert_audio_format_offloads_magic_byte_probe(tmp_path, monkeypatch):
    source_path = tmp_path / "voice.wav"
    source_path.write_bytes(b"RIFF\x24\x00\x00\x00WAVEfmt " + b"\x00" * 16)
    probe_calls = []

    async def fake_to_thread(func, *args):
        probe_calls.append((func, args))
        return "wav"

    monkeypatch.setattr(media_utils.asyncio, "to_thread", fake_to_thread)

    result = await media_utils.convert_audio_format(
        str(source_path),
        output_format="wav",
    )

    assert result == str(source_path)
    assert probe_calls == [(media_utils._get_audio_magic_type, (str(source_path),))]


@pytest.mark.asyncio
async def test_convert_audio_format_keeps_ogg_opus_without_reencoding(
    tmp_path, monkeypatch
):
    source_path = tmp_path / "voice.ogg"
    source_path.write_bytes(b"OggS" + b"\x00" * 20 + b"OpusHead" + b"\x00" * 32)

    async def fail_create_subprocess_exec(*args, **kwargs):
        raise AssertionError("an Ogg/Opus source should not be re-encoded")

    monkeypatch.setattr(
        media_utils.asyncio,
        "create_subprocess_exec",
        fail_create_subprocess_exec,
    )

    result = await media_utils.convert_audio_format(
        str(source_path),
        output_format="ogg",
    )

    assert result == str(source_path)


@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["http", "local"])
async def test_media_resolver_image_cleanup_respects_ownership(
    tmp_path, monkeypatch, source
):
    from PIL import Image as PILImage

    monkeypatch.setattr(media_utils, "get_astrbot_temp_path", lambda: str(tmp_path))
    image_buffer = BytesIO()
    PILImage.new("RGB", (1, 1), "red").save(image_buffer, format="PNG")
    image_bytes = image_buffer.getvalue()
    local_path = tmp_path / "original.png"
    if source == "local":
        local_path.write_bytes(image_bytes)

    async def download_image(url: str, target_path: str) -> None:
        Path(target_path).write_bytes(image_bytes)

    monkeypatch.setattr(media_utils, "download_file", download_image)
    ref = "https://example.com/image.png" if source == "http" else str(local_path)
    async with media_utils.MediaResolver(ref, media_type="image").as_path() as resolved:
        resolved_path = resolved.path
        assert resolved_path.suffix == ".png"
        assert resolved.read_bytes() == image_bytes

    if source == "http":
        assert not list(tmp_path.iterdir())
    else:
        assert local_path.read_bytes() == image_bytes


@pytest.mark.asyncio
@pytest.mark.parametrize("cancel", [False, True])
async def test_media_resolver_cleans_http_image_when_mime_detection_fails(
    tmp_path, monkeypatch, cancel
):
    monkeypatch.setattr(media_utils, "get_astrbot_temp_path", lambda: str(tmp_path))
    detection_started = asyncio.Event()
    downloaded_paths = []

    async def download_image(url: str, target_path: str) -> None:
        path = Path(target_path)
        path.write_bytes(b"\x89PNG\r\n\x1a\n")
        downloaded_paths.append(path)

    async def detect_image(path, **kwargs):
        assert Path(path).exists()
        detection_started.set()
        if cancel:
            await asyncio.Event().wait()
        raise RuntimeError("MIME detection failed")

    monkeypatch.setattr(media_utils, "download_file", download_image)
    monkeypatch.setattr(media_utils, "detect_image_mime_type_async", detect_image)

    task = asyncio.create_task(
        media_utils.MediaResolver(
            "https://example.com/image.png", media_type="image"
        ).to_bytes()
    )
    await asyncio.wait_for(detection_started.wait(), timeout=2)
    if cancel:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    else:
        with pytest.raises(RuntimeError, match="MIME detection failed"):
            await task

    assert downloaded_paths
    assert not list(tmp_path.iterdir())


@pytest.mark.asyncio
async def test_http_images_reserve_distinct_paths_when_names_collide(
    tmp_path, monkeypatch
):
    existing = tmp_path / "image.png"
    existing.write_bytes(b"another resolver")
    monkeypatch.setattr(
        media_utils,
        "_temp_media_path",
        lambda _type, suffix: tmp_path / f"image{suffix}",
    )

    async def download(url, target):
        Path(target).write_bytes(url.encode())

    async def detect(*args, **kwargs):
        return "image/png"

    monkeypatch.setattr(media_utils, "download_file", download)
    monkeypatch.setattr(media_utils, "detect_image_mime_type_async", detect)
    first, second = await asyncio.gather(
        media_utils._materialize_media_ref(
            "https://example.com/one", media_type="image"
        ),
        media_utils._materialize_media_ref(
            "https://example.com/two", media_type="image"
        ),
    )
    try:
        assert first.path != second.path
        assert first.path.read_bytes() == b"https://example.com/one"
        assert second.path.read_bytes() == b"https://example.com/two"
        assert existing.read_bytes() == b"another resolver"
    finally:
        media_utils._cleanup_paths(first.cleanup_paths)
        media_utils._cleanup_paths(second.cleanup_paths)
    assert list(tmp_path.iterdir()) == [existing]


@pytest.mark.asyncio
async def test_http_image_rename_failure_preserves_existing_file(tmp_path, monkeypatch):
    existing = tmp_path / "image.png"
    existing.write_bytes(b"another resolver")
    monkeypatch.setattr(
        media_utils,
        "_temp_media_path",
        lambda _type, suffix: tmp_path / f"image{suffix}",
    )

    async def download(_url, target):
        Path(target).write_bytes(b"download")

    async def detect(*args, **kwargs):
        return "image/png"

    def fail_replace(*args):
        raise OSError("rename failed")

    monkeypatch.setattr(media_utils, "download_file", download)
    monkeypatch.setattr(media_utils, "detect_image_mime_type_async", detect)
    monkeypatch.setattr(media_utils.os, "replace", fail_replace)
    with pytest.raises(OSError):
        await media_utils._materialize_media_ref(
            "https://example.com/image", media_type="image"
        )
    assert existing.read_bytes() == b"another resolver"
    assert list(tmp_path.iterdir()) == [existing]


@pytest.mark.asyncio
@pytest.mark.parametrize("before_replace", [True, False])
async def test_http_image_cancel_during_rename_cleans_owned_files(
    tmp_path, monkeypatch, before_replace
):
    existing = tmp_path / "image.png"
    existing.write_bytes(b"another resolver")
    monkeypatch.setattr(
        media_utils,
        "_temp_media_path",
        lambda _type, suffix: tmp_path / f"image{suffix}",
    )
    started, release, finished = threading.Event(), threading.Event(), threading.Event()
    replace = media_utils.os.replace

    async def download(_url, target):
        Path(target).write_bytes(b"download")

    async def detect(*args, **kwargs):
        return "image/png"

    def delayed_replace(source, destination):
        if not before_replace:
            replace(source, destination)
        started.set()
        try:
            if not release.wait(3):
                raise TimeoutError("rename test timed out")
            if before_replace:
                try:
                    replace(source, destination)
                except FileNotFoundError:
                    # Cancellation may have cleaned the source first.
                    pass
        finally:
            finished.set()

    monkeypatch.setattr(media_utils, "download_file", download)
    monkeypatch.setattr(media_utils, "detect_image_mime_type_async", detect)
    monkeypatch.setattr(media_utils.os, "replace", delayed_replace)
    task = asyncio.create_task(
        media_utils._materialize_media_ref(
            "https://example.com/image", media_type="image"
        )
    )
    try:
        assert await asyncio.to_thread(started.wait, 3)
        task.cancel()
        await asyncio.sleep(0)
        assert not task.done()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
    finally:
        release.set()
        assert await asyncio.to_thread(finished.wait, 3)
    assert existing.read_bytes() == b"another resolver"
    assert list(tmp_path.iterdir()) == [existing]


@pytest.mark.asyncio
async def test_http_image_uses_real_downloader_and_cleans_owned_paths(
    tmp_path, monkeypatch
):
    from aiohttp import web
    from PIL import Image as PILImage

    monkeypatch.setattr(media_utils, "get_astrbot_temp_path", lambda: str(tmp_path))
    image = BytesIO()
    PILImage.new("RGB", (1, 1), "red").save(image, format="PNG")
    body = image.getvalue()

    async def serve_image(_request):
        return web.Response(body=body)

    app = web.Application()
    app.router.add_get("/image", serve_image)
    runner = web.AppRunner(app)
    await runner.setup()
    server = web.TCPSite(runner, "127.0.0.1", 0)
    await server.start()
    port = runner.addresses[0][1]
    try:
        async with media_utils.MediaResolver(
            f"http://127.0.0.1:{port}/image", media_type="image"
        ).as_path() as resolved:
            assert resolved.path.suffix == ".png"
            assert resolved.read_bytes() == body
        assert not list(tmp_path.iterdir())
    finally:
        await runner.cleanup()


@pytest.mark.asyncio
async def test_media_resolver_cleans_http_target_when_download_fails(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(media_utils, "get_astrbot_temp_path", lambda: str(tmp_path))

    async def fail_download(url: str, target_path: str) -> None:
        Path(target_path).write_bytes(b"partial")
        raise RuntimeError("download failed")

    monkeypatch.setattr(media_utils, "download_file", fail_download)

    with pytest.raises(RuntimeError, match="download failed"):
        await media_utils.MediaResolver(
            "https://example.com/audio.wav?token=secret",
            media_type="audio",
        ).to_base64_data(strict=True)

    assert not list(tmp_path.iterdir())


@pytest.mark.asyncio
@pytest.mark.parametrize("media_type", ["image", "audio", "file"])
async def test_media_resolver_rejects_directory_ref(tmp_path, media_type):
    with pytest.raises(ValueError, match="not a regular file"):
        await media_utils.MediaResolver(str(tmp_path), media_type=media_type).to_path()

    with pytest.raises(ValueError, match="not a regular file"):
        await media_utils.MediaResolver(tmp_path.as_uri(), media_type=media_type).to_path()


@pytest.mark.asyncio
async def test_media_resolver_rejects_unresolved_image_url_path():
    ref = "/api/v1/files/tokens/ddbb1afd-84d9-4b1d-9b0e-5c7e6fe75684"

    with pytest.raises(FileNotFoundError) as excinfo:
        await media_utils.MediaResolver(ref, media_type="image").to_path()

    assert ref in str(excinfo.value)


@pytest.mark.asyncio
async def test_media_resolver_rejects_missing_image_file_uri(tmp_path):
    with pytest.raises(FileNotFoundError):
        await media_utils.MediaResolver(
            (tmp_path / "missing.png").as_uri(),
            media_type="image",
        ).to_path()


@pytest.mark.asyncio
@pytest.mark.parametrize("media_type", ["audio", "file"])
async def test_media_resolver_keeps_pending_path_for_non_image(tmp_path, media_type):
    # Platforms such as NapCat can hand over a path before the file is readable.
    missing = str(tmp_path / "not-written-yet.amr")

    resolved = await media_utils.MediaResolver(missing, media_type=media_type).to_path()

    assert resolved == missing


@pytest.mark.asyncio
async def test_record_keeps_pending_local_path_for_platform_races(tmp_path):
    # The STT stage retries this path until the platform finishes writing it.
    missing = tmp_path / "not-written-yet.amr"

    resolved = await Record(file=str(missing)).convert_to_file_path()

    assert resolved == str(missing)


@pytest.mark.asyncio
async def test_image_base64_data_degrades_for_unresolved_ref_when_not_strict():
    ref = "/api/v1/files/tokens/ddbb1afd-84d9-4b1d-9b0e-5c7e6fe75684"

    assert await media_utils.resolve_image_ref_to_base64_data(ref) is None
    assert await media_utils.MediaResolver(ref, media_type="image").to_data_url() is None

    with pytest.raises(FileNotFoundError):
        await media_utils.resolve_image_ref_to_base64_data(ref, strict=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["directory", "empty"])
async def test_image_base64_data_degrades_for_non_regular_ref_when_not_strict(
    tmp_path, kind
):
    ref = str(tmp_path) if kind == "directory" else ""

    assert await media_utils.resolve_image_ref_to_base64_data(ref) is None
    assert await media_utils.MediaResolver(ref, media_type="image").to_data_url() is None

    with pytest.raises(ValueError):
        await media_utils.resolve_image_ref_to_base64_data(ref, strict=True)


@pytest.mark.asyncio
async def test_media_resolver_materializes_oversized_bare_base64_image(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(media_utils, "get_astrbot_temp_path", lambda: str(tmp_path))
    # Past the Windows path limit stat() raises ValueError while pathlib's
    # exists() reports False, so the payload must still be decoded and stored.
    payload = base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"a" * (30 * 1024)).decode()
    assert len(payload) > 32767

    resolved = await media_utils.MediaResolver(payload, media_type="image").to_path()

    assert Path(resolved).read_bytes() == base64.b64decode(payload)


@pytest.mark.asyncio
async def test_media_resolver_keeps_oversized_pending_path_for_audio():
    # An over-long reference is not a usable path, so audio keeps retrying it.
    # to_path() additionally calls Path.resolve(), which rejects over-long
    # Windows paths on its own, so assert at the materialization layer.
    ref = "/api/v1/files/tokens/" + "a" * 40000

    async with media_utils.MediaResolver(ref, media_type="audio").as_path() as resolved:
        assert resolved.path == Path(ref)


@pytest.mark.asyncio
async def test_media_resolver_prefers_existing_file_over_base64(tmp_path):
    # "abcd" is both a valid file name and a valid bare base64 payload.
    image_path = tmp_path / "abcd"
    image_path.write_bytes(b"not-really-an-image")

    resolved = await media_utils.MediaResolver(
        str(image_path),
        media_type="image",
    ).to_path()

    assert resolved == str(image_path.resolve())


@pytest.mark.asyncio
async def test_media_resolver_still_materializes_bare_base64_image(tmp_path, monkeypatch):
    monkeypatch.setattr(media_utils, "get_astrbot_temp_path", lambda: str(tmp_path))
    payload = base64.b64encode(b"abcd").decode()

    resolved = await media_utils.MediaResolver(payload, media_type="image").to_path()

    assert Path(resolved).read_bytes() == b"abcd"


@pytest.mark.asyncio
async def test_media_resolver_follows_symlink_to_regular_file(tmp_path):
    target = tmp_path / "target.png"
    target.write_bytes(b"png-bytes")
    link = tmp_path / "link.png"
    try:
        link.symlink_to(target)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks are not available in this environment")

    resolved = await media_utils.MediaResolver(str(link), media_type="image").to_path()

    assert resolved == str(link.resolve())


def test_describe_media_ref_marks_unresolved_ref():
    ref = "/api/v1/files/tokens/ddbb1afd-84d9-4b1d-9b0e-5c7e6fe75684"

    assert media_utils.describe_media_ref(ref) == (
        f"unresolved media ref name={Path(ref).name!r} len={len(ref)}"
    )


def test_describe_media_ref_does_not_include_payload_or_query():
    data_ref = "data:image/png;base64," + "A" * 128
    url_ref = "https://example.com/path/image.png?token=secret"
    described_url_ref = media_utils.describe_media_ref(url_ref)

    assert "A" * 64 not in media_utils.describe_media_ref(data_ref)
    assert "token=secret" not in described_url_ref
    assert described_url_ref == "https URL host='example.com' file='image.png' len=47"


@pytest.mark.asyncio
async def test_provider_request_assemble_context_uses_media_resolver(
    tmp_path, monkeypatch
):
    from PIL import Image as PILImage

    monkeypatch.setattr(media_utils, "get_astrbot_temp_path", lambda: str(tmp_path))
    image_buffer = BytesIO()
    PILImage.new("RGBA", (1, 1), (255, 0, 0, 255)).save(image_buffer, format="PNG")
    image_base64 = base64.b64encode(image_buffer.getvalue()).decode()
    audio_bytes = b"RIFF\x24\x00\x00\x00WAVEfmt " + b"\x00" * 16
    audio_base64 = base64.b64encode(audio_bytes).decode()

    request = ProviderRequest(
        prompt="look",
        image_urls=[f"data:image/png;base64,{image_base64}"],
        audio_urls=[f"data:audio/wav;base64,{audio_base64}"],
    )

    context = await request.assemble_context()

    assert context["content"] == [
        {"type": "text", "text": "look"},
        {
            "type": "image_url",
            "image_url": {"url": f"data:image/png;base64,{image_base64}"},
        },
        {
            "type": "audio_url",
            "audio_url": {"url": f"data:audio/wav;base64,{audio_base64}"},
        },
    ]
    assert not list(tmp_path.iterdir())


@pytest.mark.asyncio
async def test_image_and_record_components_use_media_resolver(tmp_path, monkeypatch):
    monkeypatch.setattr(media_utils, "get_astrbot_temp_path", lambda: str(tmp_path))
    image = Image.fromBase64("abcd")
    audio_bytes = b"RIFF\x24\x00\x00\x00WAVEfmt " + b"\x00" * 16
    record = Record.fromBase64(base64.b64encode(audio_bytes).decode())

    image_path = await image.convert_to_file_path()
    record_path = await record.convert_to_file_path()

    try:
        assert Path(image_path).read_bytes() == base64.b64decode("abcd")
        assert Path(record_path).read_bytes() == audio_bytes
        assert await image.convert_to_base64() == "abcd"
        assert (
            await record.convert_to_base64() == base64.b64encode(audio_bytes).decode()
        )
    finally:
        Path(image_path).unlink(missing_ok=True)
        Path(record_path).unlink(missing_ok=True)


@pytest.mark.asyncio
async def test_video_component_uses_media_resolver_for_data_uri(tmp_path, monkeypatch):
    monkeypatch.setattr(media_utils, "get_astrbot_temp_path", lambda: str(tmp_path))
    video_bytes = b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 8
    video = Video(
        file=f"data:video/mp4;base64,{base64.b64encode(video_bytes).decode()}"
    )

    video_path = await video.convert_to_file_path()

    try:
        assert Path(video_path).read_bytes() == video_bytes
        assert Path(video_path).suffix == ".mp4"
    finally:
        Path(video_path).unlink(missing_ok=True)


@pytest.mark.asyncio
async def test_record_and_video_components_accept_generic_data_uri(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(media_utils, "get_astrbot_temp_path", lambda: str(tmp_path))
    audio_bytes = b"RIFF\x24\x00\x00\x00WAVEfmt " + b"\x00" * 16
    video_bytes = b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 8
    record = Record(
        file=f"data:application/octet-stream;base64,{base64.b64encode(audio_bytes).decode()}"
    )
    video = Video(
        file=f"data:application/octet-stream;base64,{base64.b64encode(video_bytes).decode()}"
    )

    record_path = await record.convert_to_file_path()
    video_path = await video.convert_to_file_path()

    try:
        assert Path(record_path).read_bytes() == audio_bytes
        assert Path(video_path).read_bytes() == video_bytes
    finally:
        Path(record_path).unlink(missing_ok=True)
        Path(video_path).unlink(missing_ok=True)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("file:///tmp/a", True),
        ("file:/tmp/a", True),
        ("FILE:///tmp/a", True),
        ("/tmp/a", False),
        ("relative/a", False),
        ("C:/Users/a.jpg", False),
        (None, False),
        (Path("/tmp/a"), False),
    ],
)
def test_is_file_uri_uses_parsed_file_scheme(value, expected):
    assert media_utils.is_file_uri(value) is expected


def test_file_uri_to_path_supports_localhost_and_encoded_paths(tmp_path):
    media_path = tmp_path / "voice note.wav"
    media_path.write_bytes(b"audio")
    # Keep a "/" between the host and the path so the URI stays well-formed
    # on Windows, where as_posix() yields "C:/..." without a leading slash.
    file_uri = "file://localhost/" + quote(media_path.as_posix().lstrip("/"))

    assert media_utils.file_uri_to_path(file_uri) == str(media_path)


def test_file_uri_to_path_supports_standard_and_legacy_posix_file_uris(tmp_path):
    media_path = tmp_path / "voice note.wav"
    media_path.write_bytes(b"audio")

    assert media_utils.file_uri_to_path(media_path.as_uri()) == str(media_path)
    assert media_utils.file_uri_to_path(f"file:{quote(media_path.as_posix())}") == str(
        media_path
    )
    assert media_utils.file_uri_to_path(
        media_path.as_uri().replace("file:", "FILE:", 1)
    ) == str(media_path)

    if os.name != "nt":
        legacy_file_uri = f"file:///{media_path.as_posix()}"
        assert legacy_file_uri.startswith("file:////")
        assert media_utils.file_uri_to_path(legacy_file_uri) == str(media_path)


def test_file_uri_to_path_preserves_posix_root_for_container_paths():
    if os.name != "nt":
        assert media_utils.file_uri_to_path("file:///AstrBot/data/cache/image.png") == (
            "/AstrBot/data/cache/image.png"
        )


def test_from_file_system_uses_pathlib_file_uri(tmp_path):
    media_path = tmp_path / "media file.bin"
    media_path.write_bytes(b"media")
    expected_uri = media_path.resolve(strict=False).as_uri()
    expected_path = str(media_path.resolve(strict=False))

    for component in (
        Image.fromFileSystem(media_path),
        Record.fromFileSystem(media_path),
        Video.fromFileSystem(media_path),
    ):
        assert component.file == expected_uri
        assert component.path == expected_path
        if os.name != "nt":
            assert not component.file.startswith("file:////")


@pytest.mark.asyncio
async def test_video_and_file_components_accept_standard_file_uri(tmp_path):
    video_path = tmp_path / "video.mp4"
    file_path = tmp_path / "document.txt"
    video_path.write_bytes(b"video")
    file_path.write_text("document", encoding="utf-8")

    assert await Video(file=video_path.as_uri()).convert_to_file_path() == str(
        video_path
    )

    file_component = File(name="document.txt", file=file_path.as_uri())
    assert file_component.file == str(file_path)
    assert await file_component.get_file() == str(file_path)


@pytest.mark.asyncio
@pytest.mark.parametrize("single_use", [True, False])
async def test_file_token_service_accepts_standard_file_uri(tmp_path, single_use):
    file_path = tmp_path / "document with space.txt"
    file_path.write_text("document", encoding="utf-8")
    service = FileTokenService()

    token = await service.register_file(file_path.as_uri(), single_use=single_use)

    assert await service.handle_file(token) == str(file_path)


@pytest.mark.asyncio
async def test_file_token_service_reusable_token_expires(tmp_path, monkeypatch):
    file_path = tmp_path / "logo.png"
    file_path.write_bytes(b"logo")
    now = 1000.0
    monkeypatch.setattr(
        sys.modules[FileTokenService.__module__],
        "time",
        SimpleNamespace(time=lambda: now),
    )
    service = FileTokenService()
    single_use_token = await service.register_file(str(file_path), timeout=1)
    reusable_token = await service.register_file(
        str(file_path), timeout=60, single_use=False
    )

    now += 2
    assert await service.check_token_expired(single_use_token)
    assert await service.handle_file(reusable_token) == str(file_path)
    assert await service.handle_file(reusable_token) == str(file_path)
    assert not await service.check_token_expired(reusable_token)

    now += 59
    with pytest.raises(KeyError, match="Invalid or expired file token"):
        await service.handle_file(reusable_token)
    assert await service.check_token_expired(reusable_token)


@pytest.mark.asyncio
async def test_file_token_service_reusable_token_checks_file_exists(tmp_path):
    file_path = tmp_path / "logo.png"
    file_path.write_bytes(b"logo")
    service = FileTokenService()
    token = await service.register_file(str(file_path), single_use=False)
    file_path.unlink()

    with pytest.raises(FileNotFoundError, match="File does not exist"):
        await service.handle_file(token)


def test_path_mapping_accepts_standard_and_legacy_file_uri(tmp_path):
    source_root = tmp_path / "source"
    target_root = tmp_path / "target"
    source_root.mkdir()
    target_root.mkdir()
    source_file = source_root / "image.png"
    source_file.write_bytes(b"image")
    mapping = [f"{source_root}:{target_root}"]
    expected_path = str(target_root / "image.png")

    assert path_Mapping(mapping, source_file.as_uri()) == expected_path

    if os.name != "nt":
        legacy_file_uri = f"file:///{source_file.as_posix()}"
        assert path_Mapping(mapping, legacy_file_uri) == expected_path


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "rate, channels",
    [
        (24000, 1),  # supported, no resample
        (44100, 1),  # unsupported rate, triggers resample
        (22050, 1),  # unsupported rate, triggers resample
        (48000, 2),  # stereo at supported rate, triggers downmix
        (44100, 2),  # stereo + unsupported rate, triggers both
    ],
    ids=["24k-mono", "44.1k-mono", "22.05k-mono", "48k-stereo", "44.1k-stereo"],
)
async def test_tencent_silk_encoding_uses_pysilk_tencent_format(
    rate, channels, tmp_path, monkeypatch
):
    """Real pysilk end-to-end across sample rates that previously failed.

    44100 Hz was the regression trigger: pysilk rejects it with
    ENC_INPUT_INVALID_NO_OF_SAMPLES. The fix resamples to 24 kHz mono via
    audioop.ratecv before encoding.
    """
    monkeypatch.setattr(media_utils, "get_astrbot_temp_path", lambda: str(tmp_path))
    wav_path = tmp_path / "tone.wav"
    silk_path = tmp_path / "tone.silk"
    secs = 0.2
    frames = int(rate * secs)
    with wave.open(str(wav_path), "wb") as wav:
        wav.setnchannels(channels)
        wav.setsampwidth(2)
        wav.setframerate(rate)
        for i in range(frames):
            sample = int(0.2 * 32767 * math.sin(2 * math.pi * 440 * i / rate))
            for _ in range(channels):
                wav.writeframesraw(struct.pack("<h", sample))

    duration = await wav_to_tencent_silk(str(wav_path), str(silk_path))
    silk_bytes = silk_path.read_bytes()
    async with media_utils.MediaResolver(
        str(wav_path),
        media_type="audio",
        default_suffix=".wav",
    ).as_path(target_format="tencent_silk") as resolved:
        resolved_silk_path = resolved.path
        resolved_silk_bytes = resolved_silk_path.read_bytes()
        assert resolved.format == "tencent_silk"
        assert resolved.mime_type == "audio/silk"

    assert duration == pytest.approx(secs, abs=0.05)
    assert silk_bytes.startswith(b"\x02#!SILK_V3")
    assert resolved_silk_bytes.startswith(b"\x02#!SILK_V3")
    assert not resolved_silk_path.exists()


def _make_wav(path, rate, channels=1, secs=0.2, freq=440):
    """Write a short sine-tone WAV at the given rate/channels."""
    nframes = int(rate * secs)
    with wave.open(str(path), "wb") as wav:
        wav.setnchannels(channels)
        wav.setsampwidth(2)
        wav.setframerate(rate)
        for i in range(nframes):
            sample = int(0.2 * 32767 * math.sin(2 * math.pi * freq * i / rate))
            for _ in range(channels):
                wav.writeframesraw(struct.pack("<h", sample))


class _FakePysilk:
    """Stand-in for the ``pysilk`` module that records encode() calls."""

    def __init__(self):
        self.calls = []

    def encode(self, input_io, output_io, sample_rate, bit_rate, tencent=True):
        self.calls.append({"sample_rate": sample_rate, "tencent": tencent})
        output_io.write(b"\x02#!SILK_V3")


@pytest.mark.asyncio
async def test_wav_to_tencent_silk_resamples_unsupported_rate(tmp_path, monkeypatch):
    """44100 Hz input must be resampled to 24 kHz before pysilk.encode."""
    fake = _FakePysilk()
    monkeypatch.setitem(sys.modules, "pysilk", fake)

    wav_path = tmp_path / "tts_44100.wav"
    _make_wav(wav_path, 44100)

    silk_path = tmp_path / "out.silk"
    await wav_to_tencent_silk(str(wav_path), str(silk_path))

    assert len(fake.calls) == 1
    assert fake.calls[0]["sample_rate"] == 24000
    assert fake.calls[0]["tencent"] is True
    assert silk_path.read_bytes().startswith(b"\x02#!SILK_V3")


@pytest.mark.asyncio
async def test_wav_to_tencent_silk_resamples_stereo(tmp_path, monkeypatch):
    """Stereo input at a supported rate must still be downmixed to mono."""
    fake = _FakePysilk()
    monkeypatch.setitem(sys.modules, "pysilk", fake)

    wav_path = tmp_path / "stereo_48k.wav"
    _make_wav(wav_path, 48000, channels=2)

    await wav_to_tencent_silk(str(wav_path), str(tmp_path / "out.silk"))

    assert len(fake.calls) == 1
    # 48000 Hz is supported, so only downmix happens -- rate stays unchanged.
    assert fake.calls[0]["sample_rate"] == 48000


@pytest.mark.asyncio
async def test_wav_to_tencent_silk_skips_resample_for_supported_rate(
    tmp_path, monkeypatch
):
    """24000 Hz mono must go straight to pysilk without resampling."""
    fake = _FakePysilk()
    monkeypatch.setitem(sys.modules, "pysilk", fake)

    wav_path = tmp_path / "tone_24k.wav"
    _make_wav(wav_path, 24000)

    await wav_to_tencent_silk(str(wav_path), str(tmp_path / "out.silk"))

    assert len(fake.calls) == 1
    assert fake.calls[0]["sample_rate"] == 24000


@pytest.mark.asyncio
async def test_prepare_model_image_skips_oversized_input(tmp_path, monkeypatch):
    """Inputs above the model-image byte cap must be skipped before decoding."""
    from PIL import Image as PILImage

    monkeypatch.setattr(media_utils, "get_astrbot_temp_path", lambda: str(tmp_path))
    image_path = tmp_path / "oversized.png"
    PILImage.new("RGB", (4, 4)).save(image_path, format="PNG")
    with image_path.open("ab") as f:
        f.truncate(media_utils.MODEL_IMAGE_MAX_INPUT_BYTES + 1)

    def fail_read(self):
        pytest.fail("Oversized inputs must be rejected before reading image bytes")

    monkeypatch.setattr(media_utils.ResolvedMediaFile, "read_bytes", fail_read)
    with pytest.raises(media_utils.ImageInputTooLargeError) as error:
        await media_utils.prepare_model_image(
            str(image_path), max_size=1280, output_dir=tmp_path
        )

    assert str(error.value) == str(image_path)
    assert image_path.is_file()


@pytest.mark.asyncio
@pytest.mark.parametrize("input_size", [33 * 1024 * 1024, 64 * 1024 * 1024])
async def test_prepare_model_image_accepts_inputs_up_to_64_mib(tmp_path, input_size):
    """The input cap includes 64 MiB; accepted inputs still obey the output cap."""
    from PIL import Image as PILImage

    image_path = tmp_path / "large.png"
    PILImage.new("RGB", (4, 4)).save(image_path, format="PNG")
    with image_path.open("ab") as file:
        file.truncate(input_size)

    result = await media_utils.prepare_model_image(
        str(image_path), max_size=1280, output_dir=tmp_path / "previews"
    )

    assert result is not None
    output_path, is_montage, needs_cleanup, original_path = result
    assert original_path == str(image_path)
    assert not is_montage and needs_cleanup
    assert Path(output_path).stat().st_size < 512 * 1024
    assert image_path.stat().st_size == input_size


def test_convert_image_bytes_reuses_small_in_range_input():
    """A small oriented in-range PNG keeps its original bytes."""
    from PIL import Image as PILImage

    buffer = BytesIO()
    PILImage.new("RGB", (10, 10), (255, 0, 0)).save(buffer, format="PNG")
    source = buffer.getvalue()

    result, is_montage = media_utils._prepare_model_image_sync(source, 1280)

    assert result is source
    assert not is_montage


def test_convert_image_bytes_reencodes_large_in_range_input(tmp_path, monkeypatch):
    """An in-range but byte-heavy PNG is re-encoded instead of reused."""
    from PIL import Image as PILImage

    monkeypatch.setattr(media_utils, "get_astrbot_temp_path", lambda: str(tmp_path))
    img = PILImage.new("RGB", (1024, 1024))
    img.frombytes(os.urandom(1024 * 1024 * 3))
    buffer = BytesIO()
    img.save(buffer, format="PNG")
    source = buffer.getvalue()
    assert len(source) >= media_utils.MODEL_IMAGE_MAX_BYTES

    result, is_montage = media_utils._prepare_model_image_sync(source, 1280)

    assert not is_montage
    assert result is not source
    assert result[:2] == b"\xff\xd8"
    assert len(result) < media_utils.MODEL_IMAGE_MAX_BYTES


@pytest.mark.asyncio
async def test_image_base64_data_degrades_download_http_error(tmp_path, monkeypatch):
    monkeypatch.setattr(media_utils, "get_astrbot_temp_path", lambda: str(tmp_path))
    resolve = media_utils.resolve_media_ref_to_base64_data
    url = "https://example.com/expired.jpg"
    err = media_utils.DownloadFileHTTPError("HTTP status code: 400")
    monkeypatch.setattr(media_utils, "download_file", AsyncMock(side_effect=err))
    assert await resolve(url, media_type="image") is None
    with pytest.raises(media_utils.DownloadFileHTTPError):
        await resolve(url, media_type="image", strict=True)
    boom = RuntimeError("unexpected")
    monkeypatch.setattr(media_utils, "download_file", AsyncMock(side_effect=boom))
    with pytest.raises(RuntimeError, match="unexpected"):
        await resolve(url, media_type="image")
