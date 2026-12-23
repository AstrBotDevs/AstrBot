"""SQLModel mappings for the main application database."""

from .agent_config import AgentConfigRecord
from .attachment import Attachment
from .auth import ApiKey, DashboardTrustedDevice
from .base import TimestampMixin
from .command import CommandConfig, CommandConflict
from .conversation import (
    Conversation,
    ConversationData,
    ConversationEvent,
    ConversationRead,
    ConversationRevision,
    ConversationV2,
    ConversationV3,
)
from .cron import CronJob
from .interactive_view import InteractiveViewActionRecord, InteractiveViewRecord
from .message_history import PlatformMessageHistory
from .persona import Persona, PersonaFolder, Personality
from .preference import Preference
from .project import ChatUIProject, SessionProjectRelation
from .statistics import ChatRequestStat, Platform, PlatformStat, ProviderStat, Stats
from .umo import UmoAlias, UmoSender
from .webchat import PlatformSession, WebChatThread

__all__ = [
    "AgentConfigRecord",
    "ApiKey",
    "Attachment",
    "ChatRequestStat",
    "ChatUIProject",
    "CommandConfig",
    "CommandConflict",
    "Conversation",
    "ConversationData",
    "ConversationEvent",
    "ConversationRead",
    "ConversationRevision",
    "ConversationV2",
    "ConversationV3",
    "CronJob",
    "DashboardTrustedDevice",
    "InteractiveViewActionRecord",
    "InteractiveViewRecord",
    "Persona",
    "PersonaFolder",
    "Personality",
    "Platform",
    "PlatformMessageHistory",
    "PlatformSession",
    "PlatformStat",
    "Preference",
    "ProviderStat",
    "SessionProjectRelation",
    "Stats",
    "TimestampMixin",
    "UmoAlias",
    "UmoSender",
    "WebChatThread",
]
