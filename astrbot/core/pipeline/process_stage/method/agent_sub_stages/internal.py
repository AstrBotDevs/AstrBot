"""Route registered AI input to its runtime and present the resulting turn."""

import asyncio
from collections import deque
from collections.abc import AsyncGenerator, AsyncIterator, Iterator
from contextlib import ExitStack, asynccontextmanager, contextmanager
from copy import deepcopy
from functools import partial

from astrbot import logger
from astrbot.core.agent.input import PlainInput
from astrbot.core.agent.runtime import AgentInput, AgentPermissions, TurnStatus
from astrbot.core.agent_input import (
    admit_agent_input,
    prepare_agent_input,
)
from astrbot.core.agent_output import present_turn
from astrbot.core.agent_output_content import chain_from_content
from astrbot.core.llm_error_messages import (
    LLM_ERROR_CODE_EXTRA_KEY,
    LLM_ERROR_MESSAGE_EXTRA_KEY,
)
from astrbot.core.message.components import File, Image, Json, Record, Reply, Video
from astrbot.core.message.message_event_result import (
    MessageChain,
    MessageEventResult,
    ResultContentType,
)
from astrbot.core.persona_error_reply import (
    extract_persona_custom_error_message_from_event,
)
from astrbot.core.pipeline.stage import Stage
from astrbot.core.platform.agent_wakeup_event import AgentWakeupEvent
from astrbot.core.platform.astr_message_event import AstrMessageEvent
from astrbot.core.platform.message_type import MessageType
from astrbot.core.speech_output import stream_speech
from astrbot.core.utils.active_event_registry import active_event_registry
from astrbot.core.utils.plugin_scope import plugin_scope

from ....context import PipelineContext
from ...follow_up import (
    finalize_follow_up_capture,
    prepare_follow_up_capture,
    try_capture_follow_up,
)

# Only inputs holding a group reservation can block subsequent submissions.
GROUP_TYPING_TIMEOUT = 5.0
GROUP_PREPARATION_TIMEOUT = 120.0
GROUP_CANCEL_GRACE = 1.0


@asynccontextmanager
async def _group_deadline(
    admission: ExitStack, seconds: float | None
) -> AsyncIterator[asyncio.Timeout]:
    """Release a stalled reservation even if the operation suppresses cancellation."""
    timeout = asyncio.timeout(seconds)
    deadline = timeout.when()
    if deadline is None:
        async with timeout:
            yield timeout
        return

    owner = asyncio.current_task()
    assert owner is not None
    abandoned = False

    def abandon() -> None:
        nonlocal abandoned
        abandoned = True
        admission.close()
        owner.cancel()

    # Keep plugin work in the event task. Give normal timeout cleanup a chance
    # to finish before revoking the slot and retrying cancellation once.
    timer = asyncio.get_running_loop().call_at(deadline + GROUP_CANCEL_GRACE, abandon)
    try:
        async with timeout:
            yield timeout
    except Exception:
        if not abandoned:
            raise
    finally:
        timer.cancel()
    # Neither a late result nor a late typing error may resume submission.
    if abandoned:
        raise asyncio.CancelledError
    if timeout.expired():
        raise TimeoutError


class InternalAgentSubStage(Stage):
    async def initialize(self, ctx: PipelineContext) -> None:
        """Bind Core's input/output preferences and the application's runtime.

        Args:
            ctx: Pipeline services and this configuration profile.
        """
        self.ctx = ctx
        settings = ctx.astrbot_config["provider_settings"]
        self.streaming_response = settings["streaming_response"]
        self.unsupported_streaming_strategy = settings["unsupported_streaming_strategy"]
        self.show_tool_use = settings.get("show_tool_use_status", True)
        self.show_tool_call_result = settings.get("show_tool_call_result", False)
        self.buffer_intermediate_messages = settings.get(
            "buffer_intermediate_messages", False
        )
        self.show_reasoning = settings.get("display_reasoning_text", False)

        self._group_admissions: dict[str, deque[asyncio.Event]] = {}

    @contextmanager
    def _reserve_group_admission(self, origin: str) -> Iterator[asyncio.Event]:
        """Keep preparation concurrent but submit independent turns in arrival order."""
        queue = self._group_admissions.setdefault(origin, deque())
        ready = asyncio.Event()
        queue.append(ready)
        if len(queue) == 1:
            ready.set()
        try:
            yield ready
        finally:
            # A rejected or cancelled input can leave from any position.
            queue.remove(ready)
            if queue:
                queue[0].set()
            else:
                del self._group_admissions[origin]

    async def process(
        self, event: AstrMessageEvent, provider_wake_prefix: str
    ) -> AsyncGenerator[None, None]:
        """Admit a platform input and consume a runtime-owned execution.

        Args:
            event: Current message or ordinary pipeline wakeup.
            provider_wake_prefix: Core's additional AI trigger prefix.

        Yields:
            Pipeline progress after setting a result for platform delivery.
        """
        admission = ExitStack()
        capture = None
        consumed = activated = typing = False
        turn = None
        is_wakeup = isinstance(event, AgentWakeupEvent)
        emit_output = not (is_wakeup and event.source in ("cron", "background_task"))
        target = event.agent_session if isinstance(event, AgentWakeupEvent) else None
        try:
            agent_config = self.ctx.astrbot_config.get("agent", {})
            runtime_name = (
                target.runtime
                if target is not None
                else agent_config.get("runtime", "astrbot")
            )
            runtime = self.ctx.agent_runtimes.get(runtime_name)
            if runtime is None:
                raise RuntimeError(f"Agent runtime unavailable: {runtime_name}")
            if (
                is_wakeup
                and active_event_registry.get_background_stop_signal(event).is_set()
            ):
                raise asyncio.CancelledError()
            has_input = bool(event.message_str and event.message_str.strip()) or any(
                isinstance(component, (Image, File, Record, Video, Reply))
                for component in event.message_obj.message
            )
            if not has_input and event.get_extra("provider_request") is None:
                return
            # Wakeups queue their own turns, including when they use the selected session.
            active = (
                runtime.active_turn(event.unified_msg_origin) if not is_wakeup else None
            )
            if active is not None:
                selected = await runtime.open_session(
                    event.unified_msg_origin,
                    input=AgentInput(event, AgentPermissions.from_event(event)),
                )
                active = selected.active_turn
            capture = try_capture_follow_up(event, active)
            if capture is not None:
                consumed, activated = await prepare_follow_up_capture(capture)
                if consumed:
                    follow_up = {"target_run_id": capture.target_run_id}
                    if active is not None and event.get_platform_name() == "webchat":
                        target = active.input.event
                        # The WebChat request and agent runtime use different IDs.
                        follow_up["target_run_id"] = str(target.message_obj.message_id)
                        follow_up["_target_turn_id"] = target.get_extra("turn_id")
                    event.set_extra("_follow_up_captured", follow_up)
                    return
            ready = None
            if not is_wakeup and event.get_message_type() == MessageType.GROUP_MESSAGE:
                ready = admission.enter_context(
                    self._reserve_group_admission(event.unified_msg_origin)
                )
            if not is_wakeup:
                try:
                    typing = True
                    async with _group_deadline(
                        admission, GROUP_TYPING_TIMEOUT if ready is not None else None
                    ):
                        await event.send_typing()
                except Exception:
                    logger.warning("send_typing failed", exc_info=True)
            streaming = self.streaming_response
            if event.get_extra("enable_streaming") is not None:
                streaming = bool(event.get_extra("enable_streaming"))
            # Bound each input's own work, never the time spent waiting its turn.
            try:
                async with _group_deadline(
                    admission, GROUP_PREPARATION_TIMEOUT if ready is not None else None
                ) as preparation:
                    input = await prepare_agent_input(
                        self.ctx.plugin_manager.context,
                        event,
                        provider_wake_prefix=provider_wake_prefix,
                        streaming=streaming,
                        content=[PlainInput(text=event.message_str)]
                        if target is not None
                        else None,
                    )
            except TimeoutError as exc:
                if preparation.expired():
                    raise TimeoutError("Group input preparation timed out") from exc
                raise
            if input is None:
                return
            # Waiting hooks may override this event's presentation preference.
            if event.get_extra("enable_streaming") is not None:
                streaming = bool(event.get_extra("enable_streaming"))
            input.streaming = streaming
            show_reasoning = self.show_reasoning
            if event.get_extra("enable_reasoning") is not None:
                show_reasoning = bool(event.get_extra("enable_reasoning"))
            if ready is not None:
                await ready.wait()
            session = await runtime.open_session(
                event.unified_msg_origin,
                input=input,
                session_id=target.session_id if target is not None else None,
                options={"config": deepcopy(agent_config.get("config", {}))}
                if target is None
                else None,
            )
            session.runtime_name = runtime_name
            request = event.get_extra("provider_request")
            with plugin_scope(getattr(request, "_plugin_id", None)):
                turn = await session.run_turn(
                    input,
                    admit=partial(
                        admit_agent_input, self.ctx.plugin_manager.context, input
                    ),
                )
            admission.close()
            active_event_registry.register_agent_stop_callback(event, turn.request_stop)
            stream_to_general = (
                self.unsupported_streaming_strategy == "turn_off"
                and not event.platform_meta.support_streaming_message
            )
            chains = present_turn(
                turn,
                streaming=streaming,
                emit_output=emit_output,
                stream_to_general=stream_to_general,
                show_tool_use=self.show_tool_use,
                show_tool_call_result=self.show_tool_call_result,
                show_reasoning=show_reasoning,
                buffer_intermediate_messages=self.buffer_intermediate_messages,
                context=self.ctx.plugin_manager.context,
            )
            live = event.get_extra("action_type") == "live"
            if live and emit_output:
                provider = (
                    await self.ctx.plugin_manager.context.get_using_tts_provider_async(
                        event.unified_msg_origin
                    )
                )
                chains = stream_speech(chains, provider, event=event)
            if emit_output and (live or streaming and not stream_to_general):
                event.set_result(
                    MessageEventResult()
                    .set_result_content_type(ResultContentType.STREAMING_RESULT)
                    .set_async_stream(chains)
                )
                yield
                result = await turn.result()
                if not live:
                    chain = (
                        MessageChain().message(result.text)
                        if result.text
                        else chain_from_content(result.content)
                    )
                    event.set_result(
                        MessageEventResult(
                            chain=chain.chain,
                            result_content_type=ResultContentType.STREAMING_FINISH,
                        )
                    )
            else:
                async for chain in chains:
                    if chain is None:
                        continue
                    event.set_result(
                        MessageEventResult(
                            chain=chain.chain,
                            type=chain.type,
                            result_content_type=ResultContentType.LLM_RESULT,
                        )
                    )
                    yield
                    event.clear_result()
                result = await turn.result()
            if result.status == TurnStatus.CANCELLED and not event.get_extra(
                "agent_user_aborted"
            ):
                raise asyncio.CancelledError(
                    result.error.message if result.error else ""
                )
            if is_wakeup:
                if result.status == TurnStatus.CANCELLED:
                    raise asyncio.CancelledError()
                if result.status == TurnStatus.FAILED:
                    raise RuntimeError(
                        f"Wakeup agent failed: {result.error.message if result.error else 'unknown error'}"
                    )
        except asyncio.CancelledError:
            if turn is not None:
                await turn.cancel()
            raise
        except Exception as exc:
            admission.close()
            if is_wakeup:
                raise
            logger.exception("Error occurred while processing agent request")
            error = (
                extract_persona_custom_error_message_from_event(event)
                or event.get_extra(LLM_ERROR_MESSAGE_EXTRA_KEY)
                or f"Error occurred while processing agent request: {exc}"
            )
            if event.get_platform_name() == "webchat":
                await event.send(
                    MessageChain(
                        type="chatui_error",
                        chain=[
                            Json(
                                {
                                    "code": event.get_extra(LLM_ERROR_CODE_EXTRA_KEY)
                                    or "agent_error",
                                    "message": str(error),
                                }
                            )
                        ],
                    )
                )
            else:
                await event.send(MessageChain().message(str(error)))
        finally:
            admission.close()
            if turn is not None:
                active_event_registry.unregister_agent_stop_callback(
                    event, turn.request_stop
                )
                if not turn.done:
                    await turn.cancel()
            if typing:
                try:
                    await event.stop_typing()
                except Exception:
                    logger.warning("stop_typing failed", exc_info=True)
            if capture is not None:
                await finalize_follow_up_capture(
                    capture, activated=activated, consumed_marked=consumed
                )
