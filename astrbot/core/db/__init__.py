"""Public database entry points and legacy plugin imports."""

from astrbot.core.sentinels import NOT_GIVEN

from .chat_usage_writer import ChatUsageWriter
from .database import Database
from .legacy import BaseDatabase
from .models import (
    ApiKey,
    Attachment,
    ChatUIProject,
    CommandConfig,
    CommandConflict,
    ConversationRead,
    ConversationRevision,
    CronJob,
    Persona,
    PersonaFolder,
    PlatformMessageHistory,
    PlatformSession,
    PlatformStat,
    Preference,
    ProviderStat,
    SessionProjectRelation,
    Stats,
    UmoAlias,
    UmoSender,
    WebChatThread,
)
from .uow import UnitOfWork

__all__ = [
    "ApiKey",
    "Attachment",
    "BaseDatabase",
    "ChatUIProject",
    "ChatUsageWriter",
    "CommandConfig",
    "CommandConflict",
    "ConversationRead",
    "ConversationRevision",
    "CronJob",
    "Database",
    "NOT_GIVEN",
    "Persona",
    "PersonaFolder",
    "PlatformMessageHistory",
    "PlatformSession",
    "PlatformStat",
    "Preference",
    "ProviderStat",
    "SessionProjectRelation",
    "Stats",
    "UmoAlias",
    "UmoSender",
    "UnitOfWork",
    "WebChatThread",
]
