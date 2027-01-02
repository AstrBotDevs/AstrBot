import argparse
import asyncio
import mimetypes
import os
import sys
from pathlib import Path

# This entry point must report the minimum before importing application code.
if sys.version_info < (3, 12):  # noqa: UP036
    raise SystemExit("Please run this project with Python 3.12 or later.")

from filelock import Timeout  # noqa: E402

import runtime_bootstrap  # noqa: E402

runtime_bootstrap.initialize_runtime_bootstrap()

from astrbot.core import logger  # noqa: E402
from astrbot.core.config import AstrBotConfig  # noqa: E402
from astrbot.core.dashboard_assets import resolve_dashboard_dist  # noqa: E402
from astrbot.core.initial_loader import InitialLoader  # noqa: E402
from astrbot.core.log import LogManager  # noqa: E402
from astrbot.core.storage import db_helper  # noqa: E402
from astrbot.core.updater import AstrBotUpdater  # noqa: E402
from astrbot.core.utils.astrbot_path import (  # noqa: E402
    get_astrbot_config_path,
    get_astrbot_knowledge_base_path,
    get_astrbot_plugin_path,
    get_astrbot_root,
    get_astrbot_site_packages_path,
    get_astrbot_temp_path,
)
from astrbot.core.utils.runtime_env import is_packaged_desktop_runtime  # noqa: E402
from astrbot.utils.instance_lock import instance_lock  # noqa: E402

# 将父目录添加到 sys.path
sys.path.append(Path(__file__).parent.as_posix())

logo_tmpl = r"""
     ___           _______.___________..______      .______     ______   .___________.
    /   \         /       |           ||   _  \     |   _  \   /  __  \  |           |
   /  ^  \       |   (----`---|  |----`|  |_)  |    |  |_)  | |  |  |  | `---|  |----`
  /  /_\  \       \   \       |  |     |      /     |   _  <  |  |  |  |     |  |
 /  _____  \  .----)   |      |  |     |  |\  \----.|  |_)  | |  `--'  |     |  |
/__/     \__\ |_______/       |__|     | _| `._____||______/   \______/      |__|

"""


def check_env() -> None:
    astrbot_root = get_astrbot_root()
    if astrbot_root not in sys.path:
        sys.path.insert(0, astrbot_root)

    site_packages_path = get_astrbot_site_packages_path()
    if not is_packaged_desktop_runtime() and site_packages_path not in sys.path:
        sys.path.append(site_packages_path)

    os.makedirs(get_astrbot_config_path(), exist_ok=True)
    os.makedirs(get_astrbot_plugin_path(), exist_ok=True)
    os.makedirs(get_astrbot_temp_path(), exist_ok=True)
    os.makedirs(get_astrbot_knowledge_base_path(), exist_ok=True)
    os.makedirs(site_packages_path, exist_ok=True)

    # 针对问题 #181 的临时解决方案
    mimetypes.add_type("text/javascript", ".js")
    mimetypes.add_type("text/javascript", ".mjs")
    mimetypes.add_type("application/json", ".json")


async def check_dashboard_files(webui_dir: str | None = None):
    """Resolve and repair dashboard static files for startup.

    Args:
        webui_dir: Optional explicit WebUI directory path from CLI.

    Returns:
        The directory path to serve, or None when no usable WebUI can be prepared.
    """

    # 指定webui目录
    if webui_dir:
        if os.path.exists(webui_dir):
            resolved_dist = resolve_dashboard_dist(webui_dir)
            if resolved_dist is not None:
                logger.info("Using WebUI directory: %s", resolved_dist)
                return str(resolved_dist)
            logger.warning(
                "WebUI directory is incompatible with this desktop-managed core: "
                "%s. Attempting repair.",
                webui_dir,
            )
        else:
            logger.warning("WebUI directory not found: %s. Using default.", webui_dir)

    try:
        prepared_dist = await AstrBotUpdater().ensure_dashboard()
    except Exception as e:
        logger.critical(f"Failed to download dashboard files: {e}.")
        return None

    # The updater only prepares managed or bundled assets. Resolve without an
    # explicit path so the legacy Desktop package exception cannot admit an
    # unversioned data/dist returned after a failed repair.
    resolved_dist = resolve_dashboard_dist()
    if resolved_dist is None:
        logger.critical(
            "Prepared dashboard files are not compatible with the running core: %s.",
            prepared_dist,
        )
        return None
    return str(resolved_dist)


async def main_async(webui_dir_arg: str | None, config: AstrBotConfig) -> None:
    """Start the application with the configuration loaded by the entry point.

    Args:
        webui_dir_arg: Optional WebUI directory supplied on the command line.
        config: Startup configuration, including any initial dashboard password.
    """
    log_broker = LogManager.initialize(config)
    # 检查仪表板文件
    webui_dir = await check_dashboard_files(webui_dir_arg)
    if webui_dir is None:
        logger.warning(
            "Dashboard file validation failed, so WebUI features will be unavailable. "
            "Check the network connection or specify the --webui-dir argument manually."
        )

    # 打印 logo
    logger.info(logo_tmpl)

    core_lifecycle = InitialLoader(db_helper, log_broker, config)
    core_lifecycle.webui_dir = webui_dir
    await core_lifecycle.start()


def main(argv: list[str] | None = None) -> None:
    """Load the host configuration and apply startup options.

    Args:
        argv: Command-line arguments, defaulting to the process arguments.
    """
    parser = argparse.ArgumentParser(description="AstrBot", allow_abbrev=False)
    parser.add_argument(
        "--webui-dir",
        type=str,
        help="Specify the directory path for WebUI static files",
        default=None,
    )
    parser.add_argument(
        "--reset-password",
        action="store_true",
        help=(
            "Reset the dashboard initial password on startup and print it in "
            "startup logs"
        ),
    )
    args = parser.parse_args(argv)
    check_env()
    try:
        with instance_lock(Path(get_astrbot_root()), timeout=5):
            config = AstrBotConfig()
            reset_env = os.environ.pop("ASTRBOT_RESET_DASHBOARD_PASSWORD", "")
            if args.reset_password or reset_env.strip().lower() in {
                "1",
                "true",
                "yes",
                "on",
            }:
                config.reset_dashboard_password()
            asyncio.run(main_async(args.webui_dir, config))
    except Timeout as exc:
        raise SystemExit(
            "AstrBot is already running or this instance is busy."
        ) from exc


if __name__ == "__main__":
    main()
