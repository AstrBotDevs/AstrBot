from astrbot.api import star
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.core.star.filter.command import GreedyStr

from .commands import (
    AdminCommands,
    ContextCommands,
    ConversationCommands,
    HelpCommand,
    NameCommand,
    ProviderCommands,
    SandboxCommand,
    SetUnsetCommands,
    SIDCommand,
)


class Main(star.Star):
    def __init__(self, context: star.Context) -> None:
        self.context = context

        self.admin_c = AdminCommands(self.context)
        self.context_c = ContextCommands(self.context)
        self.conversation_c = ConversationCommands(self.context)
        self.help_c = HelpCommand(self.context)
        self.name_c = NameCommand(self.context)
        self.provider_c = ProviderCommands(self.context)
        self.sandbox_c = SandboxCommand(self.context)
        self.setunset_c = SetUnsetCommands(self.context)
        self.sid_c = SIDCommand(self.context)

    @filter.command("help")
    async def help(self, event: AstrMessageEvent) -> None:
        """Show help message"""
        await self.help_c.help(event)

    @filter.command("sid")
    async def sid(self, event: AstrMessageEvent) -> None:
        """Get session ID and other related information"""
        await self.sid_c.sid(event)

    @filter.permission_type(filter.PermissionType.ADMIN)
    @filter.command("name")
    async def name(self, event: AstrMessageEvent, alias: GreedyStr) -> None:
        """Set display name for current UMO"""
        await self.name_c.name(event, alias)

    @filter.command("reset")
    @filter.permission_type(filter.PermissionType.SHARED_GROUP_ADMIN)
    async def reset(self, message: AstrMessageEvent) -> None:
        """Clear the context of the current conversation."""
        await self.conversation_c.reset(message)

    @filter.command("stop")
    async def stop(self, message: AstrMessageEvent) -> None:
        """Stop agent execution"""
        await self.conversation_c.stop(message)

    @filter.command("new")
    @filter.permission_type(filter.PermissionType.SHARED_GROUP_ADMIN)
    async def new_conv(self, message: AstrMessageEvent) -> None:
        """Create a new conversation."""
        await self.conversation_c.new_conv(message)

    @filter.command("context")
    async def context_usage(self, message: AstrMessageEvent) -> None:
        """Show current context occupancy and the automatic compression threshold."""
        await self.context_c.run(message)

    @filter.command("compact")
    @filter.permission_type(filter.PermissionType.SHARED_GROUP_ADMIN)
    async def compact(self, message: AstrMessageEvent, focus: GreedyStr) -> None:
        """Summarize older messages in the current conversation."""
        await self.context_c.run(message, compact=True, focus=focus)

    @filter.command("stats")
    async def stats(self, message: AstrMessageEvent) -> None:
        """Show token usage statistics for the current conversation"""
        await self.conversation_c.stats(message)

    @filter.permission_type(filter.PermissionType.ADMIN)
    @filter.command("provider")
    async def provider(
        self,
        event: AstrMessageEvent,
        idx: str | int | None = None,
        idx2: int | None = None,
    ) -> None:
        """View or switch LLM Provider"""
        await self.provider_c.provider(event, idx, idx2)

    @filter.permission_type(filter.PermissionType.ADMIN)
    @filter.command("dashboard_update")
    async def update_dashboard(self, event: AstrMessageEvent) -> None:
        """Update AstrBot WebUI"""
        await self.admin_c.update_dashboard(event)

    @filter.command("set")
    async def set_variable(self, event: AstrMessageEvent, key: str, value: str) -> None:
        """Set session variable"""
        await self.setunset_c.set_variable(event, key, value)

    @filter.command("unset")
    async def unset_variable(self, event: AstrMessageEvent, key: str) -> None:
        """Unset session variable"""
        await self.setunset_c.unset_variable(event, key)

    @filter.command("sandbox")
    async def sandbox(self, event: AstrMessageEvent, action: GreedyStr) -> None:
        """Inspect or reset the current session's sandbox workspace"""
        await self.sandbox_c.sandbox(event, action)
