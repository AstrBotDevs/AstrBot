from io import BytesIO

import pytest
from PIL import Image as PILImage

from astrbot.dashboard.services.chat_service import (
    ChatService,
    unique_attachment_filename,
)


def _png(color):
    buffer = BytesIO()
    PILImage.new("RGB", (2, 2), color).save(buffer, format="PNG")
    return buffer.getvalue()


class FakeUploadFile:
    content_type = "image/png"
    content_length = None

    def __init__(self, filename, data):
        self.filename = filename
        self.data = data

    async def save(self, destination, *, max_bytes=None):
        with open(destination, "wb") as output:
            output.write(self.data)


def make_service(tmp_path, database):
    service = ChatService.__new__(ChatService)
    service.db = database
    service.attachments_dir = str(tmp_path)
    return service


@pytest.mark.asyncio
async def test_same_name_uploads_do_not_overwrite_each_other(tmp_path, database):
    service = make_service(tmp_path, database)
    red, blue = _png((255, 0, 0)), _png((0, 0, 255))

    first = await service.save_uploaded_file(FakeUploadFile("image.png", red))
    second = await service.save_uploaded_file(FakeUploadFile("image.png", blue))

    assert first["stored_filename"] != second["stored_filename"]
    assert (tmp_path / first["stored_filename"]).read_bytes() == red
    assert (tmp_path / second["stored_filename"]).read_bytes() == blue
    assert first["filename"] == second["filename"] == "image.png"


@pytest.mark.asyncio
async def test_deleting_an_attachment_keeps_same_name_files(tmp_path, database):
    service = make_service(tmp_path, database)
    first = await service.save_uploaded_file(
        FakeUploadFile("image.png", _png((1, 2, 3)))
    )
    second = await service.save_uploaded_file(
        FakeUploadFile("image.png", _png((4, 5, 6)))
    )

    await service.delete_attachments([second["attachment_id"]])

    assert (tmp_path / first["stored_filename"]).exists()
    assert not (tmp_path / second["stored_filename"]).exists()
    assert await database.get_attachment_by_id(first["attachment_id"]) is not None
    assert await database.get_attachment_by_id(second["attachment_id"]) is None


def test_unique_attachment_filename_keeps_original_name():
    assert unique_attachment_filename("报告.pdf").endswith("_报告.pdf")


def test_unique_attachment_filename_fits_in_255_bytes():
    name = unique_attachment_filename("图" * 120 + ".png")

    assert len(name.encode()) <= 255
    assert name.endswith(".png")


def test_unique_attachment_filename_with_long_suffix_fits_in_255_bytes():
    name = unique_attachment_filename("v1." + "x" * 250)

    assert len(name.encode()) <= 255
