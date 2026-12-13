from __future__ import annotations

import base64
import hashlib
import importlib.util
import zipfile
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from astrbot.core.star.sdk_bridge.venv import ensure_plugin_venv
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
@pytest.mark.parametrize("source", ["requirements.txt", "pyproject.toml"])
async def test_runner_imports_isolated_dependency(tmp_path, monkeypatch, source):
    monkeypatch.setattr(
        "astrbot.core.star.sdk_bridge.venv.get_astrbot_data_path",
        lambda: str(tmp_path / "data"),
    )
    wheel = fabricate_wheel(tmp_path)
    root = tmp_path / "dep_plugin"
    write_sdk_plugin(
        root,
        """
from astrbot_sdk import Plugin
from fake_sdk_dep import VALUE

class TestPlugin(Plugin):
    def __init__(self, ctx):
        super().__init__(ctx)
        assert VALUE == 42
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
    (root / source).write_text(declaration, "utf-8")
    bridge = SDKTestPlugin(root, MagicMock())
    try:
        await bridge.start()
        assert importlib.util.find_spec("fake_sdk_dep") is None
        # Reusing the environment must work even if the wheel is gone.
        wheel.unlink()
        assert await ensure_plugin_venv(root, MagicMock())
    finally:
        await bridge.stop()
