"""Exercise the actual SDK upload protocol against a loopback QQ server."""

import hashlib
from collections import Counter
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer
from qqbot import APIError, Client

from astrbot.core.platform.sources.qqofficial import qqofficial_message_event
from astrbot.core.platform.sources.qqofficial.qqofficial_message_event import (
    QQOfficialMessageEvent,
)


def _md5(data: bytes) -> str:
    return hashlib.md5(data, usedforsecurity=False).hexdigest()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("target", "base_path", "first"),
    [
        ({"openid": "user-1"}, "/v2/users/user-1", 0),
        ({"group_openid": "group-1"}, "/v2/groups/group-1", 1),
    ],
)
async def test_chunked_upload_supports_destination_index_base(
    tmp_path: Path, monkeypatch, target: dict, base_path: str, first: int
):
    data = b"abcdefghij"
    path = tmp_path / "report.bin"
    path.write_bytes(data)
    monkeypatch.setattr(qqofficial_message_event, "_INLINE_LIMIT", 1)
    stored = {}
    attempts = Counter()
    merged = []
    indexes = list(range(first, first + 3))

    async def receive(request):
        if request.path == "/app/getAppAccessToken":
            return web.json_response({"access_token": "token", "expires_in": 3600})
        if request.method == "PUT":
            assert "Authorization" not in request.headers
            part = int(request.path.split("/")[-1])
            stored[part] = await request.read()
            return web.Response(status=200)
        assert request.headers["Authorization"] == "QQBot token"
        body = await request.json()
        if request.path == base_path + "/upload_prepare":
            assert body == {
                "file_type": 4,
                "file_size": "10",
                "file_name": path.name,
                "md5": _md5(data),
                "sha1": hashlib.sha1(data, usedforsecurity=False).hexdigest(),
                "md5_10m": _md5(data),
            }
            return web.json_response(
                {
                    "upload_id": "upload-1",
                    "block_size": "4",
                    "parts": [
                        {
                            "index": i,
                            "presigned_url": str(server.make_url(f"/part/{i}")),
                            "block_size": "2" if i == indexes[-1] else "4",
                        }
                        for i in indexes
                    ],
                    "upload_config": {
                        "concurrency": 2,
                        "retry_timeout": 1,
                        "retry_delay": 0,
                    },
                }
            )
        if request.path == base_path + "/upload_part_finish":
            i = body["part_index"]
            assert body == {
                "part_index": i,
                "upload_id": "upload-1",
                "block_size": str(len(stored[i])),
                "md5": _md5(stored[i]),
            }
            attempts[i] += 1
            if i == first and attempts[i] == 1:
                return web.json_response({"code": 40093001}, status=400)
            return web.json_response({})
        assert request.path == base_path + "/files"
        assert body == {
            "file_type": 4,
            "srv_send_msg": False,
            "file_name": "report.bin",
            "upload_id": "upload-1",
        }
        merged.append(body)
        if len(merged) == 1:
            return web.json_response({"code": 40093001}, status=400)
        return web.json_response(
            {"file_uuid": "file-uuid", "file_info": "file-info", "ttl": 300}
        )

    app = web.Application()
    app.router.add_route("*", "/{tail:.*}", receive)
    async with (
        TestServer(app) as server,
        Client("123", "secret", base_url=str(server.make_url("/"))) as client,
    ):
        media = await QQOfficialMessageEvent.upload_group_and_c2c_media(
            SimpleNamespace(bot=client), str(path), 4, **target
        )

    assert media == {"file_uuid": "file-uuid", "file_info": "file-info", "ttl": 300}
    assert b"".join(stored[i] for i in indexes) == data
    assert attempts == {first: 2, first + 1: 1, first + 2: 1}
    assert len(merged) == 2


@pytest.mark.asyncio
async def test_hashes_use_qq_exact_md5_10m_prefix(tmp_path: Path) -> None:
    prefix = b"z" * 10_002_432
    full = prefix + b"suffix"
    path = tmp_path / "large.bin"
    path.write_bytes(full)

    async def handle(request):
        if request.path == "/app/getAppAccessToken":
            return web.json_response({"access_token": "token", "expires_in": 1800})
        assert request.path == "/v2/groups/group-1/upload_prepare"
        hashes = await request.json()
        assert hashes["md5"] == _md5(full)
        assert hashes["sha1"] == hashlib.sha1(full, usedforsecurity=False).hexdigest()
        assert hashes["md5_10m"] == _md5(prefix)
        return web.json_response({"code": 40093002}, status=400)

    app = web.Application()
    app.router.add_post("/{tail:.*}", handle)
    async with (
        TestServer(app) as server,
        Client("123", "secret", base_url=str(server.make_url("/"))) as client,
    ):
        with pytest.raises(APIError) as exc:
            await QQOfficialMessageEvent.upload_group_and_c2c_media(
                SimpleNamespace(bot=client), str(path), 4, group_openid="group-1"
            )
    assert exc.value.code == 40093002


@pytest.mark.asyncio
async def test_large_local_media_uses_chunked_uploader(monkeypatch, tmp_path: Path):
    file_path = tmp_path / "large.bin"
    file_path.write_bytes(b"ab")
    monkeypatch.setattr(qqofficial_message_event, "_INLINE_LIMIT", 1)
    receipt = {"file_uuid": "file-uuid", "file_info": "file-info", "ttl": 0}
    upload = AsyncMock(return_value=receipt)
    owner = SimpleNamespace(
        bot=SimpleNamespace(files=SimpleNamespace(upload_group=upload))
    )
    result = await QQOfficialMessageEvent.upload_group_and_c2c_media(
        owner, str(file_path), 4, file_name="large.bin", group_openid="group-1"
    )
    assert result == receipt
    upload.assert_awaited_once_with(
        "group-1", 4, path=file_path, file_name="large.bin", srv_send_msg=False
    )
