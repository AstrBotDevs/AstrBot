import copy
import json

from click.testing import CliRunner

from astrbot.cli.commands.cmd_conf import conf
from astrbot.cli.commands.cmd_password import password
from astrbot.core.config.default import DEFAULT_CONFIG
from astrbot.core.utils.auth_password import verify_dashboard_password


def _write_config(root):
    (root / ".astrbot").touch()
    data_dir = root / "data"
    data_dir.mkdir()
    config = copy.deepcopy(DEFAULT_CONFIG)
    config["dashboard"]["password_change_required"] = True
    config["dashboard"]["password_storage_upgraded"] = False
    config_path = data_dir / "cmd_config.json"
    config_path.write_text(
        json.dumps(config, ensure_ascii=False, indent=2),
        encoding="utf-8-sig",
    )
    return config_path


def _read_config(config_path):
    return json.loads(config_path.read_text(encoding="utf-8-sig"))


def test_password_command_changes_dashboard_password(monkeypatch, tmp_path):
    config_path = _write_config(tmp_path)
    monkeypatch.chdir(tmp_path)

    runner = CliRunner()
    result = runner.invoke(
        password,
        input="AstrbotChanged123\nAstrbotChanged123\n",
    )

    assert result.exit_code == 0
    config = _read_config(config_path)
    dashboard_config = config["dashboard"]
    assert verify_dashboard_password(
        dashboard_config["pbkdf2_password"],
        "AstrbotChanged123",
    )
    assert verify_dashboard_password(
        dashboard_config["password"],
        "AstrbotChanged123",
    )
    assert dashboard_config["password_storage_upgraded"] is True
    assert dashboard_config["password_change_required"] is False


def test_password_command_can_update_dashboard_username(monkeypatch, tmp_path):
    config_path = _write_config(tmp_path)
    monkeypatch.chdir(tmp_path)

    runner = CliRunner()
    result = runner.invoke(
        password,
        ["--username", "astrbot-admin"],
        input="AstrbotChanged123\nAstrbotChanged123\n",
    )

    assert result.exit_code == 0
    config = _read_config(config_path)
    assert config["dashboard"]["username"] == "astrbot-admin"


def test_conf_set_dashboard_password_updates_password_state(monkeypatch, tmp_path):
    config_path = _write_config(tmp_path)
    monkeypatch.chdir(tmp_path)

    runner = CliRunner()
    result = runner.invoke(
        conf,
        ["set", "dashboard.password", "AstrbotChanged123"],
    )

    assert result.exit_code == 0
    config = _read_config(config_path)
    dashboard_config = config["dashboard"]
    assert verify_dashboard_password(
        dashboard_config["pbkdf2_password"],
        "AstrbotChanged123",
    )
    assert dashboard_config["password_storage_upgraded"] is True
    assert dashboard_config["password_change_required"] is False


def test_cli_save_config_preserves_existing_file_on_write_failure(
    monkeypatch, tmp_path
):
    config_path = _write_config(tmp_path)
    monkeypatch.delenv("ASTRBOT_ROOT", raising=False)
    monkeypatch.chdir(tmp_path)
    original_content = config_path.read_text(encoding="utf-8-sig")

    def failing_dump(*args, **kwargs):
        file_obj = args[1]
        file_obj.write("{")
        raise RuntimeError("simulated interrupted write")

    monkeypatch.setattr("astrbot.cli.commands.cmd_conf.json.dump", failing_dump)

    runner = CliRunner()
    result = runner.invoke(
        password,
        input="AstrbotChanged123\nAstrbotChanged123\n",
    )

    assert result.exit_code != 0
    assert config_path.read_text(encoding="utf-8-sig") == original_content
    assert [p.name for p in (tmp_path / "data").iterdir()] == ["cmd_config.json"]
