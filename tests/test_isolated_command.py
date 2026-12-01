import asyncio
import json
import os
import time

import psutil
import pytest

from astrbot.core.star import isolated_command, isolated_worker
from astrbot.core.star.isolated_command import IsolatedCommand


def _wait_for_file(path):
    deadline = time.monotonic() + 5
    while not path.exists() and time.monotonic() < deadline:
        time.sleep(0.01)
    return path.exists()


@pytest.mark.parametrize(
    ("data", "field"),
    [
        (b'{"v":true,"reply":"hello"}', "reply"),
        (b'{"v":1,"v":1,"reply":"hello"}', "reply"),
        (b'{"v":2,"reply":null}', "reply"),
        (b'{"v":1,"text":null}', "text"),
        (b'{"v":1,"reply":{"command":"admin"}}', "reply"),
        (b'{"v":1,"text":"a","sender":"b"}', "text"),
        (b'{"v":1,"error":"unknown"}', "reply"),
        (b'{"v":1,"text":"\xff"}', "text"),
        (b" " * (isolated_worker.MAX_FRAME + 1), "text"),
    ],
)
def test_protocol_rejects_malformed_frames(data, field):
    with pytest.raises(ValueError):
        isolated_worker.decode(data, field)


@pytest.mark.parametrize(
    "spec",
    [
        {"command": "../other", "permission": "member"},
        {"command": "echo"},
        {"command": "echo", "permission": "sudo"},
        {"command": "echo", "permission": "admin", "entry": "other.py"},
    ],
)
def test_manifest_rejects_invalid_command(tmp_path, spec):
    (tmp_path / "isolated.py").touch()
    (tmp_path / isolated_command.MANIFEST).write_text(json.dumps(spec))
    with pytest.raises(ValueError):
        IsolatedCommand(tmp_path).register("test.main", "test")


def test_entry_must_be_inside_plugin_directory(tmp_path, require_symlink):
    directory = tmp_path / "plugin"
    directory.mkdir()
    (directory / isolated_command.MANIFEST).write_text(
        '{"command":"echo","permission":"admin"}'
    )
    other = tmp_path / "other.py"
    other.touch()
    (directory / "isolated.py").symlink_to(other)
    with pytest.raises(ValueError, match="local plugin file"):
        IsolatedCommand(directory).register("test.main", "test")


@pytest.fixture
def runtime(tmp_path):
    (tmp_path / "isolated.py").write_text(
        "import os, time\n"
        "from pathlib import Path\n"
        "def handle(text):\n"
        '    if text == "crash": os._exit(37)\n'
        '    if text == "unsupported": return [1]\n'
        '    if text == "silent": return None\n'
        '    if text == "block":\n'
        '        Path("starting").write_text(str(os.getpid()))\n'
        '        Path("starting").replace("started")\n'
        "        time.sleep(60)\n"
        "    return text\n",
        encoding="utf-8",
    )
    return IsolatedCommand(tmp_path)


@pytest.mark.asyncio
async def test_worker_crash_and_bad_reply_do_not_poison_next_call(runtime, mock_event):
    with pytest.raises(RuntimeError, match="exited with code 37"):
        await runtime.handle(mock_event, "crash")
    with pytest.raises(RuntimeError, match="during reply"):
        await runtime.handle(mock_event, "unsupported")
    assert await runtime.handle(mock_event, "silent") is None
    await runtime.handle(mock_event, "next")
    mock_event.plain_result.assert_called_once_with("next")


@pytest.mark.asyncio
@pytest.mark.parametrize("stop", ["timeout", "cancel", "disable"])
async def test_blocking_worker_is_reaped(
    runtime, mock_event, tmp_path, monkeypatch, stop
):
    if stop == "timeout":
        monkeypatch.setattr(isolated_command, "REQUEST_TIMEOUT", 2.0)
    call = asyncio.create_task(runtime.handle(mock_event, "block"))
    try:
        assert await asyncio.to_thread(_wait_for_file, tmp_path / "started")
        worker = psutil.Process(int((tmp_path / "started").read_text()))
        assert worker.pid != os.getpid()
        with pytest.raises(RuntimeError, match="busy"):
            await runtime.handle(mock_event, "concurrent")
        if stop == "disable":
            await runtime.close()
            with pytest.raises(RuntimeError, match="stopped"):
                await call
            with pytest.raises(RuntimeError, match="disabled"):
                await runtime.handle(mock_event, "after disable")
        elif stop == "cancel":
            call.cancel()
            with pytest.raises(asyncio.CancelledError):
                await call
        else:
            with pytest.raises(TimeoutError, match="timed out"):
                await call
        try:
            status = worker.status()
        except psutil.NoSuchProcess:
            pass
        else:
            assert status == "terminated"
        if stop != "disable":
            await runtime.handle(mock_event, "next")
            mock_event.plain_result.assert_called_once_with("next")
    finally:
        await runtime.close()
        await asyncio.gather(call, return_exceptions=True)


@pytest.mark.asyncio
async def test_legacy_async_handler_stays_in_process(mock_event):
    from astrbot.core.message.message_event_result import MessageEventResult
    from astrbot.core.pipeline.context_utils import call_handler

    seen = []

    async def legacy(event):
        seen.append(os.getpid())
        return event.plain_result("legacy")

    mock_event.plain_result.side_effect = lambda text: MessageEventResult().message(
        text
    )
    async for _ in call_handler(mock_event, legacy):
        pass
    assert seen == [os.getpid()]
    assert mock_event.set_result.call_args.args[0].get_plain_text() == "legacy"
