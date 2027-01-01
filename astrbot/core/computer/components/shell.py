"""
Shell component
"""

from typing import Any, Protocol, runtime_checkable


class ShellComponent(Protocol):
    """Shell operations component"""

    async def exec(
        self,
        command: str,
        cwd: str | None = None,
        env: dict[str, str] | None = None,
        timeout: int | None = 300,
        shell: bool = True,
        background: bool = False,
    ) -> dict[str, Any]:
        """Execute shell command"""
        ...


@runtime_checkable
class ShellSessions(Protocol):
    """Caller-scoped management for a shell offering live sessions."""

    async def list_sessions(self, **options: Any) -> dict[str, Any]: ...
    async def poll_session(self, **options: Any) -> dict[str, Any]: ...
    async def write_session(self, **options: Any) -> dict[str, Any]: ...
    async def interrupt_session(self, **options: Any) -> dict[str, Any]: ...
    async def terminate_session(self, **options: Any) -> dict[str, Any]: ...
    async def shutdown_sessions(self, *, invalid_only: bool = False) -> None: ...
