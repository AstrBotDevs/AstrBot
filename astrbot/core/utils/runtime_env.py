import os
import shutil
import sys


def resolve_env_reference(value: str) -> str | None:
    """Resolve a credential configured as `$NAME` or `${NAME}`.

    Args:
        value: Literal credential or environment variable reference.

    Returns:
        The literal or resolved value, or None when the variable is unset.
    """
    if not value.startswith("$"):
        return value
    name = value[1:]
    if name.startswith("{") and name.endswith("}"):
        name = name[1:-1]
    return os.getenv(name) if name else value


def is_frozen_runtime() -> bool:
    return bool(getattr(sys, "frozen", False))


def is_packaged_desktop_runtime() -> bool:
    return os.environ.get("ASTRBOT_DESKTOP_CLIENT") == "1"


def resolve_windows_shell() -> str:
    """Select the preferred Windows shell for execution and agent instructions.

    Returns:
        PowerShell 7 when on PATH, otherwise Windows PowerShell 5.1.
    """
    return "pwsh.exe" if shutil.which("pwsh") else "powershell.exe"
