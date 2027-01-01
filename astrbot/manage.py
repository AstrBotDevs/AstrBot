"""Local, instance-scoped administration for hosts embedding AstrBot Core."""

import asyncio
import copy
import json
import os
import sys
import tempfile
import warnings
from getpass import GetPassWarning
from pathlib import Path

import click
from filelock import Timeout

from astrbot.utils.instance_lock import instance_lock


class _InvalidInstance(click.ClickException):
    exit_code = 3


class _InstanceBusy(click.ClickException):
    exit_code = 4


class _StorageError(click.ClickException):
    exit_code = 5


def _check_unchanged(path: Path, original: bytes | None) -> None:
    if path.is_symlink() or (path.read_bytes() if path.exists() else None) != original:
        raise _InstanceBusy("Configuration changed during recovery. Try again.")


async def _apply_password(config: dict, data_dir: Path, new_password: str) -> None:
    # Import Core only after the CLI has selected and locked the instance.
    from sqlalchemy.exc import SQLAlchemyError

    from astrbot.core.db.sqlite import SQLiteDatabase
    from astrbot.core.utils.astrbot_path import get_astrbot_db_path
    from astrbot.core.utils.totp import is_totp_enabled
    from astrbot.dashboard.password_state import change_dashboard_password

    db_path = Path(get_astrbot_db_path(data_dir=data_dir))
    revoke = is_totp_enabled(config)
    if revoke and (db_path.is_symlink() or not db_path.is_file()):
        raise _StorageError("Expected a local trusted-device database file.")
    db = SQLiteDatabase(db_path=str(db_path))
    try:
        await change_dashboard_password(config, new_password, db)
    except ValueError as exc:
        raise click.ClickException(str(exc)) from exc
    except SQLAlchemyError as exc:
        raise _StorageError("Could not revoke trusted devices.") from exc
    finally:
        if revoke:
            await db.engine.dispose()


def update_password(
    root: Path,
    *,
    username: str | None = None,
    new_password: str | None = None,
    legacy: bool = False,
) -> None:
    """Change credentials under the same lock used by Core startup.

    Args:
        root: Selected instance root.
        username: Optional new dashboard username.
        new_password: Value from the legacy conf command, otherwise prompt.
        legacy: Allow first setup in an initialized Python CLI workspace.
    """
    if username is not None:
        username = username.strip()
        if not username:
            raise click.ClickException("Username cannot be empty")
        if not legacy and len(username) < 3:
            raise click.ClickException("Username must be at least 3 characters long.")

    data_dir = root / "data"
    path = data_dir / "cmd_config.json"
    if not legacy and not path.is_file():
        raise _InvalidInstance(f"No dashboard configuration at {path}.")
    try:
        with instance_lock(root, timeout=0):
            # Reading AstrBotConfig can migrate or create a password before
            # confirmation. Preserve the original document until success.
            if path.is_symlink():
                raise _InvalidInstance("Cannot replace a symlinked configuration file.")
            original = path.read_bytes() if path.is_file() else None
            if original is not None:
                config = json.loads(original.decode("utf-8-sig"))
            elif legacy and not path.exists():
                from astrbot.core.config.default import DEFAULT_CONFIG

                config = copy.deepcopy(DEFAULT_CONFIG)
            else:
                raise _InvalidInstance(f"No dashboard configuration at {path}.")
            if not isinstance(config, dict) or not isinstance(
                config.get("dashboard"), dict
            ):
                raise _InvalidInstance("Invalid dashboard configuration.")

            if not legacy:
                if not sys.stdin.isatty():
                    raise click.UsageError("Password recovery requires a terminal.")
                click.echo(f"Changing the WebUI password for {root}", err=True)
            if new_password is None:
                with warnings.catch_warnings():
                    warnings.simplefilter("error", GetPassWarning)
                    new_password = click.prompt(
                        "New dashboard password",
                        hide_input=True,
                        confirmation_prompt=True,
                    )
            # Other editors may not honor the instance lock while we prompt.
            _check_unchanged(path, original)
            # Only replace the original after a complete, durable write.
            with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8-sig", dir=data_dir, delete_on_close=False
            ) as tmp:
                if original is not None and os.name == "posix":
                    # A local administrator may be recovering a service account.
                    source = path.stat()
                    target = os.fstat(tmp.fileno())
                    if (source.st_uid, source.st_gid) != (target.st_uid, target.st_gid):
                        os.fchown(tmp.fileno(), source.st_uid, source.st_gid)
                    os.fchmod(tmp.fileno(), source.st_mode & 0o777)
                asyncio.run(_apply_password(config, data_dir, new_password))
                if username is not None:
                    config["dashboard"]["username"] = username
                json.dump(config, tmp, ensure_ascii=False, indent=2)
                tmp.flush()
                os.fsync(tmp.fileno())
                tmp.close()
                _check_unchanged(path, original)
                os.replace(tmp.name, path)
    except Timeout as exc:
        raise _InstanceBusy(
            "Instance is busy. Stop AstrBot before changing the password."
        ) from exc
    except GetPassWarning as exc:
        raise click.ClickException(
            "Cannot hide password input on this terminal."
        ) from exc
    except (json.JSONDecodeError, UnicodeError) as exc:
        raise _InvalidInstance("Invalid dashboard configuration.") from exc
    except OSError as exc:
        raise _StorageError(
            "Could not access the instance or save its configuration."
        ) from exc


@click.group()
def cli() -> None:
    """Manage an existing AstrBot instance locally."""


@cli.command()
def capabilities() -> None:
    """Print the local management protocol version and supported commands."""
    click.echo(json.dumps({"protocol_version": 1, "commands": ["password"]}))


@cli.command()
@click.option(
    "--root",
    type=click.Path(path_type=Path, file_okay=False, resolve_path=True),
    help="Core root containing data/ (defaults to the runtime's AstrBot root).",
)
@click.option("--username", help="Update the WebUI username at the same time.")
def password(root: Path | None, username: str | None) -> None:
    """Set the WebUI password of a stopped instance using a local terminal."""
    from astrbot.core.utils.astrbot_path import get_astrbot_root

    update_password(root or Path(get_astrbot_root()), username=username)
    click.echo("Dashboard password updated.")


if __name__ == "__main__":
    cli()
