import json
import os
import secrets
import stat
import tempfile
import zoneinfo
from collections.abc import Callable
from pathlib import Path
from typing import Any

import click

from ..utils import check_astrbot_root, get_astrbot_root


def _validate_log_level(value: str) -> str:
    """Validate log level"""
    value = value.upper()
    if value not in ["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]:
        raise click.ClickException(
            "Log level must be one of DEBUG/INFO/WARNING/ERROR/CRITICAL",
        )
    return value


def _validate_dashboard_port(value: str) -> int:
    """Validate Dashboard port"""
    try:
        port = int(value)
        if port < 1 or port > 65535:
            raise click.ClickException("Port must be in range 1-65535")
        return port
    except ValueError:
        raise click.ClickException("Port must be a number")


def _validate_dashboard_username(value: str) -> str:
    """Validate Dashboard username"""
    if not value:
        raise click.ClickException("Username cannot be empty")
    return value


def _validate_dashboard_password(value: str) -> str:
    """Validate Dashboard password"""
    from astrbot.core.utils.auth_password import validate_dashboard_password

    try:
        validate_dashboard_password(value)
    except ValueError as e:
        raise click.ClickException(str(e))
    return value


def _validate_timezone(value: str) -> str:
    """Validate timezone"""
    try:
        zoneinfo.ZoneInfo(value)
    except Exception:
        raise click.ClickException(
            f"Invalid timezone: {value}. Please use a valid IANA timezone name"
        )
    return value


def _validate_callback_api_base(value: str) -> str:
    """Validate callback API base URL"""
    if not value.startswith("http://") and not value.startswith("https://"):
        raise click.ClickException(
            "Callback API base must start with http:// or https://"
        )
    return value


# Configuration items settable via CLI, mapping config keys to validator functions
CONFIG_VALIDATORS: dict[str, Callable[[str], Any]] = {
    "timezone": _validate_timezone,
    "log_level": _validate_log_level,
    "dashboard.port": _validate_dashboard_port,
    "dashboard.username": _validate_dashboard_username,
    "dashboard.password": _validate_dashboard_password,
    "callback_api_base": _validate_callback_api_base,
}


def _resolve_cli_config_path() -> Path:
    """Validate AstrBot root and return the CLI config path."""
    root = get_astrbot_root()
    if not check_astrbot_root(root):
        raise click.ClickException(
            f"{root} is not a valid AstrBot root directory. Use 'astrbot init' to initialize",
        )
    return root / "data" / "cmd_config.json"


def _read_config_file(target_path: Path) -> dict[str, Any]:
    """Read or initialize the config file at target_path."""
    if not target_path.exists():
        from astrbot.core.config.default import DEFAULT_CONFIG

        _write_config_unlocked(DEFAULT_CONFIG, target_path)

    try:
        return json.loads(target_path.read_text(encoding="utf-8-sig"))
    except (json.JSONDecodeError, RecursionError) as e:
        raise click.ClickException(f"Failed to parse config file: {e!s}")


def _write_config_unlocked(config: dict[str, Any], target_path: Path) -> None:
    """Atomically write config to target_path while preserving POSIX file mode."""
    target_path.parent.mkdir(parents=True, exist_ok=True)
    existing_mode: int | None = None
    if os.name != "nt":
        try:
            existing_mode = stat.S_IMODE(target_path.stat().st_mode)
        except FileNotFoundError:
            existing_mode = None

    if existing_mode is None and os.name != "nt":
        while True:
            candidate = (
                target_path.parent / f".{target_path.name}.{secrets.token_hex(8)}.tmp"
            )
            try:
                fd = os.open(candidate, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o666)
                temp_path = candidate
                break
            except FileExistsError:
                continue
    else:
        fd, temp_name = tempfile.mkstemp(
            dir=target_path.parent,
            prefix=f".{target_path.name}.",
            suffix=".tmp",
        )
        temp_path = Path(temp_name)

    committed = False
    try:
        with os.fdopen(fd, "w", encoding="utf-8-sig") as f:
            json.dump(config, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        if existing_mode is not None:
            temp_path.chmod(existing_mode)
        os.replace(temp_path, target_path)
        committed = True
    finally:
        if not committed:
            temp_path.unlink(missing_ok=True)


def _update_config[T](mutator: Callable[[dict[str, Any]], T]) -> T:
    """Run a read-modify-write mutation under the shared config file lock."""
    from filelock import Timeout

    from astrbot.core.config.astrbot_config import config_file_lock

    try:
        with config_file_lock(_resolve_cli_config_path()) as target_path:
            config = _read_config_file(target_path)
            result = mutator(config)
            _write_config_unlocked(config, target_path)
            return result
    except Timeout:
        raise click.ClickException(
            "Cannot acquire config lock file. Please retry after other config writes finish."
        )


def _load_config() -> dict[str, Any]:
    """Load or initialize config file"""
    config_path = _resolve_cli_config_path()
    if not config_path.exists():
        from filelock import Timeout

        from astrbot.core.config.astrbot_config import config_file_lock

        try:
            with config_file_lock(config_path) as target_path:
                return _read_config_file(target_path)
        except Timeout:
            raise click.ClickException(
                "Cannot acquire config lock file. Please retry after other config writes finish."
            )
    return _read_config_file(config_path)


def _save_config(config: dict[str, Any]) -> None:
    """Save config file atomically under the shared config file lock."""
    from filelock import Timeout

    from astrbot.core.config.astrbot_config import config_file_lock

    try:
        with config_file_lock(_resolve_cli_config_path()) as target_path:
            _write_config_unlocked(config, target_path)
    except Timeout:
        raise click.ClickException(
            "Cannot acquire config lock file. Please retry after other config writes finish."
        )


def _set_nested_item(obj: dict[str, Any], path: str, value: Any) -> None:
    """Set a value in a nested dictionary"""
    parts = path.split(".")
    for part in parts[:-1]:
        if part not in obj:
            obj[part] = {}
        elif not isinstance(obj[part], dict):
            raise click.ClickException(
                f"Config path conflict: {'.'.join(parts[: parts.index(part) + 1])} is not a dict",
            )
        obj = obj[part]
    obj[parts[-1]] = value


def _get_nested_item(obj: dict[str, Any], path: str) -> Any:
    """Get a value from a nested dictionary"""
    parts = path.split(".")
    for part in parts:
        obj = obj[part]
    return obj


def _set_dashboard_password(config: dict[str, Any], raw_password: str) -> None:
    """Set dashboard password hashes and clear password migration flags."""
    from astrbot.core.utils.auth_password import (
        hash_dashboard_password,
        hash_md5_dashboard_password,
    )

    _set_nested_item(
        config,
        "dashboard.pbkdf2_password",
        hash_dashboard_password(raw_password),
    )
    _set_nested_item(
        config,
        "dashboard.password",
        hash_md5_dashboard_password(raw_password),
    )
    _set_nested_item(config, "dashboard.password_storage_upgraded", True)
    _set_nested_item(config, "dashboard.password_change_required", False)


@click.group(name="conf")
def conf() -> None:
    """Configuration management commands

    Supported config keys:

    - timezone: Timezone setting (e.g. Asia/Shanghai)

    - log_level: Log level (DEBUG/INFO/WARNING/ERROR/CRITICAL)

    - dashboard.port: Dashboard port

    - dashboard.username: Dashboard username

    - dashboard.password: Dashboard password

    - callback_api_base: Callback API base URL
    """


@conf.command(name="set")
@click.argument("key")
@click.argument("value")
def set_config(key: str, value: str) -> None:
    """Set the value of a config item"""
    if key not in CONFIG_VALIDATORS:
        raise click.ClickException(f"Unsupported config key: {key}")

    validated_value = CONFIG_VALIDATORS[key](value)

    try:

        def _apply(config: dict[str, Any]) -> Any:
            old_val = _get_nested_item(config, key)
            if key == "dashboard.password":
                _set_dashboard_password(config, validated_value)
            else:
                _set_nested_item(config, key, validated_value)
            return old_val

        old_value = _update_config(_apply)

        click.echo(f"Config updated: {key}")
        if key == "dashboard.password":
            click.echo("  Old value: ********")
            click.echo("  New value: ********")
        else:
            click.echo(f"  Old value: {old_value}")
            click.echo(f"  New value: {validated_value}")

    except click.ClickException:
        raise
    except KeyError:
        raise click.ClickException(f"Unknown config key: {key}")
    except Exception as e:
        raise click.UsageError(f"Failed to set config: {e!s}")


@conf.command(name="get")
@click.argument("key", required=False)
def get_config(key: str | None = None) -> None:
    """Get the value of a config item. If no key is provided, show all configurable items"""
    config = _load_config()

    if key:
        if key not in CONFIG_VALIDATORS:
            raise click.ClickException(f"Unsupported config key: {key}")

        try:
            value = _get_nested_item(config, key)
            if key == "dashboard.password":
                value = "********"
            click.echo(f"{key}: {value}")
        except KeyError:
            raise click.ClickException(f"Unknown config key: {key}")
        except Exception as e:
            raise click.UsageError(f"Failed to get config: {e!s}")
    else:
        click.echo("Current config:")
        for key in CONFIG_VALIDATORS:
            try:
                value = (
                    "********"
                    if key == "dashboard.password"
                    else _get_nested_item(config, key)
                )
                click.echo(f"  {key}: {value}")
            except (KeyError, TypeError):
                pass
