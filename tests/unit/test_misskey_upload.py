import os
from pathlib import Path
from urllib.parse import unquote

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from astrbot.core.platform.sources.misskey.misskey_api import MisskeyAPI


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("name", "expected"),
    [
        (None, "local.png"),
        (r"C:\media\photo.png", "photo.png"),
        ("/tmp/media/photo.png", "photo.png"),
        ("cover.png", "cover.png"),
        (r"set\cover.png", "cover.png" if os.name == "nt" else r"set\cover.png"),
    ],
)
async def test_upload_sends_only_the_filename(
    tmp_path: Path, name: str | None, expected: str
) -> None:
    photo = tmp_path / "local.png"
    photo.write_bytes(b"image")
    filenames = []

    async def receive(request: web.Request) -> web.Response:
        form = await request.post()
        filenames.append(unquote(form["file"].filename))
        return web.json_response({"id": "file-id"})

    app = web.Application()
    app.router.add_post("/api/drive/files/create", receive)
    async with (
        TestServer(app) as server,
        MisskeyAPI(str(server.make_url("/")), "test-token") as api,
    ):
        await api.upload_file(str(photo), name)

    assert filenames == [expected]
