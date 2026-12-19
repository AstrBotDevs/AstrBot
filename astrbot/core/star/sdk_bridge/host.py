from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterator, Mapping
from contextlib import aclosing, contextmanager
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from astrbot_sdk.errors import CapabilityDenied

from astrbot.core.config.runtime import MessageConfig, current_message_config

from .convert import SDK_EVENT_EXTRA_KEY
from .services import (
    AgentRunService,
    AgentSessionService,
    AssetTransferService,
    ConversationReadService,
    ConversationWriteService,
    DecisionModelService,
    LLMEmbedService,
    LLMGenerateService,
    MessageSendService,
    PersonaReadService,
    PluginInspectService,
    RenderImageService,
    SessionLocaleService,
    SessionWaitService,
    SpeechSynthesizeService,
    SpeechTranscribeService,
    StorageService,
    dispatch_capability,
)
from .services.llm import RerankService
from .services.llm_request import LLMRequestService
from .services.plugin_service import ServiceCallService
from .services.plugins import PluginReloadService

if TYPE_CHECKING:
    import logging

    from astrbot_sdk.capabilities import CapabilityGrant, CapabilitySet
    from astrbot_sdk.events import MessageEvent
    from astrbot_sdk.file_transfer import TransferDirectory
    from astrbot_sdk.runtime.client import PluginClient

    from astrbot.core.platform.astr_message_event import AstrMessageEvent
    from astrbot.core.star.context import Context

    from .bindings import PluginBindings
    from .services import AssetStore, HostService


@dataclass(slots=True, kw_only=True, eq=False)
class PluginHost:
    """Provide one installation's capability services and invocation scopes.

    The client accessor resolves the current connection after a restart. Source
    tokens, waiters and Agent handles belong only to the Runner that created them.
    """

    plugin_id: str
    module_path: str
    context: Context
    grants: CapabilitySet
    assets: AssetStore
    client: Callable[[], PluginClient]
    logger: logging.Logger
    reload_plugin: Callable[[str], Awaitable[tuple[bool, str | None]]]
    transfer_dir: TransferDirectory = lambda: None
    ready: bool = field(default=False, init=False)
    services: dict[str, HostService] = field(default_factory=dict, init=False)
    plugin_services: ServiceCallService = field(init=False)
    llm_requests: LLMRequestService = field(init=False)
    _sources: dict[str, AstrMessageEvent] = field(default_factory=dict, init=False)
    _message_configs: dict[str, MessageConfig] = field(default_factory=dict, init=False)

    def build_services(self, bindings: PluginBindings) -> None:
        """Wire services before the Runner invokes its startup hooks.

        Args:
            bindings: Registration services bound to this installation.
        """
        self.plugin_services = ServiceCallService(self)
        self.llm_requests = LLMRequestService(self.context, self.assets)
        services: tuple[HostService, ...] = (
            self.plugin_services,
            self.llm_requests,
            StorageService(self.plugin_id),
            MessageSendService(self.context, self.assets, self._sources),
            ConversationReadService(
                self.context, allow_create=self.grants.has("conversation.write")
            ),
            ConversationWriteService(self.context, self.plugin_id, self.assets),
            PersonaReadService(self.context),
            AssetTransferService(self.assets, self._sources, self.transfer_dir),
            PluginInspectService(),
            PluginReloadService(
                self.plugin_id,
                self.grants.get("plugin.reload"),
                self.reload_plugin,
                lambda: self.ready,
            ),
            RerankService(self.context),
            RenderImageService(self.context, self.assets),
            LLMGenerateService(self.context, self.assets, module_path=self.module_path),
            LLMEmbedService(self.context),
            SpeechTranscribeService(self.context, self.assets),
            SpeechSynthesizeService(self.context, self.assets),
            bindings.tools,
            AgentRunService(self.context, self.module_path, self.assets),
            AgentSessionService(self.context, self.assets, self._sources),
            DecisionModelService(self.context),
            SessionLocaleService(self.context),
            SessionWaitService(self.plugin_id, self.client, self.assets, self._sources),
            bindings.web,
        )
        self.services = {service.capability_id: service for service in services}

    def authorize(self, capability_id: str) -> CapabilityGrant:
        """Check an invocation or registration against this installation's policy.

        Args:
            capability_id: Requested capability identifier.

        Returns:
            Grant and scope issued by the Host.

        Raises:
            CapabilityDenied: The installation has no such grant.
        """
        grant = self.grants.get(capability_id)
        if grant is None:
            raise CapabilityDenied(f"{capability_id} was not granted")
        return grant

    async def dispatch(
        self,
        grant: CapabilityGrant,
        operation: str,
        payload: Mapping[str, Any],
    ) -> Any:
        """Route an authorized call to its Host service.

        Args:
            grant: Grant verified by the client for the current connection.
            operation: Operation within the capability namespace.
            payload: Decoded operation input.

        Returns:
            Operation result encoded by the client.
        """
        grant = self.authorize(grant.id)
        # RPC handlers run in a separate task. Restore only a live message's
        # snapshot for session lookups. Core also checks the UMO and manager.
        token = None
        if grant.id in {"persona.read", "session.locale"}:
            source = payload.get("source_token")
            scope = (
                self._message_configs.get(source) if isinstance(source, str) else None
            )
            token = current_message_config.set(scope)
        try:
            media_token = payload.get("media_source_token")
            media_event = (
                self._sources.get(media_token) if isinstance(media_token, str) else None
            )
            if media_token is not None and grant.id != "message.wait":
                payload = dict(payload)
                payload.pop("media_source_token")
            with self.assets.call_scope(media_event):
                if grant.id in {
                    "message.send",
                    "agent.run",
                    "llm.agent",
                    "llm.generate",
                    "speech.transcribe",
                    "conversation.write",
                }:
                    await self.assets.prepare_references(payload)
                result = await dispatch_capability(
                    self.services,
                    grant.id,
                    operation,
                    payload if isinstance(payload, dict) else dict(payload),
                    plugin_id=self.plugin_id,
                    logger=self.logger,
                )
            if grant.id == "llm.generate" and operation == "generate_stream":
                # Providers resolve the request on first iteration, after the
                # dispatch scope above has already returned to the RPC client.
                async def stream():
                    with self.assets.call_scope(media_event):
                        async with aclosing(result):
                            async for chunk in result:
                                yield chunk

                return stream()
            return result
        finally:
            if token is not None:
                current_message_config.reset(token)

    @contextmanager
    def event_scope(
        self,
        event: AstrMessageEvent,
        sdk_event: MessageEvent | None,
    ) -> Iterator[MessageEvent | None]:
        """Bind an invocation-scoped source reference and commit public writes.

        Args:
            event: Host-owned event, including its effective privileges.
            sdk_event: Portable event delivered to the Runner.

        Yields:
            The SDK event, with a temporary source reference if granted.
        """
        token = None
        if sdk_event is not None and (
            self.grants.has("agent.run")
            or self.grants.has("assets.transfer")
            or self.grants.has("message.send")
            or self.grants.has("message.wait")
            or self.grants.has("conversation.write")
            or self.grants.has("llm.generate")
            or self.grants.has("llm.agent")
            or self.grants.has("speech.transcribe")
            or self.grants.has("persona.read")
            or self.grants.has("session.locale")
        ):
            token = uuid4().hex
            self._sources[token] = event
            scope = current_message_config.get()
            if scope is not None and scope.umo == event.unified_msg_origin:
                self._message_configs[token] = scope
            sdk_event = replace(sdk_event, _source_token=token)
        try:
            yield sdk_event
        finally:
            if token is not None:
                self._sources.pop(token, None)
                self._message_configs.pop(token, None)
                self.assets.abort_all_pending(token)
            # Only terminal success frames carry writes. Keep public keys
            # separate from AstrBot's internal event extras.
            if sdk_event is not None and sdk_event._extra_writes:
                event.set_extra(
                    SDK_EVENT_EXTRA_KEY,
                    {
                        **event.get_extra(SDK_EVENT_EXTRA_KEY, {}),
                        **sdk_event._extra_writes,
                    },
                )

    async def clear_runner_state(self) -> None:
        """Revoke connection-owned handles before reconnecting or shutting down."""
        self.ready = False
        self._sources.clear()
        self._message_configs.clear()
        if "llm.observe" in self.services:
            self.llm_requests.clear()
        self.assets.abort_all_pending()
        waits = self.services.get("message.wait")
        if isinstance(waits, SessionWaitService):
            waits.close()
        agent = self.services.get("agent.run")
        if isinstance(agent, AgentSessionService):
            await agent.close()
