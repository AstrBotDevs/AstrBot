from __future__ import annotations

import sys
import types
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import aiohttp
import pytest

if "boxlite" not in sys.modules:
    sys.modules["boxlite"] = types.ModuleType("boxlite")

from astrbot.core.astr_agent_runtime.computer import file_read_utils
from astrbot.core.astr_agent_runtime.computer.booters import boxlite as boxlite_booter
from astrbot.core.astr_agent_runtime.tools.computer_tools import python as python_tool


class _FakeResponse:
    def __init__(self, status: int = 200, chunks=(), text: str = ""):
        self.status = status
        self._chunks = list(chunks)
        self._text = text
        self.content = self

    async def text(self) -> str:
        return self._text

    async def iter_chunked(self, _size: int):
        for chunk in self._chunks:
            if isinstance(chunk, BaseException):
                raise chunk
            yield chunk

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


class _FakeFormData:
    def __init__(self) -> None:
        self.fields: dict[str, tuple[object, dict]] = {}

    def add_field(self, name: str, value: object, **kwargs) -> None:
        self.fields[name] = (value, kwargs)


class _FakeSession:
    def __init__(self, recorder: dict, response: _FakeResponse):
        self.recorder = recorder
        self.response = response

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    def post(self, url: str, *, data=None, headers=None, json=None):
        self.recorder["request"] = {
            "method": "POST",
            "url": url,
            "data": data,
            "headers": headers,
            "json": json,
        }
        return self.response

    def get(self, url: str, *, params=None, headers=None, **kwargs):
        self.recorder["request"] = {
            "method": "GET",
            "url": url,
            "params": params,
            "headers": headers,
            **kwargs,
        }
        return self.response


def _patch_session(monkeypatch, response: _FakeResponse) -> dict:
    recorder: dict = {}
    monkeypatch.setattr(
        boxlite_booter.aiohttp,
        "ClientSession",
        lambda timeout=None: _FakeSession(recorder, response),
    )
    return recorder


@pytest.mark.parametrize(
    ("raw_path", "expected"),
    [
        ("/home/ship_session-1/workspace/out/report.txt", "out/report.txt"),
        ("/workspace/report.txt", "report.txt"),
        ("workspace/report.txt", "report.txt"),
        ("./report.txt", "report.txt"),
        ("report.txt", "report.txt"),
        ("/home/ship_x/workspace/skills/skills.zip", "skills/skills.zip"),
        (" report.txt ", " report.txt "),
        ("/workspace/ report.txt ", " report.txt "),
        ("/workspace/trailing.txt ", "trailing.txt "),
    ],
)
def test_sandbox_relative_path_accepts_workspace_paths(raw_path, expected):
    assert boxlite_booter._sandbox_relative_path(raw_path) == expected


@pytest.mark.parametrize(
    "raw_path",
    [
        "",
        "   ",
        "/etc/passwd",
        "../secret.txt",
        "/home/ship_x/workspace/../secret.txt",
        "/home/ship_x/workspace",
        "/home/other/workspace/file.txt",
    ],
)
def test_sandbox_relative_path_rejects_unsafe_paths(raw_path):
    with pytest.raises(ValueError):
        boxlite_booter._sandbox_relative_path(raw_path)


@pytest.mark.asyncio
async def test_boxlite_upload_uses_single_scheme_header_and_relative_path(
    monkeypatch, tmp_path: Path
):
    client = boxlite_booter.MockShipyardSandboxClient(
        sb_url="http://127.0.0.1:23456/", session_id="session-1"
    )
    local_file = tmp_path / "report.txt"
    local_file.write_text("hello", encoding="utf-8")
    recorder = _patch_session(monkeypatch, _FakeResponse(200))
    monkeypatch.setattr(boxlite_booter.aiohttp, "FormData", _FakeFormData)

    result = await client.upload_file(
        str(local_file), "/home/ship_session-1/workspace/out/report.txt"
    )

    assert result == {
        "success": True,
        "message": "File uploaded successfully",
        "file_path": "out/report.txt",
    }
    request = recorder["request"]
    assert request["url"] == "http://127.0.0.1:23456/upload"
    assert request["headers"] == {"X-SESSION-ID": "session-1"}
    assert request["data"].fields["file_path"] == ("out/report.txt", {})
    assert request["data"].fields["file"][1]["filename"] == "report.txt"


@pytest.mark.asyncio
async def test_boxlite_upload_rejects_paths_outside_workspace(monkeypatch, tmp_path):
    client = boxlite_booter.MockShipyardSandboxClient(
        sb_url="http://127.0.0.1:23456", session_id="session-1"
    )
    local_file = tmp_path / "report.txt"
    local_file.write_text("hello", encoding="utf-8")
    recorder = _patch_session(monkeypatch, _FakeResponse(200))

    result = await client.upload_file(str(local_file), "/etc/passwd")

    assert result["success"] is False
    assert "outside the sandbox workspace" in result["error"]
    assert "request" not in recorder


@pytest.mark.asyncio
async def test_boxlite_download_writes_workspace_file(monkeypatch, tmp_path: Path):
    client = boxlite_booter.MockShipyardSandboxClient(
        sb_url="http://127.0.0.1:23456", session_id="session-1"
    )
    recorder = _patch_session(monkeypatch, _FakeResponse(200, chunks=[b"he", b"llo"]))
    local_file = tmp_path / "nested" / "out.txt"

    await client.download_file("/workspace/nested/out.txt", str(local_file))

    assert local_file.read_bytes() == b"hello"
    request = recorder["request"]
    assert request["url"] == "http://127.0.0.1:23456/download"
    assert request["params"] == {"file_path": "nested/out.txt"}
    assert request["headers"] == {"X-SESSION-ID": "session-1"}


@pytest.mark.asyncio
async def test_boxlite_download_raises_on_http_error_and_transport_error(
    monkeypatch, tmp_path: Path
):
    client = boxlite_booter.MockShipyardSandboxClient(
        sb_url="http://127.0.0.1:23456", session_id="session-1"
    )
    _patch_session(monkeypatch, _FakeResponse(404, text="missing"))
    with pytest.raises(RuntimeError, match="HTTP 404"):
        await client.download_file("missing.txt", str(tmp_path / "out.txt"))

    class _RaisingSession:
        def __init__(self, timeout=None):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        def get(self, *args, **kwargs):
            raise aiohttp.ClientConnectionError("connection lost")

    monkeypatch.setattr(boxlite_booter.aiohttp, "ClientSession", _RaisingSession)
    with pytest.raises(RuntimeError, match="connection lost"):
        await client.download_file("out.txt", str(tmp_path / "out.txt"))


@pytest.mark.asyncio
async def test_boxlite_download_failure_preserves_existing_file(
    monkeypatch, tmp_path: Path
):
    client = boxlite_booter.MockShipyardSandboxClient(
        sb_url="http://127.0.0.1:23456", session_id="session-1"
    )
    local_file = tmp_path / "out.txt"
    local_file.write_bytes(b"old")
    _patch_session(
        monkeypatch,
        _FakeResponse(
            200, chunks=[b"new", aiohttp.ClientPayloadError("stream interrupted")]
        ),
    )

    with pytest.raises(RuntimeError, match="stream interrupted"):
        await client.download_file("out.txt", str(local_file))

    assert local_file.read_bytes() == b"old"
    assert list(tmp_path.glob(".out.txt.*.part")) == []


@pytest.mark.asyncio
async def test_boxlite_available_checks_vm_and_health(monkeypatch):
    booter = boxlite_booter.BoxliteBooter()
    booter.box = SimpleNamespace(info=AsyncMock(return_value={"status": "running"}))
    booter.mocked = SimpleNamespace(sb_url="http://127.0.0.1:23456")
    recorder = _patch_session(monkeypatch, _FakeResponse(200))

    assert await booter.available() is True
    assert recorder["request"]["url"] == "http://127.0.0.1:23456/health"

    _patch_session(monkeypatch, _FakeResponse(503))
    assert await booter.available() is False

    booter.box.info = AsyncMock(return_value={"status": "stopped"})
    assert await booter.available() is False

    booter.box.info = AsyncMock(return_value={"status": "running"})
    booter._closed = True
    assert await booter.available() is False


@pytest.mark.asyncio
async def test_boxlite_available_propagates_transient_probe_errors(monkeypatch):
    booter = boxlite_booter.BoxliteBooter()
    booter.box = SimpleNamespace(
        info=AsyncMock(side_effect=RuntimeError("vm probe timeout"))
    )
    booter.mocked = SimpleNamespace(sb_url="http://127.0.0.1:23456")
    with pytest.raises(RuntimeError, match="vm probe timeout"):
        await booter.available()

    booter.box.info = AsyncMock(return_value={"status": "running"})

    class _BrokenHealthSession:
        def __init__(self, timeout=None):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        def get(self, *args, **kwargs):
            raise aiohttp.ClientConnectionError("health timeout")

    monkeypatch.setattr(boxlite_booter.aiohttp, "ClientSession", _BrokenHealthSession)
    with pytest.raises(aiohttp.ClientConnectionError, match="health timeout"):
        await booter.available()


@pytest.mark.asyncio
async def test_python_tool_accepts_boxlite_top_level_output():
    agent_context = SimpleNamespace(event=SimpleNamespace(), send_to_user=False)

    result = await python_tool.handle_result(
        {"success": True, "output": {"text": "hello", "images": []}, "error": ""},
        agent_context,
    )
    assert [item.text for item in result.content] == ["hello"]

    string_result = await python_tool.handle_result(
        {"success": True, "output": "printed", "error": ""},
        agent_context,
    )
    assert [item.text for item in string_result.content] == ["printed"]

    error_result = await python_tool.handle_result(
        {"success": False, "output": {"text": ""}, "error": "boom"},
        agent_context,
    )
    assert [item.text for item in error_result.content] == ["error: boom"]


@pytest.mark.asyncio
async def test_file_read_accepts_boxlite_top_level_output():
    class _FakePython:
        async def exec(self, code: str):
            _ = code
            return {"output": '{"size_bytes": 5}', "error": ""}

    booter = SimpleNamespace(python=_FakePython())

    payload = await file_read_utils._exec_python_json(
        booter, "print('probe')", action="file probe"
    )

    assert payload == {"size_bytes": 5}
