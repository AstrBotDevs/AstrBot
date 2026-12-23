import copy
import json
import stat
import sys
import threading

import pytest
from click.testing import CliRunner

from astrbot.cli.commands import cmd_conf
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
    assert not list((tmp_path / "data").glob("*.tmp"))


@pytest.mark.skipif(
    sys.platform == "win32",
    reason="POSIX file mode bits are not enforced on Windows",
)
def test_cli_save_config_preserves_posix_permissions(monkeypatch, tmp_path):
    config_path = _write_config(tmp_path)
    config_path.chmod(0o640)
    monkeypatch.delenv("ASTRBOT_ROOT", raising=False)
    monkeypatch.chdir(tmp_path)

    runner = CliRunner()
    result = runner.invoke(
        password,
        input="AstrbotChanged123\nAstrbotChanged123\n",
    )

    assert result.exit_code == 0, result.output
    assert stat.S_IMODE(config_path.stat().st_mode) == 0o640


def test_cli_save_config_preserves_symlink_target(
    monkeypatch, tmp_path, require_symlink
):
    (tmp_path / ".astrbot").touch()
    external_dir = tmp_path / "external"
    external_dir.mkdir()
    target_path = external_dir / "managed_config.json"
    config = copy.deepcopy(DEFAULT_CONFIG)
    config["dashboard"]["password_change_required"] = True
    config["dashboard"]["password_storage_upgraded"] = False
    target_path.write_text(
        json.dumps(config, ensure_ascii=False, indent=2),
        encoding="utf-8-sig",
    )

    data_dir = tmp_path / "data"
    data_dir.mkdir()
    config_path = data_dir / "cmd_config.json"
    config_path.symlink_to(target_path)

    monkeypatch.delenv("ASTRBOT_ROOT", raising=False)
    monkeypatch.chdir(tmp_path)

    runner = CliRunner()
    result = runner.invoke(
        password,
        input="AstrbotChanged123\nAstrbotChanged123\n",
    )

    assert result.exit_code == 0, result.output
    assert config_path.is_symlink()
    assert config_path.resolve() == target_path.resolve()
    persisted = _read_config(target_path)
    assert verify_dashboard_password(
        persisted["dashboard"]["pbkdf2_password"],
        "AstrbotChanged123",
    )


def test_concurrent_cli_conf_set_preserves_both_updates(monkeypatch, tmp_path):
    config_path = _write_config(tmp_path)
    monkeypatch.delenv("ASTRBOT_ROOT", raising=False)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cmd_conf.click, "echo", lambda *_a, **_k: None)

    first_read_entered = threading.Event()
    release_first_read = threading.Event()
    second_read_entered = threading.Event()
    original_read = cmd_conf._read_config_file
    call_count = 0
    call_lock = threading.Lock()

    def synchronized_read(target_path):
        nonlocal call_count
        with call_lock:
            call_count += 1
            call_number = call_count
        if call_number == 1:
            first_read_entered.set()
            assert release_first_read.wait(timeout=5)
        elif call_number == 2:
            second_read_entered.set()
        return original_read(target_path)

    monkeypatch.setattr(cmd_conf, "_read_config_file", synchronized_read)

    errors: list[BaseException] = []

    def run_set(key: str, value: str) -> None:
        try:
            cmd_conf.set_config.callback(key, value)
        except BaseException as exc:
            errors.append(exc)

    thread_one = threading.Thread(target=run_set, args=("log_level", "DEBUG"))
    thread_two = threading.Thread(
        target=run_set, args=("dashboard.username", "cli_concurrent")
    )
    thread_one.start()
    assert first_read_entered.wait(timeout=5), f"worker errors: {errors}"

    thread_two.start()
    assert not second_read_entered.wait(timeout=0.1)

    release_first_read.set()
    thread_one.join(timeout=5)
    thread_two.join(timeout=5)
    assert not thread_one.is_alive()
    assert not thread_two.is_alive()
    assert not errors

    persisted = _read_config(config_path)
    assert persisted["log_level"] == "DEBUG"
    assert persisted["dashboard"]["username"] == "cli_concurrent"
