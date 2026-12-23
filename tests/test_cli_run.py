import os
import subprocess
import sys
from pathlib import Path

import pytest
from click.testing import CliRunner

from astrbot.cli.commands import cmd_run
from astrbot.core.config.astrbot_config import (
    DASHBOARD_INITIAL_PASSWORD_ENV,
    AstrBotConfig,
)


def test_run_help_defers_core_import_until_instance_root_is_selected(tmp_path):
    # A cached core would bind the database to the inherited root before run().
    subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys\n"
            "from astrbot.cli.__main__ import cli\n"
            "cli(['run', '--reset-password', '--help'], standalone_mode=False)\n"
            "assert 'astrbot.core' not in sys.modules\n",
        ],
        cwd=Path(__file__).resolve().parents[1],
        env={**os.environ, "ASTRBOT_ROOT": str(tmp_path)},
        check=True,
    )
    assert not (tmp_path / "data" / "cmd_config.json").exists()


@pytest.mark.parametrize(
    ("flags", "env_reset"),
    [(["--reset-password"], "0"), ([], " On "), (["--reset-password"], "true")],
)
def test_run_resets_password_in_selected_root_before_startup(
    monkeypatch, tmp_path, flags, env_reset
):
    (tmp_path / ".astrbot").touch()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "path", list(sys.path))
    monkeypatch.setenv("ASTRBOT_CLI", "0")
    monkeypatch.setenv("ASTRBOT_ROOT", str(tmp_path / "previous"))
    monkeypatch.setenv("ASTRBOT_RESET_DASHBOARD_PASSWORD", env_reset)
    config_path = tmp_path / "data" / "cmd_config.json"
    monkeypatch.setenv(DASHBOARD_INITIAL_PASSWORD_ENV, "OriginalPassword123")
    AstrBotConfig(config_path=str(config_path))
    monkeypatch.setenv(DASHBOARD_INITIAL_PASSWORD_ENV, "ReplacementPassword123")

    called = False

    async def fake_run_astrbot(astrbot_root, config):
        nonlocal called
        called = True
        assert astrbot_root == tmp_path
        assert Path(config.config_path) == config_path
        assert config._generated_dashboard_password == "ReplacementPassword123"
        assert "ASTRBOT_RESET_DASHBOARD_PASSWORD" not in os.environ
        assert AstrBotConfig()["dashboard"] == config["dashboard"]

    monkeypatch.setattr(cmd_run, "run_astrbot", fake_run_astrbot)

    result = CliRunner().invoke(cmd_run.run, flags)

    assert result.exit_code == 0, result.output
    assert called is True
