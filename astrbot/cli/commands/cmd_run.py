from __future__ import annotations

import asyncio
import os
import sys
import traceback
from pathlib import Path
from typing import TYPE_CHECKING

import click
from filelock import FileLock, Timeout

from ..utils import check_astrbot_root, check_dashboard, get_astrbot_root

if TYPE_CHECKING:
    from astrbot.core.config import AstrBotConfig


async def run_astrbot(astrbot_root: Path, config: AstrBotConfig) -> None:
    """Run AstrBot with the configuration loaded under the instance lock.

    Args:
        astrbot_root: Root directory of the current instance.
        config: Startup configuration, including any initial dashboard password.
    """
    from astrbot.core.initial_loader import InitialLoader
    from astrbot.core.log import LogManager
    from astrbot.core.storage import db_helper

    log_broker = LogManager.initialize(config)
    await check_dashboard(astrbot_root / "data")

    core_lifecycle = InitialLoader(db_helper, log_broker, config)

    await core_lifecycle.start()


@click.option("--reload", "-r", is_flag=True, help="Auto-reload plugins")
@click.option("--port", "-p", help="AstrBot Dashboard port", required=False, type=str)
@click.option(
    "--reset-password",
    is_flag=True,
    help="Reset dashboard initial password on startup",
)
@click.command()
def run(reload: bool, port: str | None, reset_password: bool) -> None:
    """Run AstrBot"""
    try:
        os.environ["ASTRBOT_CLI"] = "1"
        astrbot_root = get_astrbot_root()

        if not check_astrbot_root(astrbot_root):
            raise click.ClickException(
                f"{astrbot_root} is not a valid AstrBot root directory. Use 'astrbot init' to initialize",
            )

        os.environ["ASTRBOT_ROOT"] = str(astrbot_root)
        sys.path.insert(0, str(astrbot_root))

        if port:
            os.environ["DASHBOARD_PORT"] = port

        if reload:
            click.echo("Plugin auto-reload enabled")
            os.environ["ASTRBOT_RELOAD"] = "1"

        lock_file = astrbot_root / "astrbot.lock"
        lock = FileLock(lock_file, timeout=5)
        with lock.acquire():
            # Import the core only after selecting the instance root.
            from astrbot.core.config import AstrBotConfig

            config = AstrBotConfig()
            reset_env = os.environ.pop("ASTRBOT_RESET_DASHBOARD_PASSWORD", "")
            if reset_password or reset_env.strip().lower() in {
                "1",
                "true",
                "yes",
                "on",
            }:
                config.reset_dashboard_password()
            asyncio.run(run_astrbot(astrbot_root, config))
    except KeyboardInterrupt:
        click.echo("AstrBot has been shut down.")
    except Timeout:
        raise click.ClickException(
            "Cannot acquire lock file. Please check if another instance is running"
        )
    except Exception as e:
        raise click.ClickException(f"Runtime error: {e}\n{traceback.format_exc()}")
