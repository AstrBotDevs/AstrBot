import pytest
import pytest_asyncio
from aiohttp import web
from aiohttp.test_utils import TestServer

from astrbot.core.utils import io

# Discord's external media proxy signs the path, query included as %3F...%26...
SIGNED_PATH = "/external/sig/%3Fformat%3Djpg%26name%3Dorig/https/pbs.twimg.com/media/A"


@pytest_asyncio.fixture
async def raw_path_server(monkeypatch):
    # Keep a developer's proxy settings away from the local test server.
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
        monkeypatch.delenv(name, raising=False)
        monkeypatch.delenv(name.lower(), raising=False)
    seen: list[str] = []

    async def handler(request: web.Request) -> web.Response:
        seen.append(request.raw_path)
        return web.Response(body=b"image-bytes")

    app = web.Application()
    app.router.add_route("GET", "/{path:.*}", handler)
    server = TestServer(app)
    await server.start_server()
    yield str(server.make_url("")).rstrip("/"), seen
    await server.close()


@pytest.mark.asyncio
async def test_download_file_keeps_encoded_url_byte_for_byte(raw_path_server, tmp_path):
    """Verify that a signed, already-encoded URL is not re-normalised."""
    base, seen = raw_path_server
    target = tmp_path / "a.jpg"

    await io.download_file(base + SIGNED_PATH, str(target))

    assert seen == [SIGNED_PATH]
    assert target.read_bytes() == b"image-bytes"


@pytest.mark.parametrize(
    ("url", "keeps_encoding"),
    [
        ("https://a.example/x/%3Fa%3Db?c=d", True),
        # Not fully encoded yet: aiohttp must still quote these.
        ("https://a.example/a b%20c.png", False),
        ("https://a.example/100%.png", False),
        ("https://a.example/x/%3Fa?list[]=1", False),
    ],
    ids=["encoded", "needs_quoting", "bare_percent", "raw_brackets"],
)
def test_preserve_encoded_url_only_freezes_fully_encoded_urls(url, keeps_encoding):
    result = io.preserve_encoded_url(url)

    assert (result is not url) is keeps_encoding
    assert str(result) == url
