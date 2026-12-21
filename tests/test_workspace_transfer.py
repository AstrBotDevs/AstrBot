"""Exercise Workspace transfer against a Neo provider with in-memory remote files."""

import asyncio
import os
import shutil
import threading
from types import SimpleNamespace

import pytest

from astrbot.core.computer.providers.shipyard_neo import (
    NeoFileSystemComponent,
    NeoPythonComponent,
    NeoShellComponent,
    ShipyardNeoBooter,
)
from astrbot.core.workspace import (
    LocalAccess,
    LocalPermissionPolicy,
    Workspace,
    bind_transfer,
    bind_workspace,
)
from astrbot.core.workspace.storage import workspace_write_lock
from astrbot.core.workspace.transfer import TransferBridge


@pytest.fixture
def neo():
    files = {"unrelated": b"persistent"}

    async def upload(path, content):
        files[path] = content

    async def download(path):
        if path not in files:
            raise FileNotFoundError(path)
        return files[path]

    async def read_file(path):
        return (await download(path)).decode("utf-8")

    async def delete(path):
        for name in tuple(files):
            if name == path or name.startswith(f"{path}/"):
                del files[name]

    sandbox = SimpleNamespace(
        filesystem=SimpleNamespace(
            upload=upload, download=download, read_file=read_file, delete=delete
        )
    )
    computer = ShipyardNeoBooter("http://unused.invalid", "unused")
    computer._sandbox = sandbox
    computer._shell = NeoShellComponent(sandbox)
    computer._python = NeoPythonComponent(sandbox)
    computer._fs = NeoFileSystemComponent(sandbox, computer.shell)
    return computer, files


@pytest.mark.asyncio
async def test_files_only_computer_keeps_workspace_access_without_execution(tmp_path):
    workspace = Workspace.local(tmp_path)
    assert not hasattr(workspace, "exec")
    assert not hasattr(workspace, "python")
    policy = LocalPermissionPolicy(False, False, "workspace")
    access = LocalAccess(policy, "session", "owner", False, lambda: True)
    computer = await bind_workspace(None, root=tmp_path, access=access)
    await computer.workspace.write("input", "hello")
    assert await workspace.read("input") == "hello"
    with pytest.raises(RuntimeError, match="no active"):
        await computer.exec("build")


@pytest.mark.asyncio
async def test_bound_task_freezes_execution_at_first_commit_and_releases_lease(
    tmp_path, neo
):
    computer, remote = neo

    async def run(command, *, cwd, timeout):
        assert command == "build" and timeout == 15
        remote[f"{cwd}/output"] = remote[f"{cwd}/input"].upper()
        return {"output": "built", "exit_code": 0}

    computer.sandbox.shell = SimpleNamespace(exec=run)
    workspace = Workspace.local(tmp_path)
    await workspace.write("input", "hello")

    task = await bind_transfer(
        workspace, computer, inputs=("input",), outputs=("output", "reports/size")
    )
    binding = task.binding
    assert binding is not None
    # The same path can belong to different files on the host and the provider.
    await task.workspace.write("unrelated", "local")
    assert await task.workspace.read("unrelated") == "local"
    assert await workspace.read("unrelated") == "local"
    assert await task.fs.read("unrelated") == "persistent"
    with pytest.raises(RuntimeError, match="already active"):
        await bind_transfer(Workspace.local(tmp_path), computer, inputs=(), outputs=())
    with pytest.raises(ValueError, match="foreground"):
        await task.exec("build", background=True)
    with pytest.raises(RuntimeError, match="task directory"):
        await task.python("pass")
    result = await task.exec("build", timeout=15)
    assert result["stdout"] == "built"
    assert not (tmp_path / "output").exists()
    with pytest.raises(FileNotFoundError):
        await binding.commit()
    assert await workspace.read("output") == "HELLO"
    with pytest.raises(RuntimeError, match="no longer writable"):
        await task.exec("build")
    with pytest.raises(RuntimeError, match="pending"):
        await binding.release()
    remote[f"{binding.workdir}/reports/size"] = b"5"
    await binding.commit()
    await binding.release()
    await binding.release()
    assert await workspace.read("reports/size") == "5"
    assert remote == {"unrelated": b"persistent"}
    with pytest.raises(RuntimeError, match="no active"):
        await task.exec("build")
    next_task = await bind_transfer(workspace, computer, inputs=(), outputs=())
    await next_task.binding.release()


@pytest.mark.asyncio
async def test_remote_binding_fails_before_exposing_host_files(tmp_path, neo):
    computer, remote = neo
    policy = LocalPermissionPolicy(True, False, "workspace")
    access = LocalAccess(policy, "session", "owner", False, lambda: True)
    with pytest.raises(PermissionError, match="host directory"):
        await bind_workspace(computer, root=tmp_path, access=access)
    computer.sandbox.capabilities = ("filesystem",)
    bound = await bind_workspace(computer)
    assert await bound.workspace.read("unrelated") == "persistent"
    with pytest.raises(RuntimeError, match="shell"):
        await bound.exec("build")
    with pytest.raises(RuntimeError, match="python"):
        await bound.python("pass")
    (tmp_path / "input").write_text("sensitive")
    with pytest.raises(ValueError, match="shell and filesystem"):
        await bind_transfer(
            Workspace.local(tmp_path), computer, inputs=("input",), outputs=()
        )
    assert remote == {"unrelated": b"persistent"}


@pytest.mark.asyncio
@pytest.mark.parametrize("publish", [True, False], ids=["commit", "release"])
async def test_transfer_waits_for_inflight_provider_write(tmp_path, neo, publish):
    computer, remote = neo
    started, resume = asyncio.Event(), asyncio.Event()

    async def write_file(path, content):
        started.set()
        await resume.wait()
        remote[path] = content.encode()

    computer.sandbox.filesystem.write_file = write_file
    workspace = Workspace.local(tmp_path)
    await workspace.write("input", "source")
    task = await bind_transfer(
        workspace, computer, inputs=("input",), outputs=("result",) if publish else ()
    )
    binding = task.binding
    assert binding is not None
    files = task.fs
    writer = asyncio.create_task(files.write(f"{binding.workdir}/result", "done"))
    await asyncio.wait_for(started.wait(), timeout=5)
    finish = asyncio.create_task(binding.commit() if publish else binding.release())
    try:
        await asyncio.sleep(0)
        assert not finish.done()
    finally:
        resume.set()
        await asyncio.gather(writer, finish)
    if publish:
        assert await workspace.read("result") == "done"
        await binding.release()
    assert remote == {"unrelated": b"persistent"}
    with pytest.raises(RuntimeError):
        await files.read("unrelated")
    assert await task.workspace.read("input") == "source"


@pytest.mark.asyncio
async def test_transfer_stages_declared_files_and_retries_only_pending_outputs(
    tmp_path, neo
):
    computer, remote = neo
    (tmp_path / "input.bin").write_bytes(b"\xff\x00")
    (tmp_path / "private").write_text("secret")
    bridge = TransferBridge.plan(
        tmp_path,
        inputs=("input.bin",),
        outputs=("input.bin", "reports/out.bin"),
    )
    cwd = await bridge.prepare(computer)
    assert remote == {"unrelated": b"persistent", f"{cwd}/input.bin": b"\xff\x00"}
    remote[f"{cwd}/input.bin"] = b"\x01"
    remote[f"{cwd}/ignored"] = b"do not copy"

    with pytest.raises(FileNotFoundError):
        await bridge.commit()
    with pytest.raises(RuntimeError, match="pending"):
        await bridge.release()

    assert (tmp_path / "input.bin").read_bytes() == b"\x01"
    del remote[f"{cwd}/input.bin"]
    remote[f"{cwd}/reports/out.bin"] = b"\x00\xff"
    await bridge.commit()
    await bridge.release()
    assert (tmp_path / "reports/out.bin").read_bytes() == b"\x00\xff"
    assert not (tmp_path / "ignored").exists()
    assert remote == {"unrelated": b"persistent"}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "original, current", [(None, b""), (b"first", b"other"), (b"first", None)]
)
async def test_transfer_preserves_local_changes_until_explicit_discard(
    tmp_path, neo, original, current
):
    computer, remote = neo
    target = tmp_path / "output"
    if original is not None:
        target.write_bytes(original)
    bridge = TransferBridge.plan(tmp_path, inputs=(), outputs=("output",))
    cwd = await bridge.prepare(computer)
    assert remote == {"unrelated": b"persistent"}
    remote[f"{cwd}/output"] = b"generated"
    if current is None:
        target.unlink()
    else:
        target.write_bytes(current)

    with pytest.raises(FileExistsError):
        await bridge.commit()
    assert (target.read_bytes() if target.exists() else None) == current
    assert remote[f"{cwd}/output"] == b"generated"
    await bridge.release(discard=True)
    assert remote == {"unrelated": b"persistent"}


@pytest.mark.parametrize(
    "path", ["", ".", "/root", "a/../b", r"..\secret", "D:/secret"]
)
def test_transfer_rejects_unsafe_manifest_paths(tmp_path, path):
    with pytest.raises(ValueError):
        TransferBridge.plan(tmp_path, inputs=(path,), outputs=())


@pytest.mark.asyncio
async def test_transfer_rejects_input_links_and_output_parent_swap(
    tmp_path, require_symlink, neo
):
    computer, remote = neo
    root = tmp_path / "project"
    root.mkdir()
    outside = tmp_path / "other"
    outside.mkdir()
    (outside / "data").write_bytes(b"private")
    (root / "input").symlink_to(outside / "data")
    unsafe = TransferBridge.plan(root, inputs=("input",), outputs=())
    with pytest.raises(PermissionError):
        await unsafe.prepare(computer)
    assert remote == {"unrelated": b"persistent"}

    bridge = TransferBridge.plan(root, inputs=(), outputs=("reports/data",))
    cwd = await bridge.prepare(computer)
    remote[f"{cwd}/reports/data"] = b"untrusted"
    (root / "reports").symlink_to(outside, target_is_directory=True)
    with pytest.raises(PermissionError):
        await bridge.commit()
    assert (outside / "data").read_bytes() == b"private"
    await bridge.release(discard=True)


@pytest.mark.asyncio
async def test_transfer_serializes_cleanup_and_waits_for_cancelled_publish(
    tmp_path, neo, monkeypatch
):
    computer, remote = neo
    bridge = TransferBridge.plan(tmp_path, inputs=(), outputs=("result",))
    cwd = await bridge.prepare(computer)
    remote[f"{cwd}/result"] = b"done"

    # Hold the worker while the event loop cancels and retries the commit.
    loop = asyncio.get_running_loop()
    started = asyncio.Event()
    resume = threading.Event()
    publish = bridge._publish

    def paused_publish(stage, path):
        loop.call_soon_threadsafe(started.set)
        assert resume.wait(5)
        publish(stage, path)

    monkeypatch.setattr(bridge, "_publish", paused_publish)
    commit = asyncio.create_task(bridge.commit())
    await asyncio.wait_for(started.wait(), timeout=5)
    try:
        commit.cancel()
        retry = asyncio.create_task(bridge.commit())
        cleanup = asyncio.create_task(bridge.release())
        await asyncio.sleep(0)
        assert not cleanup.done()
        assert not retry.done()
        assert workspace_write_lock(tmp_path).locked()
    finally:
        resume.set()
    with pytest.raises(asyncio.CancelledError):
        await commit
    await asyncio.gather(retry, cleanup)
    assert (tmp_path / "result").read_bytes() == b"done"
    assert remote == {"unrelated": b"persistent"}


@pytest.mark.asyncio
async def test_transfer_removes_partial_input_on_upload_failure(tmp_path, neo):
    computer, remote = neo
    (tmp_path / "input").write_bytes(b"first file")
    (tmp_path / "other").write_bytes(b"next file")

    async def interrupted_upload(path, content):
        if path.endswith("/other"):
            raise ConnectionError("upload failed")
        remote[path] = content

    computer.sandbox.filesystem.upload = interrupted_upload
    bridge = TransferBridge.plan(tmp_path, inputs=("input", "other"), outputs=())
    with pytest.raises(ConnectionError, match="upload failed"):
        await bridge.prepare(computer)
    assert remote == {"unrelated": b"persistent"}


@pytest.mark.asyncio
async def test_release_retries_after_neo_loses_the_delete_response(tmp_path, neo):
    from shipyard_neo.errors import CargoFileNotFoundError, NotFoundError

    computer, remote = neo
    workspace = Workspace.local(tmp_path)
    await workspace.write("input", "data")
    task = await bind_transfer(workspace, computer, inputs=("input",), outputs=())
    binding = task.binding
    assert binding is not None
    await binding.commit()
    filesystem = computer.sandbox.filesystem
    delete = filesystem.delete
    errors = iter((ConnectionError(), NotFoundError(), CargoFileNotFoundError()))

    async def interrupted_delete(path):
        await delete(path)
        raise next(errors)

    filesystem.delete = interrupted_delete
    with pytest.raises(ConnectionError):
        await binding.release()
    assert remote == {"unrelated": b"persistent"}
    # A missing sandbox does not confirm that the task directory is gone.
    with pytest.raises(NotFoundError):
        await binding.release()
    with pytest.raises(RuntimeError, match="already active"):
        await bind_transfer(workspace, computer, inputs=(), outputs=())

    await binding.release()
    filesystem.delete = delete
    next_task = await bind_transfer(workspace, computer, inputs=(), outputs=())
    await next_task.binding.release()


@pytest.mark.asyncio
@pytest.mark.skipif(os.name == "nt", reason="POSIX descriptor-relative replacement.")
async def test_interrupted_publish_preserves_original_and_can_retry(
    tmp_path, neo, monkeypatch
):
    computer, remote = neo
    target = tmp_path / "result"
    target.write_bytes(b"previous")
    target.chmod(0o750)
    bridge = TransferBridge.plan(tmp_path, inputs=(), outputs=("result",))
    cwd = await bridge.prepare(computer)
    remote[f"{cwd}/result"] = b"complete"

    def fail_copy(src, dst):
        dst.write(src.read(2))
        raise OSError("short write")

    with monkeypatch.context() as patch:
        patch.setattr(shutil, "copyfileobj", fail_copy)
        with pytest.raises(OSError, match="short write"):
            await bridge.commit()
    assert target.read_bytes() == b"previous"
    assert list(tmp_path.iterdir()) == [target]
    await bridge.commit()
    await bridge.release()
    assert target.read_bytes() == b"complete"
    assert target.stat().st_mode & 0o777 == 0o750
