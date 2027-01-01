import asyncio
import inspect
from collections.abc import AsyncGenerator, Awaitable, Callable
from typing import TYPE_CHECKING

from astrbot.core import logger
from astrbot.core.agent.runners.coze.coze_agent_runner import CozeAgentRunner
from astrbot.core.agent.runners.dashscope.dashscope_agent_runner import (
    DashscopeAgentRunner,
)
from astrbot.core.agent.runners.deerflow.constants import DEERFLOW_PROVIDER_TYPE
from astrbot.core.agent.runners.deerflow.deerflow_agent_runner import (
    DeerFlowAgentRunner,
)
from astrbot.core.agent.runners.dify.dify_agent_runner import DifyAgentRunner
from astrbot.core.agent_input import matches_provider_wake_prefix
from astrbot.core.astr_agent_runtime.history import ConversationHistoryObserver
from astrbot.core.astr_agent_runtime.hooks import MainAgentHooks
from astrbot.core.astr_agent_runtime.llm_stream import LLMStreamObservers
from astrbot.core.conversation_mgr import ConversationManager
from astrbot.core.message.components import At, Image, Plain, Record
from astrbot.core.message.mention_render import render_mention_body
from astrbot.core.message.message_event_result import (
    MessageChain,
    MessageEventResult,
    ResultContentType,
)
from astrbot.core.persona_error_reply import (
    resolve_persona_custom_error_message,
    set_persona_custom_error_message_on_event,
)

if TYPE_CHECKING:
    from astrbot.core.agent.runners.base import BaseAgentRunner
    from astrbot.core.provider.entities import LLMResponse
from astrbot.core.pipeline.stage import Stage
from astrbot.core.platform.astr_message_event import AstrMessageEvent
from astrbot.core.provider.entities import (
    ProviderRequest,
)
from astrbot.core.star.star_handler import EventType
from astrbot.core.utils.active_event_registry import active_event_registry
from astrbot.core.utils.config_number import coerce_int_config
from astrbot.core.utils.media_utils import describe_media_ref
from astrbot.core.utils.metrics import Metric
from astrbot.core.utils.quoted_message.chain_parser import ReplyChainParser

from .....astr_agent_context import AgentContextWrapper, AstrAgentContext
from ....context import PipelineContext, call_event_hook

THIRD_PARTY_RUNNER_ERROR_EXTRA_KEY = "_third_party_runner_error"
STREAM_CONSUMPTION_CLOSE_TIMEOUT_SEC = 30
RUNNER_NO_RESULT_FALLBACK_MESSAGE = "Agent Runner did not return any result."
RUNNER_NO_FINAL_RESPONSE_LOG = (
    "Agent Runner returned no final response, fallback to streamed error/result chain."
)
RUNNER_NO_RESULT_LOG = "Agent Runner did not return final result."


async def run_third_party_agent(
    runner: "BaseAgentRunner",
    stream_to_general: bool = False,
    custom_error_message: str | None = None,
    *,
    stream_observers: LLMStreamObservers | None = None,
) -> AsyncGenerator[tuple[MessageChain, bool], None]:
    """Forward third-party runner output to the message pipeline.

    Args:
        runner: The initialized third-party runner.
        stream_to_general: Deliver the final reply instead of live chunks.
        custom_error_message: Optional replacement for runner errors.
        stream_observers: Observers shared with the runner's response hooks.

    Yields:
        A message chain and whether it represents an error.
    """
    try:
        async for resp in runner.step_until_done(max_step=128):  # type: ignore[misc]
            if resp.type == "streaming_delta":
                chain = resp.data["chain"]
                if stream_observers is not None and stream_observers.active:
                    text = "".join(
                        c.text for c in chain.chain or () if isinstance(c, Plain)
                    )
                    if text:
                        await stream_observers.publish(
                            text, reasoning=chain.type == "reasoning"
                        )
                if stream_to_general:
                    continue
                yield chain, False
            elif resp.type == "llm_result":
                if stream_to_general:
                    yield resp.data["chain"], False
            elif resp.type == "err":
                yield resp.data["chain"], True
        # Some runners finish without calling the final response hook.
        if stream_observers is not None and stream_observers.active:
            await stream_observers.finish()
    except Exception as e:
        logger.error(f"Third party agent runner error: {e}")
        err_msg = custom_error_message
        if not err_msg:
            err_msg = (
                f"Error occurred during AI execution.\n"
                f"Error Type: {type(e).__name__} (3rd party)\n"
                f"Error Message: {str(e)}"
            )
        yield MessageChain().message(err_msg), True


class _RunnerResultAggregator:
    def __init__(self) -> None:
        self.merged_chain: list = []
        self.has_error = False

    def add_chunk(self, chain: MessageChain, is_error: bool) -> None:
        self.merged_chain.extend(chain.chain or [])
        if is_error:
            self.has_error = True

    def finalize(
        self,
        final_resp: "LLMResponse | None",
    ) -> tuple[list, bool]:
        if not final_resp or not final_resp.result_chain:
            if self.merged_chain:
                logger.warning(RUNNER_NO_FINAL_RESPONSE_LOG)
                return self.merged_chain, self.has_error

            logger.warning(RUNNER_NO_RESULT_LOG)
            fallback_error_chain = MessageChain().message(
                RUNNER_NO_RESULT_FALLBACK_MESSAGE,
            )
            return fallback_error_chain.chain or [], True

        final_chain = final_resp.result_chain.chain or []
        is_runner_error = self.has_error or final_resp.role == "err"
        return final_chain, is_runner_error


def _start_stream_watchdog(
    *,
    timeout_sec: int,
    is_stream_consumed: Callable[[], bool],
    close_runner_once: Callable[[], Awaitable[None]],
) -> asyncio.Task[None]:
    async def _watchdog() -> None:
        try:
            await asyncio.sleep(timeout_sec)
        except asyncio.CancelledError:
            return
        if not is_stream_consumed():
            logger.warning(
                "Third-party runner stream was never consumed in %ss; closing runner to avoid resource leak.",
                timeout_sec,
            )
            try:
                await close_runner_once()
            except Exception:
                logger.warning(
                    "Exception while closing third-party runner from stream watchdog.",
                    exc_info=True,
                )

    return asyncio.create_task(_watchdog())


async def _close_runner_if_supported(runner: "BaseAgentRunner") -> None:
    close_callable = getattr(runner, "close", None)
    if not callable(close_callable):
        return

    try:
        close_result = close_callable()
        if inspect.isawaitable(close_result):
            await close_result
    except Exception as e:
        logger.warning(f"Failed to close third-party runner cleanly: {e}")


class ThirdPartyAgentSubStage(Stage):
    async def initialize(self, ctx: PipelineContext) -> None:
        self.ctx = ctx
        agent_runner = ctx.astrbot_config["agent"]
        self.runner_type = agent_runner["runtime"]
        settings = ctx.astrbot_config["provider_settings"]
        self.streaming_response: bool = settings["streaming_response"]
        self.unsupported_streaming_strategy: str = settings[
            "unsupported_streaming_strategy"
        ]
        self.stream_consumption_close_timeout_sec: int = coerce_int_config(
            settings.get(
                "third_party_stream_consumption_close_timeout_sec",
                STREAM_CONSUMPTION_CLOSE_TIMEOUT_SEC,
            ),
            default=STREAM_CONSUMPTION_CLOSE_TIMEOUT_SEC,
            min_value=1,
            field_name="third_party_stream_consumption_close_timeout_sec",
            source="Third-party runner config",
        )

    async def _resolve_persona_custom_error_message(
        self, event: AstrMessageEvent
    ) -> str | None:
        try:
            return await resolve_persona_custom_error_message(
                event=event,
                persona_manager=self.ctx.plugin_manager.context.persona_manager,
            )
        except Exception as e:
            logger.debug("Failed to resolve persona custom error message: %s", e)
            return None

    async def _handle_streaming_response(
        self,
        *,
        runner: "BaseAgentRunner",
        event: AstrMessageEvent,
        responses: AsyncGenerator[tuple[MessageChain, bool], None],
        close_runner_once: Callable[[], Awaitable[None]],
        mark_stream_consumed: Callable[[], None],
    ) -> AsyncGenerator[None, None]:
        aggregator = _RunnerResultAggregator()

        async def _stream_runner_chain() -> AsyncGenerator[MessageChain, None]:
            try:
                mark_stream_consumed()
                async for chain, is_error in responses:
                    aggregator.add_chunk(chain, is_error)
                    if is_error:
                        event.set_extra(THIRD_PARTY_RUNNER_ERROR_EXTRA_KEY, True)
                    yield chain
            finally:
                # Close the response iterator before settling its owning runner.
                try:
                    await responses.aclose()
                finally:
                    await close_runner_once()

        event.set_result(
            MessageEventResult()
            .set_result_content_type(ResultContentType.STREAMING_RESULT)
            .set_async_stream(_stream_runner_chain()),
        )
        yield

        if runner.done():
            final_chain, is_runner_error = aggregator.finalize(
                runner.get_final_llm_resp()
            )
            event.set_extra(THIRD_PARTY_RUNNER_ERROR_EXTRA_KEY, is_runner_error)
            event.set_result(
                MessageEventResult(
                    chain=final_chain,
                    result_content_type=ResultContentType.STREAMING_FINISH,
                ),
            )

    async def _handle_non_streaming_response(
        self,
        *,
        runner: "BaseAgentRunner",
        event: AstrMessageEvent,
        responses: AsyncGenerator[tuple[MessageChain, bool], None],
    ) -> AsyncGenerator[None, None]:
        aggregator = _RunnerResultAggregator()
        async for chain, is_error in responses:
            aggregator.add_chunk(chain, is_error)
            if is_error:
                event.set_extra(THIRD_PARTY_RUNNER_ERROR_EXTRA_KEY, True)
            yield

        final_chain, is_runner_error = aggregator.finalize(runner.get_final_llm_resp())
        event.set_extra(THIRD_PARTY_RUNNER_ERROR_EXTRA_KEY, is_runner_error)
        result_content_type = (
            ResultContentType.AGENT_RUNNER_ERROR
            if is_runner_error
            else ResultContentType.LLM_RESULT
        )
        event.set_result(
            MessageEventResult(
                chain=final_chain,
                result_content_type=result_content_type,
            ),
        )
        # Second yield keeps scheduler progress consistent after final result update.
        yield

    async def process(
        self, event: AstrMessageEvent, provider_wake_prefix: str
    ) -> AsyncGenerator[None, None]:
        req: ProviderRequest | None = None

        if not matches_provider_wake_prefix(
            event,
            provider_wake_prefix,
        ):
            return

        # make provider request
        req = ProviderRequest()
        req.session_id = event.unified_msg_origin
        req.prompt = event.message_str
        prefix_text = event.message_str
        if event.get_platform_name() == "lark":
            prefix_text = prefix_text.lstrip()
        consumed_provider_prefix = ""
        if provider_wake_prefix and prefix_text.startswith(provider_wake_prefix):
            consumed_provider_prefix = provider_wake_prefix
            req.prompt = prefix_text[len(provider_wake_prefix) :]
        if (
            event.get_platform_name() == "aiocqhttp"
            and (req.prompt or "").strip()
            and event.get_extra("provider_request") is None
        ):
            wake_prefix = str(event.get_extra("_consumed_wake_prefix") or "")
            original = event.message_obj.message_str.strip().removeprefix(wake_prefix)
            self_id = event.get_self_id()
            parts = event.get_messages()
            self_mentions = [
                i
                for i, part in enumerate(parts)
                if isinstance(part, At) and str(part.qq) == self_id
            ]
            if original.strip() == event.message_str and len(self_mentions) > 1:
                before = "".join(
                    part.text
                    for part in parts[: self_mentions[0]]
                    if isinstance(part, Plain)
                )
                through = before + "".join(
                    part.text
                    for part in parts[self_mentions[0] + 1 : self_mentions[-1]]
                    if isinstance(part, Plain)
                )
                prefixes = [wake_prefix, consumed_provider_prefix]
                # Compare text with and without the mention span after removing
                # prefixes from the full leading text, not from that span alone.
                for prefix in prefixes:
                    before = before.lstrip().removeprefix(prefix)
                    through = through.lstrip().removeprefix(prefix)
                if before.strip() != through.strip() and (
                    rendered := render_mention_body(event, prefixes)
                ):
                    req.prompt = rendered[0]
        for comp in event.message_obj.message:
            if isinstance(comp, Image):
                try:
                    image_path = await comp.convert_to_base64()
                except Exception as exc:  # noqa: BLE001
                    logger.warning(
                        "Image attachment is unavailable (%s): %s",
                        type(exc).__name__,
                        describe_media_ref(comp.url or comp.file),
                    )
                    continue
                req.image_urls.append(image_path)
            elif isinstance(comp, Record):
                try:
                    audio_path = await comp.convert_to_file_path()
                except Exception as exc:  # noqa: BLE001
                    logger.warning(
                        "Voice attachment is unavailable (%s).",
                        type(exc).__name__,
                    )
                    continue
                req.audio_urls.append(audio_path)

        if quoted := ReplyChainParser().format_embedded_replies(event):
            prompt = req.prompt or ""
            req.prompt = f"{prompt}\n\n{quoted}" if prompt.strip() else quoted

        empty_prompt = not req.prompt or (
            event.get_platform_name() == "lark" and not req.prompt.strip()
        )
        if empty_prompt and not req.image_urls and not req.audio_urls:
            return

        custom_error_message = await self._resolve_persona_custom_error_message(event)
        set_persona_custom_error_message_on_event(event, custom_error_message)

        event_writer = None
        manager = self.ctx.plugin_manager.context.conversation_manager
        if isinstance(manager, ConversationManager):
            cid = await manager.get_curr_conversation_id(event.unified_msg_origin)
            if not cid:
                cid = await manager.new_conversation(
                    event.unified_msg_origin, event.get_platform_id()
                )
            event_writer = await manager.create_event_writer(
                cid,
                unified_msg_origin=event.unified_msg_origin,
                link_display=event.get_platform_name() == "webchat",
            )

        context_observer = (
            ConversationHistoryObserver(event_writer, req) if event_writer else None
        )

        # call event hook
        if await call_event_hook(
            event, EventType.OnLLMRequestEvent, req, context_observer=context_observer
        ):
            return

        if self.runner_type == "dify":
            runner = DifyAgentRunner[AstrAgentContext]()
        elif self.runner_type == "coze":
            runner = CozeAgentRunner[AstrAgentContext]()
        elif self.runner_type == "dashscope":
            runner = DashscopeAgentRunner[AstrAgentContext]()
        elif self.runner_type == DEERFLOW_PROVIDER_TYPE:
            runner = DeerFlowAgentRunner[AstrAgentContext]()
        else:
            raise ValueError(
                f"Unsupported third party agent runner type: {self.runner_type}",
            )

        astr_agent_ctx = AstrAgentContext(
            context=self.ctx.plugin_manager.context,
            event=event,
        )

        streaming_response = self.streaming_response
        if (enable_streaming := event.get_extra("enable_streaming")) is not None:
            streaming_response = bool(enable_streaming)

        stream_to_general = (
            self.unsupported_streaming_strategy == "turn_off"
            and not event.platform_meta.support_streaming_message
        )
        streaming_used = streaming_response and not stream_to_general
        stream_observers = LLMStreamObservers(event) if streaming_response else None

        runner_closed = False
        stream_consumed = False
        stream_watchdog_task: asyncio.Task[None] | None = None

        async def close_runner_once() -> None:
            nonlocal runner_closed
            if runner_closed:
                return
            runner_closed = True
            try:
                # Successful runs already drained observers before on_llm_response.
                if stream_observers is not None:
                    await stream_observers.finish(cancel=True)
                if event_writer and event_writer.turn_id:
                    final = runner.get_final_llm_resp()
                    status = (
                        "completed" if final and final.role == "assistant" else "failed"
                    )
                    if event.is_stopped() or not runner.done():
                        status = "cancelled"
                    if status == "completed":
                        history = event_writer.get_messages()
                        history.append(await req.assemble_context())
                        if final.completion_text:
                            history.append(
                                {
                                    "role": "assistant",
                                    "content": final.completion_text,
                                }
                            )
                        await event_writer.save_history(history)
                    await event_writer.finish_turn(status)
            finally:
                await _close_runner_if_supported(runner)

        def mark_stream_consumed() -> None:
            nonlocal stream_consumed
            stream_consumed = True
            if stream_watchdog_task and not stream_watchdog_task.done():
                stream_watchdog_task.cancel()

        active_event_registry.register_agent_stop_callback(event, event.stop_event)
        try:
            if active_event_registry.get_background_stop_signal(event).is_set():
                return
            if event_writer:
                turn_id = event.get_extra("turn_id")
                await event_writer.start_turn(
                    {
                        "kind": "im_wake",
                        "umo": event.unified_msg_origin,
                        "runner": self.runner_type,
                        "context_mode": "transcript_only",
                    },
                    event_id=turn_id if isinstance(turn_id, str) else None,
                )
            await runner.reset(
                request=req,
                run_context=AgentContextWrapper(
                    context=astr_agent_ctx,
                    tool_call_timeout=120,
                ),
                agent_hooks=MainAgentHooks(
                    context_observer=context_observer,
                    stream_observers=stream_observers,
                ),
                provider_config=self.ctx.astrbot_config["agent"]["config"],
                streaming=streaming_response,
            )

            responses = run_third_party_agent(
                runner,
                stream_to_general=stream_to_general,
                custom_error_message=custom_error_message,
                stream_observers=stream_observers,
            )
            if streaming_used:
                stream_watchdog_task = _start_stream_watchdog(
                    timeout_sec=self.stream_consumption_close_timeout_sec,
                    is_stream_consumed=lambda: stream_consumed,
                    close_runner_once=close_runner_once,
                )
                async for _ in self._handle_streaming_response(
                    runner=runner,
                    event=event,
                    responses=responses,
                    close_runner_once=close_runner_once,
                    mark_stream_consumed=mark_stream_consumed,
                ):
                    yield
            else:
                async for _ in self._handle_non_streaming_response(
                    runner=runner,
                    event=event,
                    responses=responses,
                ):
                    yield
        finally:
            active_event_registry.unregister_agent_stop_callback(
                event, event.stop_event
            )
            if (
                stream_watchdog_task
                and not stream_watchdog_task.done()
                and (stream_consumed or runner_closed)
            ):
                stream_watchdog_task.cancel()
            if not streaming_used:
                await close_runner_once()

        asyncio.create_task(
            Metric.upload(
                llm_tick=1,
                model_name=self.runner_type,
                provider_type=self.runner_type,
            ),
        )
