from astrbot import __version__ as _ASTRBOT_VERSION
from astrbot.core.utils.astrbot_path import (
    get_astrbot_data_path,
    get_astrbot_plugin_data_path,
)
from astrbot.core.utils.session_waiter import (
    SessionController,
    SessionFilter,
    SessionWaiter,
    session_waiter,
)


def get_astrbot_version() -> str:
    """Return the running AstrBot core version for plugins.

    Returns:
        A PEP 440 version string such as ``4.30.4`` or ``4.30.0-beta.1``,
        without a leading ``v``.
    """
    return _ASTRBOT_VERSION


__all__ = [
    "SessionController",
    "SessionFilter",
    "SessionWaiter",
    "get_astrbot_data_path",
    "get_astrbot_plugin_data_path",
    "get_astrbot_version",
    "session_waiter",
]
