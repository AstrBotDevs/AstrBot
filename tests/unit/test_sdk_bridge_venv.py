from __future__ import annotations

import base64
import hashlib
import importlib.util
import zipfile
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from astrbot.core.star.sdk_bridge.preflight import prepare_sdk_installation
from astrbot.core.star.sdk_bridge.venv import ensure_plugin_venv, prune_plugin_venvs
from tests.unit.sdk_runtime import SDKTestPlugin, write_sdk_plugin


def fabricate_wheel(target_dir: Path) -> Path:
    """Build a tiny offline wheel exposing fake_sdk_dep.VALUE = 42."""
    files = {
        "fake_sdk_dep/__init__.py": "VALUE = 42\n",
        "fake_sdk_dep-0.1.dist-info/METADATA": (
            "Metadata-Version: 2.1\nName: fake-sdk-dep\nVersion: 0.1\n"
        ),
        "fake_sdk_dep-0.1.dist-info/WHEEL": (
            "Wheel-Version: 1.0\nGenerator: test\n"
            "Root-Is-Purelib: true\nTag: py3-none-any\n"
        ),
    }
    record_lines = []
    for name, content in files.items():
        data = content.encode()
        digest = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=")
        record_lines.append(f"{name},sha256={digest.decode()},{len(data)}")
    record_lines.append("fake_sdk_dep-0.1.dist-info/RECORD,,")
    files["fake_sdk_dep-0.1.dist-info/RECORD"] = "\n".join(record_lines) + "\n"

    wheel_path = target_dir / "fake_sdk_dep-0.1-py3-none-any.whl"
    with zipfile.ZipFile(wheel_path, "w") as archive:
        for name, content in files.items():
            archive.writestr(name, content)
    return wheel_path


@pytest.mark.asyncio
async def test_sdk_only_runner_cannot_import_core_packages(tmp_path, monkeypatch):
    """Check the live Runner's import path even when the plugin declares no packages."""
    monkeypatch.setattr(
        "astrbot.core.star.sdk_bridge.venv.get_astrbot_data_path",
        lambda: str(tmp_path / "data"),
    )
    root = tmp_path / "sdk_only"
    write_sdk_plugin(
        root,
        """
import os
import sys
from importlib.util import find_spec
from pathlib import Path

import astrbot_sdk

assert Path(sys.prefix) == Path(os.environ["VIRTUAL_ENV"])
assert Path(astrbot_sdk.__file__).is_relative_to(sys.prefix)
assert find_spec("astrbot") is None
assert find_spec("sqlalchemy") is None

class TestPlugin(astrbot_sdk.Star):
    pass
""",
    )
    bridge = SDKTestPlugin(root, MagicMock())
    try:
        await bridge.start()
        python = await ensure_plugin_venv(root)
        prune_plugin_venvs(root.name, [root])
        assert python.is_file()
    finally:
        await bridge.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["requirements.txt", "pyproject.toml"])
async def test_runner_imports_isolated_dependency(tmp_path, monkeypatch, source):
    monkeypatch.setattr(
        "astrbot.core.star.sdk_bridge.venv.get_astrbot_data_path",
        lambda: str(tmp_path / "data"),
    )
    wheel = fabricate_wheel(tmp_path)
    root = tmp_path / "dep_plugin"
    staged = tmp_path / "staged"
    write_sdk_plugin(
        staged,
        """
from importlib.util import find_spec
from astrbot_sdk import Star
from fake_sdk_dep import VALUE

class TestPlugin(Star):
    def __init__(self, ctx):
        super().__init__(ctx)
        assert VALUE == 42
        assert find_spec("sqlalchemy") is None
""",
    )
    declaration = (
        str(wheel)
        if source == "requirements.txt"
        else (
            '[project]\nname = "dep-plugin"\nversion = "0.1"\n'
            f'dependencies = ["fake-sdk-dep @ {wheel.as_uri()}"]\n'
        )
    )
    (staged / source).write_text(declaration, "utf-8")
    await prepare_sdk_installation(staged, installation=root.name)
    # Activation must reuse the environment prepared before moving the package.
    wheel.unlink()
    staged.rename(root)
    bridge = SDKTestPlugin(root, MagicMock())
    try:
        await bridge.start()
        assert importlib.util.find_spec("fake_sdk_dep") is None
        assert await ensure_plugin_venv(root, MagicMock())
    finally:
        await bridge.stop()


@pytest.mark.asyncio
async def test_preflight_warns_outside_core_range(tmp_path, monkeypatch, caplog):
    """A well-formed SDK version outside the Core range must not block installation."""
    from astrbot.core.star.sdk_bridge import preflight

    staged = tmp_path / "staged"
    write_sdk_plugin(staged, "raise AssertionError('unexpected plugin import')")
    monkeypatch.setattr(preflight, "SUPPORTED_SDK_VERSIONS", ">=1.0.0")
    monkeypatch.setattr(preflight.logger, "propagate", True)
    await prepare_sdk_installation(staged, installation="installed")
    assert "Host range" in caplog.text


@pytest.mark.asyncio
async def test_failed_upgrade_preserves_previous_environment(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "astrbot.core.star.sdk_bridge.venv.get_astrbot_data_path",
        lambda: str(tmp_path / "data"),
    )
    plugin = tmp_path / "installed"
    backup = tmp_path / "backup"
    for directory in (plugin, backup):
        write_sdk_plugin(directory, "raise AssertionError('unexpected plugin import')")
    wheel = fabricate_wheel(backup)
    (backup / "requirements.txt").write_text(wheel.name, "utf-8")
    previous = await ensure_plugin_venv(backup, installation=plugin.name)
    broken = plugin / wheel.name
    broken.write_bytes(b"invalid wheel")
    (plugin / "requirements.txt").write_text(broken.name, "utf-8")
    with pytest.raises(ValueError, match="dependencies"):
        await prepare_sdk_installation(plugin, installation=plugin.name)
    assert previous.is_file()
    assert list(previous.parents[2].iterdir()) == [previous.parents[1]]

    # The backup keeps its environment until it is no longer a rollback target.
    prune_plugin_venvs(plugin.name, [plugin, backup])
    assert previous.is_file()
    prune_plugin_venvs(plugin.name, [plugin])
    assert not previous.exists()
