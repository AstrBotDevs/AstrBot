"""Repositories bound to one application database transaction."""

from dataclasses import dataclass
from functools import cached_property

from sqlalchemy.ext.asyncio import AsyncSession

from .repositories.agent_configs import AgentConfigRepository
from .repositories.api_keys import ApiKeyRepository
from .repositories.attachments import AttachmentRepository
from .repositories.commands import CommandRepository
from .repositories.conversation_events import ConversationEventRepository
from .repositories.conversations import ConversationRepository
from .repositories.cron_jobs import CronJobRepository
from .repositories.message_history import MessageHistoryRepository
from .repositories.personas import PersonaRepository
from .repositories.platform_sessions import PlatformSessionRepository
from .repositories.preferences import PreferenceRepository
from .repositories.projects import ProjectRepository
from .repositories.statistics import StatisticsRepository
from .repositories.trusted_devices import TrustedDeviceRepository
from .repositories.umo import UmoRepository
from .repositories.webchat_threads import WebChatThreadRepository


@dataclass
class UnitOfWork:
    """Use one session for all repositories within a read or write scope."""

    _session: AsyncSession

    @cached_property
    def agent_configs(self) -> AgentConfigRepository:
        return AgentConfigRepository(self._session)

    @cached_property
    def conversation_events(self) -> ConversationEventRepository:
        return ConversationEventRepository(self._session)

    @cached_property
    def attachments(self) -> AttachmentRepository:
        return AttachmentRepository(self._session)

    @cached_property
    def api_keys(self) -> ApiKeyRepository:
        return ApiKeyRepository(self._session)

    @cached_property
    def commands(self) -> CommandRepository:
        return CommandRepository(self._session)

    @cached_property
    def conversations(self) -> ConversationRepository:
        return ConversationRepository(self._session, self.conversation_events)

    @cached_property
    def cron_jobs(self) -> CronJobRepository:
        return CronJobRepository(self._session)

    @cached_property
    def message_history(self) -> MessageHistoryRepository:
        return MessageHistoryRepository(self._session)

    @cached_property
    def personas(self) -> PersonaRepository:
        return PersonaRepository(self._session)

    @cached_property
    def platform_sessions(self) -> PlatformSessionRepository:
        return PlatformSessionRepository(self._session)

    @cached_property
    def preferences(self) -> PreferenceRepository:
        return PreferenceRepository(self._session)

    @cached_property
    def projects(self) -> ProjectRepository:
        return ProjectRepository(self._session)

    @cached_property
    def statistics(self) -> StatisticsRepository:
        return StatisticsRepository(self._session)

    @cached_property
    def trusted_devices(self) -> TrustedDeviceRepository:
        return TrustedDeviceRepository(self._session)

    @cached_property
    def umo(self) -> UmoRepository:
        return UmoRepository(self._session)

    @cached_property
    def webchat_threads(self) -> WebChatThreadRepository:
        return WebChatThreadRepository(self._session)
