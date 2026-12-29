"""Inspect or compact the selected native conversation."""

import asyncio
from contextlib import AsyncExitStack
from time import monotonic

from sqlalchemy.exc import SQLAlchemyError

from astrbot.api import star
from astrbot.api.event import AstrMessageEvent
from astrbot.core import logger
from astrbot.core.agent.context.compressor import (
    COMPRESSION_NOTICE_DELAY,
    LLMSummaryCompressor,
    SummaryIncompleteError,
    SummaryTruncatedError,
)
from astrbot.core.agent.context.token_counter import EstimateTokenCounter
from astrbot.core.agent.message import dump_messages, load_messages
from astrbot.core.agent.response import AgentResponse
from astrbot.core.agent_chat import chat_execution_context
from astrbot.core.agent_output import send_compression_status
from astrbot.core.astr_agent_runtime.main_agent import providers
from astrbot.core.config.agent_runner import resolve_context_compression_config
from astrbot.core.db.conversation import ConversationConflictError
from astrbot.core.provider.entities import ProviderRequest
from astrbot.core.utils.active_event_registry import active_event_registry
from astrbot.core.utils.session_lock import session_lock_manager

from ..i18n import translate


def _format_usage(locale: str, model: str, used: int, limit: int) -> str:
    if not limit:
        return translate("context_unlimited", locale, model=model, used=used)
    threshold = limit * LLMSummaryCompressor.DEFAULT_THRESHOLD_PERCENT // 100
    filled = min(16, round(16 * used / limit))
    return translate(
        "context_usage",
        locale,
        model=model,
        used=used,
        limit=limit,
        percent=used / limit,
        bar="█" * filled + "░" * (16 - filled),
        threshold=threshold,
        remaining=max(0, threshold - used),
    )


class ContextCommands:
    def __init__(self, context: star.Context) -> None:
        self.context = context

    async def run(
        self, event: AstrMessageEvent, *, compact: bool = False, focus: str = ""
    ) -> None:
        """Read the last committed context or summarize it under the chat lock.

        Args:
            event: Command and its session identity.
            compact: Only the permission-checked /compact handler enables writes.
            focus: Optional details to retain in this summary only.
        """
        umo = event.unified_msg_origin
        locale = await self.context.get_locale(umo)
        config = self.context.get_config(umo=umo)
        if config["agent"]["runtime"] != "astrbot":
            event.set_result(translate("context_native_only", locale))
            return
        if compact and not config.get("provider_settings", {}).get("enable", True):
            event.set_result(translate("context_no_model", locale))
            return

        async with AsyncExitStack() as stack:
            if compact:
                try:
                    async with asyncio.timeout(0.2):
                        await stack.enter_async_context(
                            session_lock_manager.acquire_lock(umo)
                        )
                except TimeoutError:
                    event.set_result(translate("context_busy", locale))
                    return
            try:
                text = await self._execute(event, locale, config, compact, focus)
            except SummaryTruncatedError:
                text = translate("compact_truncated", locale)
            except SummaryIncompleteError:
                text = translate("compact_incomplete", locale)
            except (ValueError, RuntimeError, SQLAlchemyError) as exc:
                # The summary request can also encounter a conflict while recording usage.
                if isinstance(exc, ConversationConflictError) or isinstance(
                    exc.__cause__, ConversationConflictError
                ):
                    text = translate("context_changed", locale)
                else:
                    logger.exception("Failed to process conversation context")
                    text = translate("context_failed", locale)
        if text is None:
            event.stop_event()
        else:
            event.set_result(text)

    async def _execute(
        self,
        event: AstrMessageEvent,
        locale: str,
        config: dict,
        compact: bool,
        focus: str,
    ) -> str | None:
        umo = event.unified_msg_origin
        manager = self.context.conversation_manager
        cid = await manager.get_curr_conversation_id(umo)
        loaded = (
            await manager.db.conversation_store.read_for_execution(cid) if cid else None
        )
        if not loaded or loaded[0].user_id != umo:
            return translate("no_conversation", locale)
        conversation, snapshot = loaded
        provider = await providers.select_chat_provider(event, self.context)
        if not provider:
            return translate("context_no_model", locale)

        compression = resolve_context_compression_config(
            config["agent"].get("config", {}).get("compression", {})
        )
        counter = EstimateTokenCounter()
        if not compact:
            used = 0
            if conversation.content:
                used = conversation.token_usage or counter.count_tokens(
                    load_messages(conversation.content)
                )
            model = event.get_extra("selected_model") or provider.get_model()
            limit = providers.resolve_context_limit(
                provider, compression["fallback_max_context_tokens"], model
            )
            return _format_usage(locale, model, used, limit)

        messages = load_messages(conversation.content or [])
        before = counter.count_tokens(messages)
        if not before:
            return translate("compact_empty", locale)
        summary_provider, summary_model = providers.resolve_compression_provider(
            self.context,
            provider,
            compression["llm_compress_provider_id"],
            event.get_extra("selected_model"),
        )
        providers.validate_request_provider(summary_provider, ProviderRequest())
        writer = await manager.create_event_writer(
            cid, unified_msg_origin=umo, snapshot=snapshot
        )

        async def record_summary(response: AgentResponse) -> None:
            # A cancelled manual request has no summary to persist. Its provider
            # already queues usage independently, even while SQLite is busy.
            if response.data.get("status") != "cancelled":
                await writer.consume(response)

        keep_recent_ratio = compression["llm_compress_keep_recent_ratio"]
        focus = focus.strip()
        option, _, rest = focus.partition(" ")
        if option == "--all":
            keep_recent_ratio = 0.0
            focus = rest.lstrip()

        compressor = LLMSummaryCompressor(
            summary_provider,
            model=summary_model,
            keep_recent_ratio=keep_recent_ratio,
            instruction_text=compression["llm_compress_instruction"],
            request_event_emitter=record_summary,
        )
        if focus:
            compressor.instruction_text += (
                f"\nAdditional focus for this summary: {focus}"
            )

        def end_cancellation() -> None:
            # Once the write transaction starts, report its actual outcome.
            active_event_registry.unregister_agent_stop_callback(event, task.cancel)

        async def compact_history() -> str | None:
            result = await compressor(messages)
            after = counter.count_tokens(result)
            if after >= before:
                return translate("compact_unchanged", locale)
            async with manager.lock_current_conversation(umo) as selected:
                if selected != cid:
                    return translate("context_changed", locale)
                if event.get_extra("agent_stop_requested"):
                    return None
                # Invalidate the previous provider count in the same transaction.
                await writer.save_history(
                    dump_messages(result),
                    token_usage=0,
                    reason="compaction",
                    origin="user",
                    on_write_start=end_cancellation,
                )
            return translate(
                "compact_done",
                locale,
                before=before,
                after=after,
                saved=1 - after / before,
                elapsed=monotonic() - started,
            )

        started = monotonic()
        task = asyncio.create_task(
            compact_history(), context=chat_execution_context(umo, cid)
        )
        active_event_registry.register_agent_stop_callback(event, task.cancel)
        try:
            if config.get("provider_settings", {}).get("show_compression_status"):
                await asyncio.wait({task}, timeout=COMPRESSION_NOTICE_DELAY)
                if not task.done() and not event.get_extra("agent_stop_requested"):
                    await send_compression_status(event, locale)
            return await task
        except asyncio.CancelledError:
            parent = asyncio.current_task()
            if not event.get_extra("agent_stop_requested") or (
                parent and parent.cancelling()
            ):
                raise
            return None
        finally:
            end_cancellation()
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
