import enum

from astrbot.core.config import AstrBotConfig
from astrbot.core.platform.astr_message_event import AstrMessageEvent

from . import HandlerFilter


class PermissionType(enum.Flag):
    """Command permissions; MEMBER also allows administrators."""

    ADMIN = enum.auto()
    MEMBER = enum.auto()
    GROUP_ADMIN = enum.auto()
    SHARED_GROUP_ADMIN = enum.auto()


COMMAND_PERMISSION_TYPES = {
    "admin": PermissionType.ADMIN,
    "member": PermissionType.MEMBER,
    "group_admin": PermissionType.GROUP_ADMIN,
    "shared_group_admin": PermissionType.SHARED_GROUP_ADMIN,
}


class SenderRoleFilter(HandlerFilter):
    """Select a sender role without treating a mismatch as a permission denial."""

    def __init__(self, role: str) -> None:
        self.role = role

    def filter(self, event: AstrMessageEvent, cfg: AstrBotConfig) -> bool:
        return event.role == self.role


class PermissionTypeFilter(HandlerFilter):
    def __init__(
        self, permission_type: PermissionType, raise_error: bool = True
    ) -> None:
        self.permission_type = permission_type
        self.raise_error = raise_error

    def filter(self, event: AstrMessageEvent, cfg: AstrBotConfig) -> bool:
        """Check the sender's permission in the current chat.

        Args:
            event: Incoming command event.
            cfg: Active AstrBot configuration.

        Returns:
            Whether the sender may run the command.
        """
        if self.permission_type == PermissionType.ADMIN or (
            self.permission_type == PermissionType.GROUP_ADMIN and event.get_group_id()
        ):
            return event.is_admin()
        if (
            self.permission_type == PermissionType.SHARED_GROUP_ADMIN
            and event.get_group_id()
        ):
            # The pipeline marks actual isolation, including platform support.
            return event.is_admin() or bool(event.get_extra("_session_isolated", False))
        return True
