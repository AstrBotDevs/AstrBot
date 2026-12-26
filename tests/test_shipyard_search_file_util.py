import asyncio
import os
import shutil
import subprocess
from types import SimpleNamespace

import pytest

from astrbot.core.astr_agent_runtime.computer.booters.cua import CuaFileSystemComponent
from astrbot.core.astr_agent_runtime.computer.booters.shipyard import (
    ShipyardFileSystemWrapper,
)
from astrbot.core.astr_agent_runtime.computer.booters.shipyard_neo import (
    NeoFileSystemComponent,
)


@pytest.mark.asyncio
@pytest.mark.parametrize("engine", ["rg", "grep"])
async def test_shell_search_probes_for_more_matches_without_cutting_context(
    tmp_path, engine
):
    executable = shutil.which(engine)
    sh = shutil.which("sh")
    if os.name != "posix" or not executable or not sh:
        pytest.skip(f"requires a POSIX shell and {engine}")
    (tmp_path / engine).symlink_to(executable)
    source = tmp_path / "sample file"
    source.write_text("hit\n" * 6, encoding="utf-8")

    async def execute(command, timeout):
        result = await asyncio.to_thread(
            subprocess.run,
            [sh, "-c", command],
            env={"PATH": f"{tmp_path}{os.pathsep}{os.environ.get('PATH', '')}"},
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        return {
            "stdout": result.stdout,
            "stderr": result.stderr,
            "exit_code": result.returncode,
        }

    shell = SimpleNamespace(exec=execute)
    sandbox = SimpleNamespace(shell=shell)
    for fs in (
        CuaFileSystemComponent(sandbox, os_type="linux"),
        ShipyardFileSystemWrapper(None, shell),
        NeoFileSystemComponent(sandbox, shell),
    ):
        matches = await fs.search_files("hit", path=str(source), result_limit=2)
        assert matches["success"]
        assert matches["content"].count("hit") == 2
        assert matches["truncated"]
        group = await fs.search_files(
            "hit", path=str(source), result_limit=1, after_context=1
        )
        assert group["success"]
        assert group["content"].count("hit") == 6
