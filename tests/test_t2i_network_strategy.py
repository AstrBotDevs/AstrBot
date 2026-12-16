import asyncio
from unittest.mock import AsyncMock, MagicMock

import aiohttp
import pytest

from astrbot.core.utils import io as io_utils
from astrbot.core.utils.t2i import network_strategy as ns
from astrbot.core.utils.t2i.renderer import HtmlRenderer


def _resp(status: int, body: bytes = b"", content_type: str = "image/jpeg"):
    r = MagicMock(status=status, content_type=content_type)
    r.read = AsyncMock(return_value=body)
    r.__aenter__ = AsyncMock(return_value=r)
    r.__aexit__ = AsyncMock(return_value=False)
    return r


@pytest.mark.asyncio
async def test_download_image_by_url_checks_status_and_post_tls(monkeypatch, tmp_path):
    target = tmp_path / "out.jpg"
    session = MagicMock()
    session.__aenter__ = AsyncMock(return_value=session)
    session.__aexit__ = AsyncMock(return_value=False)
    session.post.return_value = _resp(429, b'{"err":1}', "application/json")
    monkeypatch.setattr(aiohttp, "ClientSession", lambda **kw: session)

    with pytest.raises(io_utils.DownloadFileHTTPError):
        await io_utils.download_image_by_url(
            "https://t2i.example/generate", post=True, post_data={}, path=str(target)
        )
    assert not target.exists()

    session.post.reset_mock()
    session.post.side_effect = aiohttp.ClientConnectorCertificateError(
        MagicMock(), ValueError("bad cert")
    )
    with pytest.raises(aiohttp.ClientConnectorCertificateError):
        await io_utils.download_image_by_url(
            "https://t2i.example/generate", post=True, post_data={}
        )
    assert session.post.call_count == 1


@pytest.mark.asyncio
async def test_network_render_reuses_session_and_fast_fails_413(monkeypatch, tmp_path):
    resps = [
        _resp(503, b"busy", "text/plain"),
        _resp(200, b"<html>err</html>", "text/html"),
        _resp(200, b"JPEG", "image/jpeg"),
        _resp(413, b"too large", "text/plain"),
    ]
    posted: list[str] = []
    sessions: list[MagicMock] = []

    def _make_session(**kw):
        s = MagicMock(closed=False)
        s.post.side_effect = lambda url, **k: (posted.append(url), resps.pop(0))[1]
        s.close = AsyncMock(side_effect=lambda: setattr(s, "closed", True))
        sessions.append(s)
        return s

    out = tmp_path / "out.jpg"
    monkeypatch.setattr(aiohttp, "ClientSession", _make_session)
    monkeypatch.setattr(ns, "build_tls_connector", lambda: object())
    monkeypatch.setattr(
        ns, "save_temp_img", lambda b: (out.write_bytes(b), str(out))[1]
    )
    monkeypatch.setattr(ns.random, "shuffle", lambda items: None)

    strategy = ns.NetworkRenderStrategy("https://ep1.example")
    strategy.endpoints = [f"https://ep{i}.example/text2img" for i in (1, 2, 3)]

    assert await strategy.render_custom_template(
        "<p>hi</p>", {}, return_url=False
    ) == str(out)
    assert out.read_bytes() == b"JPEG" and len(posted) == 3

    posted.clear()
    with pytest.raises(RuntimeError, match="HTTP 413"):
        await strategy.render_custom_template("<p>big</p>", {}, return_url=False)
    assert posted == ["https://ep1.example/text2img/generate"] and len(sessions) == 1

    await strategy.close()
    assert sessions[0].closed


@pytest.mark.asyncio
async def test_render_t2i_propagates_cancelled_error():
    renderer = HtmlRenderer("https://ep1.example")
    renderer.network_strategy.render = AsyncMock(side_effect=asyncio.CancelledError())
    renderer.local_strategy.render = AsyncMock()
    with pytest.raises(asyncio.CancelledError):
        await renderer.render_t2i("hi", use_network=True)
    renderer.local_strategy.render.assert_not_called()
