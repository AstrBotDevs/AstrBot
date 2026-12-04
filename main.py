import argparse
import asyncio
import mimetypes
import os
import sys
from pathlib import Path

# This entry point must report the minimum before importing application code.
if sys.version_info < (3, 12):  # noqa: UP036
    raise SystemExit("Please run this project with Python 3.12 or later.")

import runtime_bootstrap  # noqa: E402

runtime_bootstrap.initialize_runtime_bootstrap()

DASHBOARD_RESET_PASSWORD_ENV = "ASTRBOT_RESET_DASHBOARD_PASSWORD"


def _apply_startup_env_flags(argv: list[str]) -> None:
    """Apply startup flags that must take effect before core imports.

    Args:
        argv: Command-line arguments excluding the executable name.
    """

    if "-h" in argv or "--help" in argv:
        return

    startup_parser = argparse.ArgumentParser(add_help=False)
    startup_parser.add_argument("--reset-password", action="store_true")
    startup_args, _ = startup_parser.parse_known_args(argv)
    if startup_args.reset_password:
        os.environ[DASHBOARD_RESET_PASSWORD_ENV] = "1"


_apply_startup_env_flags(sys.argv[1:])

from filelock import FileLock, Timeout  # noqa: E402

from astrbot.core import LogBroker, LogManager, db_helper, logger  # noqa: E402
from astrbot.core.dashboard_assets import resolve_dashboard_dist  # noqa: E402
from astrbot.core.initial_loader import InitialLoader  # noqa: E402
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


async def main_async(webui_dir_arg: str | None) -> None:
    """主异步入口"""
    # 检查仪表板文件
    webui_dir = await check_dashboard_files(webui_dir_arg)
    if webui_dir is None:
        logger.warning(
            "Dashboard file validation failed, so WebUI features will be unavailable. "
            "Check the network connection or specify the --webui-dir argument manually."
        )

    db = db_helper

    # 打印 logo
    logger.info(logo_tmpl)

    core_lifecycle = InitialLoader(db, log_broker)
    core_lifecycle.webui_dir = webui_dir
    await core_lifecycle.start()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="AstrBot")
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
    args = parser.parse_args()

    # Enforce one backend per AstrBot root. A port probe cannot do this: hypercorn
    # always sets SO_REUSEADDR (hypercorn/config.py, _create_sockets), and on Windows
    # that lets a second process silently bind an already listening port, so both
    # instances would serve 6199 without any error. The lock file name matches the
    # CLI one (astrbot/cli/commands/cmd_run.py) so both entry points exclude each
    # other. The PID uses a separate file because Windows keeps an exclusive
    # byte-range lock on the lock file itself, so writing into it would fail.
    astrbot_root = Path(get_astrbot_root())
    lock_file = astrbot_root / "astrbot.lock"
    pid_file = astrbot_root / "astrbot.pid"
    # The lock is kept in a module-scope name for the whole process lifetime; if the
    # only reference were dropped, the lock would be released and another instance
    # could start while this one still runs.
    instance_lock = FileLock(lock_file, timeout=0)
    try:
        instance_lock.acquire()
    except Timeout:
        try:
            holder_pid = pid_file.read_text(encoding="utf-8").strip() or "unknown"
        except OSError:
            holder_pid = "unknown"
        logger.error(
            "Another AstrBot instance is already running for this root, so startup "
            "is aborted.\n  root: %s\n  holder pid: %s\n  lock file: %s\n"
            "Stop the running instance first (Windows: taskkill /PID %s /F; "
            "POSIX: kill %s), or start AstrBot with a different ASTRBOT_ROOT.",
            astrbot_root,
            holder_pid,
            lock_file,
            holder_pid,
            holder_pid,
        )
        sys.exit(1)
    except OSError as exc:
        # A read-only root (for example a container started with --read-only) or a
        # lock path owned by another user must fail with a message that names the
        # path, not with an unhandled traceback. Timeout is an OSError subclass, so
        # this branch must stay after the Timeout one.
        logger.error(
            "The AstrBot lock file cannot be created, so startup is aborted.\n"
            "  root: %s\n  lock file: %s\n  error: %r\n"
            "Make the root directory writable, or start AstrBot with a different "
            "ASTRBOT_ROOT.",
            astrbot_root,
            lock_file,
            exc,
        )
        sys.exit(1)
    try:
        # The pid file only feeds the diagnostic message above, so a failure to write
        # it must not keep a single instance from starting.
        pid_file.write_text(str(os.getpid()), encoding="utf-8")
    except OSError as exc:
        logger.warning(
            "Could not record the owner pid in %s: %r. Startup continues.",
            pid_file,
            exc,
        )

    check_env()

    # 启动日志代理
    log_broker = LogBroker()
    LogManager.set_queue_handler(logger, log_broker)

    # 只使用一次 asyncio.run()
    asyncio.run(main_async(args.webui_dir))
