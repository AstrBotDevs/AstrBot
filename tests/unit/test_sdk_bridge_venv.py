from __future__ import annotations

import base64
import hashlib
import importlib.util
import zipfile
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from astrbot.core.star.sdk_bridge.planner import EnvironmentPlanner
from astrbot.core.star.sdk_bridge.preflight import prepare_sdk_installation
from astrbot.core.star.sdk_bridge.venv import (
    ensure_plugin_venv,
    prune_plugin_venvs,
    read_dependency_plan,
)
from tests.unit.sdk_runtime import SDKTestPlugin, write_sdk_plugin


def fabricate_wheel(
    target_dir: Path,
    name: str = "fake_sdk_dep",
    version: str = "0.1",
    requires: str = "",
) -> Path:
    """Build an offline wheel for installer and resolver tests."""
    dist = f"{name}-{version}.dist-info"
    dependency = f"Requires-Dist: {requires}\n" if requires else ""
    files = {
        f"{name}/__init__.py": "VALUE = 42\n",
        f"{dist}/METADATA": (
            f"Metadata-Version: 2.1\nName: {name.replace('_', '-')}\nVersion: {version}\n{dependency}"
        ),
        f"{dist}/WHEEL": (
            "Wheel-Version: 1.0\nGenerator: test\n"
            "Root-Is-Purelib: true\nTag: py3-none-any\n"
        ),
    }
    record_lines = []
    for filename, content in files.items():
        data = content.encode()
        digest = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=")
        record_lines.append(f"{filename},sha256={digest.decode()},{len(data)}")
    record_lines.append(f"{dist}/RECORD,,")
    files[f"{dist}/RECORD"] = "\n".join(record_lines) + "\n"

    wheel_path = target_dir / f"{name}-{version}-py3-none-any.whl"
    with zipfile.ZipFile(wheel_path, "w") as archive:
        for filename, content in files.items():
            archive.writestr(filename, content)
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

import astrbot_plugin

assert Path(sys.prefix) == Path(os.environ["VIRTUAL_ENV"])
assert Path(astrbot_plugin.__file__).is_relative_to(sys.prefix)
assert find_spec("astrbot") is None
assert find_spec("sqlalchemy") is None

class TestPlugin(astrbot_plugin.Star):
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
from astrbot_plugin import Star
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

    # Keep the installed version's environment after the failed upgrade.
    prune_plugin_venvs(plugin.name, [backup])
    assert previous.is_file()
    prune_plugin_venvs(plugin.name, [plugin])
    assert not previous.exists()


@pytest.mark.asyncio
async def test_groups_preserve_installed_and_transitive_pins(tmp_path, monkeypatch):
    """A new release must not silently upgrade previously installed members."""
    monkeypatch.setenv("ASTRBOT_ROOT", str(tmp_path))
    monkeypatch.setenv("UV_NO_INDEX", "1")
    monkeypatch.setenv("UV_OFFLINE", "1")
    wheels = tmp_path / "wheels"
    wheels.mkdir()
    monkeypatch.setenv("UV_FIND_LINKS", str(wheels))
    fabricate_wheel(wheels, "astrbot_plugin_sdk")
    fabricate_wheel(wheels)
    fabricate_wheel(wheels, "indirect", requires="fake-sdk-dep<0.2")

    roots = []
    for name, spec in (
        ("installed", "fake-sdk-dep"),
        ("indirect", "indirect"),
        ("new", "fake-sdk-dep"),
        ("recent", "fake-sdk-dep>=0.2"),
        ("unresolvable", "missing"),
        ("unsupported", "-r extra.txt"),
    ):
        root = tmp_path / name
        root.mkdir()
        (root / "requirements.txt").write_text(f"astrbot-plugin-sdk==0.1\n{spec}\n")
        roots.append(root)
    solo = await ensure_plugin_venv(roots[0])
    fabricate_wheel(wheels, version="0.2")
    groups = await EnvironmentPlanner().plan(roots)
    assert {frozenset(members) for members, _ in groups} == {
        frozenset(roots[:2]),
        frozenset(roots[2:4]),
    }
    for members, python in groups:
        version = "0.1" if roots[0] in members else "0.2"
        assert list(python.parent.parent.rglob(f"fake_sdk_dep-{version}.dist-info"))

    # Reload the same plan without a package source or a resolver cache.
    monkeypatch.delenv("UV_FIND_LINKS")
    assert await EnvironmentPlanner().plan(roots[:4]) == groups
    keep, retire = (python for _, python in groups)
    EnvironmentPlanner.prune({keep})
    assert keep.is_file() and solo.is_file() and not retire.exists()


def test_requirements_txt_ignores_utf8_bom(tmp_path):
    root = tmp_path / "bom_plugin"
    root.mkdir()
    (root / "requirements.txt").write_bytes(b"\xef\xbb\xbffake-sdk-dep\n")

    plan = read_dependency_plan(root)

    assert plan.requirements[0] == "fake-sdk-dep"
