import asyncio
from collections.abc import AsyncGenerator
from contextlib import aclosing
from typing import cast

from astrbot.core import logger
from astrbot.core.config.runtime import MessageConfig, current_message_config
from astrbot.core.log import log_context
from astrbot.core.message.components import UIInteraction
from astrbot.core.platform import AstrMessageEvent
from astrbot.core.platform.astr_message_event import event_context
from astrbot.core.platform.sources.webchat.webchat_event import WebChatMessageEvent
from astrbot.core.platform.sources.webchat.webchat_queue_mgr import webchat_queue_mgr
from astrbot.core.platform.sources.wecom_ai_bot.wecomai_event import (
    WecomAIBotMessageEvent,
)
from astrbot.core.utils.trace import trace_execution

from .bootstrap import ensure_builtin_stages_registered
from .context import PipelineContext
from .stage import Stage, registered_stages
from .stage_order import STAGES_ORDER

_UNWIND_CLOSE_TIMEOUT = 2.0


async def send_closing_frame(event: AstrMessageEvent, *, unwinding: bool) -> None:
    """Send the transport closing frame once for stream-oriented events.

    Args:
        event: Event whose response stream should close.
        unwinding: Whether the pipeline is unwinding from an error or cancellation.
    """
    if event.get_extra("_pipeline_closing_handled"):
        return
    event.set_extra("_pipeline_closing_handled", True)
    if not isinstance(event, WebChatMessageEvent | WecomAIBotMessageEvent):
        return
    try:
        async with asyncio.timeout(_UNWIND_CLOSE_TIMEOUT if unwinding else None):
            await event.send(None)
    except BaseException as exc:
        if isinstance(event, WebChatMessageEvent):
            message_id = getattr(event.message_obj, "message_id", None)
            if message_id is not None:
                webchat_queue_mgr.remove_back_queue(str(message_id))
        if not unwinding or not isinstance(exc, Exception):
            raise
        logger.exception("Failed to send closing frame after pipeline failure.")


class PipelineScheduler:
    """管道调度器，负责调度各个阶段的执行"""

    def __init__(self, context: PipelineContext) -> None:
        ensure_builtin_stages_registered()
        registered_stages.sort(
            key=lambda x: STAGES_ORDER.index(x.__name__),
        )  # 按照顺序排序
        self.ctx = context  # 上下文对象
        self.stages: list[Stage] = []  # 存储阶段实例

    async def initialize(self) -> None:
        """初始化管道调度器时, 初始化所有阶段"""
        for stage_cls in registered_stages:
            stage_instance = stage_cls()  # 创建实例
            await stage_instance.initialize(self.ctx)
            self.stages.append(stage_instance)

    async def _process_stages(self, event: AstrMessageEvent, from_stage=0) -> None:
        """依次执行各个阶段

        Args:
            event (AstrMessageEvent): 事件对象
            from_stage (int): 从第几个阶段开始执行, 默认从0开始

        """
        for i in range(from_stage, len(self.stages)):
            stage = self.stages[i]  # 获取当前要执行的阶段
            # logger.debug(f"执行阶段 {stage.__class__.__name__}")
            was_stopped = event.is_stopped()
            was_force_stopped = bool(getattr(event, "_force_stopped", False))
            coroutine = stage.process(
                event,
            )  # 调用阶段的process方法, 返回协程或者异步生成器

            if isinstance(coroutine, AsyncGenerator):
                # 如果返回的是异步生成器, 实现洋葱模型的核心
                agen = cast(AsyncGenerator[None], coroutine)
                stopped_at_yield = False
                # Close suspended stages here so their execution cleanup completes.
                async with aclosing(agen):
                    async for _ in agen:
                        # 此处是前置处理完成后的暂停点(yield), 下面开始执行后续阶段
                        if event.is_stopped():
                            stopped_at_yield = True
                            logger.debug(
                                f"Stage {stage.__class__.__name__} stopped event propagation.",
                            )
                            break

                        # 递归调用, 处理所有后续阶段
                        await self._process_stages(event, i + 1)

                        # 此处是后续所有阶段处理完毕后返回的点, 执行后置处理
                        if event.is_stopped():
                            logger.debug(
                                f"Stage {stage.__class__.__name__} stopped event propagation.",
                            )
                            # The downstream stages already handled this result.
                            return

                newly_stopped = event.is_stopped() and not was_stopped
                newly_force_stopped = (
                    bool(getattr(event, "_force_stopped", False))
                    and not was_force_stopped
                )
                if not stopped_at_yield and (newly_stopped or newly_force_stopped):
                    logger.debug(
                        f"Stage {stage.__class__.__name__} stopped event propagation.",
                    )
                    break
            else:
                # 如果返回的是普通协程(不含yield的async函数), 则不进入下一层(基线条件)
                # 简单地等待它执行完成, 然后继续执行下一个阶段
                await coroutine

                if event.is_stopped():
                    logger.debug(
                        f"Stage {stage.__class__.__name__} stopped event propagation."
                    )
                    break

    async def execute(self, event: AstrMessageEvent) -> None:
        """执行 pipeline

        Args:
            event (AstrMessageEvent): 事件对象

        """
        try:
            snapshot, override_paths = (
                self.ctx.plugin_manager.context.astrbot_config_mgr._create_message_config(
                    event.unified_msg_origin
                )
            )
        except BaseException:
            await send_closing_frame(event, unwinding=True)
            raise
        scope = MessageConfig(
            event.unified_msg_origin, snapshot, self.ctx, override_paths
        )
        token = current_message_config.set(scope)
        try:
            with (
                log_context(event.get_platform_id(), event.get_platform_name()),
                event_context(event),
                trace_execution(event.trace),
            ):
                unwinding = False
                try:
                    await self._process_stages(event)
                except BaseException:
                    unwinding = True
                    raise
                finally:
                    try:
                        interaction = event.get_ui_interaction()
                        if isinstance(
                            interaction, UIInteraction
                        ) and not event.get_extra("ui_action_acknowledged"):
                            from astrbot.core.message.components import Json
                            from astrbot.core.message.interactive_ui import view_store
                            from astrbot.core.message.message_event_result import (
                                MessageChain,
                            )

                            receipt = await asyncio.to_thread(
                                view_store.finish,
                                interaction.view.id,
                                interaction.interaction_id,
                                error={
                                    "code": "ACTION_FAILED",
                                    "message": "The action was not completed.",
                                },
                            )
                            async with asyncio.timeout(
                                _UNWIND_CLOSE_TIMEOUT if unwinding else None
                            ):
                                await event.send(
                                    MessageChain(
                                        chain=[Json(receipt)],
                                        type="ui_action_result",
                                    )
                                )
                            event.set_extra("ui_action_acknowledged", True)
                    except BaseException as exc:
                        if not unwinding or not isinstance(exc, Exception):
                            unwinding = True
                            raise
                        logger.exception(
                            "Failed to finalize UI interaction after pipeline failure."
                        )
                    finally:
                        # Send the closing frame before the event is marked complete.
                        await send_closing_frame(event, unwinding=unwinding)

                logger.debug("pipeline execution completed.")
        finally:
            # Child tasks may outlive this scope; do not let them reuse stale values.
            scope.active = False
            current_message_config.reset(token)
            await send_closing_frame(event, unwinding=True)
