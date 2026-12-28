from __future__ import annotations

import asyncio
import base64
import json
from collections.abc import AsyncIterator, Mapping
from contextlib import ExitStack
from dataclasses import dataclass, field, fields, is_dataclass
from datetime import datetime
from enum import Enum
from pathlib import Path
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from astrbot_plugin import agents as sdk
from astrbot_plugin.errors import InvalidRequest, NotFound, RateLimited
from astrbot_plugin.events import UMO, MessageType

from astrbot.core.agent import input as core_input
from astrbot.core.agent.events import OutputReady, TurnResult, TurnStatus
from astrbot.core.agent.output import InlineMedia, PathMedia, URLMedia
from astrbot.core.agent.prompt import PromptSection
from astrbot.core.agent.runtime import AgentInput, AgentPermissions, AgentTurn
from astrbot.core.provider.entities import ProviderType
from astrbot.core.provider.provider import Provider

from ..convert import to_umo_string
from .assets import _MAX_ASSET_BYTES

if TYPE_CHECKING:
    from astrbot.core.agent.runtime import AgentSession, InputReceipt, Principal
    from astrbot.core.agent_service import AgentRun
    from astrbot.core.conversation_mgr import ConversationManager
    from astrbot.core.platform.astr_message_event import AstrMessageEvent
    from astrbot.core.star.context import Context

    from .assets import AssetStore
    from .tools import ToolRegisterService

_MAX_AGENTS = 128
_MAX_RUNS = 128
_MAX_STEERING_RECEIPTS = 128
_MAX_DELTAS_PER_BATCH = 64
_MAX_DELTA_CHARS = 512


@dataclass(slots=True)
class _CreatedAgent:
    session: AgentSession
    plugin_id: str
    system_prompt: str
    storage: ConversationManager | None
    files: ExitStack = field(default_factory=ExitStack)
    history_in_sync: bool = True

    async def persist_turn(self, turn: AgentTurn) -> TurnResult:
        """Settle durable history inside the session queue before the next turn.

        Args:
            turn: Admitted execution on the plugin's private session.

        Returns:
            The runtime result after the Host has committed its history.
        """
        if not self.history_in_sync:
            raise RuntimeError(
                "Agent history could not be saved. Close this Agent and create another."
            )
        assert self.storage is not None
        writer = await self.storage.create_event_writer(
            self.session.id, plugin_id=self.plugin_id, link_display=False
        )
        await writer.start_turn(
            {"kind": "plugin", "source_id": self.plugin_id}, event_id=turn.id
        )
        status = TurnStatus.FAILED
        try:
            if self.system_prompt:
                sections = (PromptSection("instructions", self.system_prompt),)
                if change := writer.prompt.change(sections, offset=0):
                    await writer.append(*change)
            result = await turn.execute()
            if result.status == TurnStatus.COMPLETED:
                # The runtime has advanced. Until the journal acknowledges the
                # same state, no queued turn may build on this private history.
                self.history_in_sync = False
                writer.stage_history(await self.session.history(), origin="system")
            status = result.status
        except asyncio.CancelledError:
            status = TurnStatus.CANCELLED
            raise
        finally:
            await writer.finish_turn(status.value)
        self.history_in_sync = True
        return result

    async def close(self) -> None:
        try:
            await self.session.close()
        finally:
            self.files.close()


@dataclass(slots=True)
class _RunState:
    run: AgentRun | AgentTurn
    agent: _CreatedAgent | None = None
    receipts: dict[str, InputReceipt] = field(default_factory=dict)
    media_cache: dict[Any, Any] = field(default_factory=dict)


class AgentSessionService:
    """Expose Core's configured Agent through connection-owned turn handles."""

    capability_id = "agent.run"

    def __init__(
        self,
        context: Context,
        assets: AssetStore,
        sources: Mapping[str, AstrMessageEvent],
        principal: Principal,
        tools: ToolRegisterService,
    ) -> None:
        self._context = context
        self._assets = assets
        self._sources = sources
        self._permissions = AgentPermissions(principal=principal)
        self._plugin_id = principal.id
        self._tools = tools
        self._agents: dict[str, _CreatedAgent] = {}
        self._runs: dict[str, _RunState] = {}
        self._admission = asyncio.Lock()

    async def close(self) -> None:
        """Drop handles and cancel unfinished turns when the Runner disconnects."""
        async with self._admission:
            agents = tuple(self._agents.values())
            self._agents.clear()
            runs = [state.run for state in self._runs.values() if state.agent is None]
            self._runs.clear()
        await asyncio.gather(
            *(agent.close() for agent in agents),
            *(run.cancel() for run in runs if not run.done),
            return_exceptions=True,
        )

    async def _create(self, payload: dict[str, Any]) -> dict[str, str | None]:
        """Create an unselected session, scoped to this installation and connection."""
        provider_id = payload.get("provider_id")
        if provider_id is not None and (
            not isinstance(provider_id, str) or not provider_id.strip()
        ):
            raise InvalidRequest("provider_id must be a nonempty string")
        umo = payload.get("umo")
        if umo is not None and not isinstance(umo, UMO):
            raise InvalidRequest("invalid provider UMO")
        prompt = payload.get("system_prompt", "")
        if not isinstance(prompt, str):
            raise InvalidRequest("system_prompt must be a string")
        persistent = payload.get("persistent", False)
        if type(persistent) is not bool:
            raise InvalidRequest("persistent must be a boolean")
        max_steps = payload.get("max_steps", 30)
        if type(max_steps) is not int or max_steps < 1:
            raise InvalidRequest("max_steps must be a positive integer")
        async with self._admission:
            if len(self._agents) >= _MAX_AGENTS:
                raise RateLimited("too many open SDK agents")
            tools = self._tools.resolve_agent_tools(payload.get("tools"))
            if provider_id is None:
                provider = (
                    await self._context.provider_manager.get_using_provider_async(
                        provider_type=ProviderType.CHAT_COMPLETION,
                        umo=to_umo_string(umo) if umo is not None else None,
                    )
                )
                if not isinstance(provider, Provider):
                    raise InvalidRequest("Chat provider is unavailable")
                provider_id = provider.meta().id
            session = await self._context.agent.open_session(
                runtime="astrbot",
                options={
                    "provider_id": provider_id,
                    "system_prompt": prompt,
                    "tools": tools or [],
                    "max_steps": max_steps,
                },
            )
            storage = self._context.conversation_manager if persistent else None
            if storage is not None:
                try:
                    async with storage.db.write() as uow:
                        await uow.conversation_events.create(
                            cid=session.id, plugin_id=self._plugin_id
                        )
                except BaseException:
                    await session.close()
                    raise
            agent_id = uuid4().hex
            self._agents[agent_id] = _CreatedAgent(
                session, self._plugin_id, prompt, storage
            )
            return {
                "agent_id": agent_id,
                "conversation_id": session.id if persistent else None,
            }

    async def _inputs(
        self, values: Any, files: ExitStack | None = None, *, independent: bool = False
    ) -> list[core_input.InputComponent]:
        """Resolve portable Runner input to validated Core components.

        Args:
            values: Decoded SDK input components in presentation order.
            files: Temporary session file lifetime, or None for durable history.
            independent: Project files as labels without exposing Host paths.

        Returns:
            Core components with public URLs or Host-resolved asset paths.

        Raises:
            InvalidRequest: An input component is absent or unsupported.
        """
        if not isinstance(values, list) or not values:
            raise InvalidRequest("input_message must contain at least one component")
        content = []
        for value in values:
            if isinstance(value, sdk.PlainInput):
                content.append({"type": "plain", "text": value.text})
                continue
            if not isinstance(value, sdk.ImageInput | sdk.FileInput):
                raise InvalidRequest("unknown Agent input component")
            if independent and isinstance(value, sdk.FileInput):
                if isinstance(value.source, sdk.AssetRef):
                    self._assets.validate_reference(value.source)
                    label = value.text or "attachment"
                elif isinstance(value.source, str) and value.source.startswith(
                    ("http://", "https://")
                ):
                    label = value.text or value.source
                else:
                    raise InvalidRequest(
                        "Agent files require an AssetRef or HTTP(S) URL"
                    )
                content.append({"type": "plain", "text": f"[file] {label}"})
                continue
            if independent and value.text:
                content.append({"type": "plain", "text": value.text})
            item = {"type": "image" if isinstance(value, sdk.ImageInput) else "file"}
            if isinstance(value.source, sdk.AssetRef):
                item["path"] = str(
                    await self._assets.resolve_input(
                        value.source, retain=files is None, until_close=files
                    )
                )
            elif isinstance(value.source, str) and value.source.startswith(
                ("http://", "https://")
            ):
                item["url"] = value.source
            else:
                raise InvalidRequest(
                    "Agent attachments require an AssetRef or HTTP(S) URL"
                )
            item["text"] = value.text or ""
            content.append(item)
        return core_input.parse_input_content(content)

    def _to_sdk(self, value: Any, media_cache: dict) -> Any:
        """Project Core values to the SDK DTOs without exposing Host paths.

        Args:
            value: Core event, result, or nested field.
            media_cache: Per-turn asset references shared by replay readers.

        Returns:
            Portable SDK value.
        """
        if isinstance(value, URLMedia):
            return value.url
        if isinstance(value, PathMedia | InlineMedia):
            key = (
                type(value),
                value.path if isinstance(value, PathMedia) else value.data,
            )
            if key not in media_cache:
                if isinstance(value, PathMedia):
                    path = Path(value.path)
                    try:
                        with path.open("rb") as file:
                            data = file.read(_MAX_ASSET_BYTES + 1)
                        asset = self._assets.put(
                            data,
                            filename=path.name,
                            media_type=value.mime_type,
                        )
                    except OSError:
                        asset = None
                else:
                    asset = self._assets.put(
                        base64.b64decode(value.data),
                        filename=None,
                        media_type=value.mime_type,
                    )
                media_cache[key] = asset
            return media_cache[key]
        if isinstance(value, Enum):
            return value.value
        if isinstance(value, (list, tuple)):
            return tuple(self._to_sdk(item, media_cache) for item in value)
        if isinstance(value, (str, int, float, bool, dict, datetime)) or value is None:
            return value
        dto = getattr(sdk, type(value).__name__, None)
        if not is_dataclass(dto):
            raise InvalidRequest(f"unsupported Agent value: {type(value).__name__}")
        result = {
            field.name: self._to_sdk(getattr(value, field.name), media_cache)
            for field in fields(dto)
        }
        if isinstance(value, OutputReady):
            platform, kind, session = value.target_umo.split(":", 2)
            result["target_umo"] = UMO(
                platform,
                {
                    "FriendMessage": MessageType.PRIVATE,
                    "GroupMessage": MessageType.GROUP,
                }.get(kind, MessageType.OTHER),
                session,
            )
        return dto(**result)

    async def _events(
        self, run: AgentRun | AgentTurn, media_cache: dict, *, batch: bool = False
    ) -> AsyncIterator[sdk.RuntimeEvent | list[sdk.RuntimeEvent]]:
        """Stream replayable runtime events to a Runner.

        Args:
            run: The authorized turn handle.
            media_cache: Shared references for media across events and results.
            batch: The reader understands groups of already recorded text deltas.

        Yields:
            Events in Core order. Only completed turns can group short deltas.
        """
        pending: list[sdk.RuntimeEvent] = []
        first = True
        try:
            async for event in run.events():
                item = self._to_sdk(event, media_cache)
                # Only buffer events when the next read cannot wait for a token.
                # Count IDs too so custom runtimes cannot inflate a batch.
                if (
                    batch
                    and not first
                    and isinstance(item.payload, sdk.TextDelta | sdk.ReasoningDelta)
                    and run.done
                    and len(item.payload.text)
                    + len(item.payload.message_id)
                    + len(item.event_id)
                    + len(item.session.runtime)
                    + len(item.session.session_id)
                    + len(item.turn_id or "")
                    <= _MAX_DELTA_CHARS
                ):
                    pending.append(item)
                    if len(pending) == _MAX_DELTAS_PER_BATCH:
                        yield pending
                        pending = []
                    continue
                if pending:
                    yield pending
                    pending = []
                first = False
                yield item
        except Exception:
            # Deliver the successfully converted prefix before reporting an error.
            if pending:
                yield pending
            raise
        if pending:
            yield pending

    async def handle(self, operation: str, payload: dict[str, Any]) -> Any:
        """Dispatch one Agent RPC against handles owned by this Runner.

        Args:
            operation: Requested Agent action.
            payload: Decoded operation inputs.

        Returns:
            A turn identifier, typed result, event stream, or control receipt.

        Raises:
            InvalidRequest: Parameters are invalid.
            NotFound: The handle or operation is unknown.
            RateLimited: Too many retained turns or steering receipts.
        """
        try:
            if operation == "create":
                return await self._create(payload)
            if operation == "close":
                async with self._admission:
                    agent = self._agents.pop(payload.get("agent_id"), None)
                    if agent is None:
                        raise NotFound("unknown Agent")
                    self._runs = {
                        key: state
                        for key, state in self._runs.items()
                        if state.agent is not agent
                    }
                await agent.close()
                return None
            if operation in {
                "run_turn",
                "run_turn_from_event",
                "follow_up",
                "run_created_turn",
            }:
                return await self._submit(operation, payload)
            state = self._runs.get(payload.get("run_id"))
            if state is None:
                raise NotFound("unknown Agent turn")
            run = state.run
            media_cache = state.media_cache
            if operation == "events":
                return self._events(
                    run, media_cache, batch=payload.get("batch_deltas") is True
                )
            if operation == "result":
                return self._to_sdk(await run.result(), media_cache)
            if operation == "session":
                if isinstance(run, AgentTurn):
                    from astrbot.core.agent_service import AgentSessionStatus

                    return self._to_sdk(
                        AgentSessionStatus.from_session(run.session),
                        media_cache,
                    )
                return self._to_sdk(await run.get_session(), media_cache)
            if operation == "cancel":
                await run.cancel()
                return None
            if operation == "steer":
                # Created agents accept queued follow-ups only. Reject before
                # materializing media that would never enter the conversation.
                if isinstance(run, AgentTurn):
                    return None
                receipts = state.receipts
                if len(receipts) >= _MAX_STEERING_RECEIPTS:
                    raise RateLimited("too many steering receipts for this turn")
                content = await self._inputs(payload.get("input_message"))
                receipt = await run.steer(input_message=content)
                if receipt is None:
                    return None
                receipt_id = uuid4().hex
                receipts[receipt_id] = receipt
                return receipt_id
            if operation == "receipt":
                receipt = state.receipts.get(payload.get("receipt_id"))
                if receipt is None:
                    raise NotFound("unknown steering receipt")
                return await receipt
        except (TypeError, ValueError) as exc:
            raise InvalidRequest(str(exc)) from exc
        raise NotFound(f"unknown Agent operation: {operation}")

    async def _configured_turn(
        self,
        operation: str,
        payload: dict[str, Any],
        content: list[core_input.InputComponent],
        delivery: bool | None,
    ) -> AgentRun:
        """Submit a chat turn through the Host's existing admission policy."""
        umo = payload.get("umo")
        if umo is not None and not isinstance(umo, UMO):
            raise ValueError("run_turn requires a valid UMO")
        target = to_umo_string(umo) if umo is not None else None
        metadata = payload.get("metadata")
        if metadata is not None:
            if not isinstance(metadata, dict):
                raise ValueError("Agent metadata must be a JSON object")
            json.dumps(metadata, allow_nan=False)
        source: AstrMessageEvent | None = self._sources.get(
            payload.get("source_event_id")
        )
        if operation == "run_turn_from_event" and source is None:
            raise InvalidRequest("source event is no longer active")
        if (
            source is not None
            and target is not None
            and source.unified_msg_origin != target
        ):
            raise ValueError("source event belongs to another UMO")
        # Only the Host supplies authority. The token identifies
        # the triggering message, never the resource owner.
        return await self._context.agent._run_turn(
            umo=target,
            input_message=content,
            send_to_user=delivery is True,
            source_event=source,
            conversation_id=payload.get("session_id"),
            metadata=metadata,
            permissions=self._permissions,
        )

    async def _submit(self, operation: str, payload: dict[str, Any]) -> str:
        """Admit a new turn or a follow-up without changing the parent session."""
        delivery = payload.get("send_to_user")
        if delivery is not None and type(delivery) is not bool:
            raise ValueError("send_to_user must be a boolean")
        agent = None
        parent = None
        streaming = None
        if operation == "run_created_turn":
            agent = self._agents.get(payload.get("agent_id"))
            if agent is None:
                raise NotFound("unknown Agent")
            streaming = payload.get("streaming", True)
            if type(streaming) is not bool:
                raise InvalidRequest("streaming must be a boolean")
        elif operation == "follow_up":
            parent = self._runs.get(payload.get("run_id"))
            if parent is None:
                raise NotFound("unknown Agent turn")
            agent = parent.agent
            if isinstance(parent.run, AgentTurn):
                streaming = parent.run.input.streaming
        if agent is not None and delivery:
            raise InvalidRequest("independent agents cannot send to a chat")

        # Network reads must not serialize unrelated turns. Transfer ownership of
        # borrowed media only after admission succeeds.
        with ExitStack() as files:
            temporary = agent is not None and agent.storage is None
            content = await self._inputs(
                payload.get("input_message"),
                files if temporary else None,
                independent=agent is not None,
            )
            async with self._admission:
                expired = None
                if len(self._runs) >= _MAX_RUNS:
                    expired = next(
                        (key for key, state in self._runs.items() if state.run.done),
                        None,
                    )
                    if expired is None:
                        raise RateLimited("too many active SDK Agent turns")
                if agent is not None:
                    run = await agent.session.run_turn(
                        AgentInput(
                            permissions=self._permissions,
                            content=content,
                            streaming=streaming,
                        ),
                        dispatch=agent.persist_turn
                        if agent.storage is not None
                        else None,
                    )
                    if temporary and any(
                        isinstance(item, core_input.ImageInput) and item.path
                        for item in content
                    ):
                        agent.files.enter_context(files.pop_all())
                elif parent is not None:
                    assert not isinstance(parent.run, AgentTurn)
                    run = await parent.run.follow_up(
                        input_message=content, send_to_user=delivery
                    )
                else:
                    run = await self._configured_turn(
                        operation, payload, content, delivery
                    )
                if expired is not None:
                    del self._runs[expired]
                self._runs[run.id] = _RunState(run, agent)
                return run.id
