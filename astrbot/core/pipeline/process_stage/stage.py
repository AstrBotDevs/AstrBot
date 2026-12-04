import asyncio
from collections.abc import AsyncGenerator
from contextlib import aclosing

from astrbot.core.message.components import Json, UIInteraction
from astrbot.core.message.interactive_ui import (
    ViewResult,
    resolve_view_spec,
    view_store,
)
from astrbot.core.message.message_event_result import MessageChain
from astrbot.core.platform.astr_message_event import AstrMessageEvent
from astrbot.core.provider.entities import ProviderRequest
from astrbot.core.star.star_handler import StarHandlerMetadata
from astrbot.core.utils.session_waiter import FILTERS, USER_SESSIONS, SessionWaiter

from ..context import PipelineContext
from ..stage import Stage, register_stage
from .method.agent_request import AgentRequestSubStage
from .method.star_request import StarRequestSubStage


@register_stage
class ProcessStage(Stage):
    async def initialize(self, ctx: PipelineContext) -> None:
        self.ctx = ctx
        self.plugin_manager = ctx.plugin_manager

        # initialize agent sub stage
        self.agent_sub_stage = AgentRequestSubStage()
        await self.agent_sub_stage.initialize(ctx)

        # initialize star request sub stage
        self.star_request_sub_stage = StarRequestSubStage()
        await self.star_request_sub_stage.initialize(ctx)

    async def process(
        self,
        event: AstrMessageEvent,
    ) -> AsyncGenerator[None, None]:
        """处理事件"""
        # Dispatch after access/safety checks and preprocessing, before plugins.
        dispatched: set[SessionWaiter] = set()
        for session_filter in (
            ()
            if isinstance(event.get_ui_interaction(), UIInteraction)
            else tuple(FILTERS)
        ):
            session_id = session_filter.filter(event)
            session = USER_SESSIONS.get(session_id)
            if session and not session.session_controller.future.done():
                if await SessionWaiter.trigger(
                    session_id, event, dispatched=dispatched
                ):
                    event.stop_event()
                    return

        # Greeting wakeup is tentative until that exact callback runs under its
        # lock. A successful callback may stop its own waiter and pass the event.
        greeting_session = event.get_extra("_session_waiter_wake")
        if greeting_session is not None and greeting_session not in dispatched:
            event.is_wake = False
            event.is_at_or_wake_command = False
            event.set_extra("activated_handlers", [])
            event.set_extra("handlers_parsed_params", {})
            event.stop_event()
            return

        activated_handlers: list[StarHandlerMetadata] = event.get_extra(
            "activated_handlers",
        )
        interaction = event.get_ui_interaction()
        if isinstance(interaction, UIInteraction):
            update = None
            request = None
            deadline = asyncio.get_running_loop().time() + 120
            try:
                resolve_view_spec(
                    event.get_extra("ui_plugin_module"),
                    interaction.view.name,
                    interaction.view.version,
                )
                if not activated_handlers:
                    raise ValueError("No UI action handler was activated.")
                async with aclosing(
                    self.star_request_sub_stage.process(event)
                ) as results:
                    while True:
                        try:
                            result = await asyncio.wait_for(
                                anext(results),
                                timeout=max(
                                    0, deadline - asyncio.get_running_loop().time()
                                ),
                            )
                        except StopAsyncIteration:
                            break
                        if isinstance(result, ViewResult):
                            if update is not None:
                                raise ValueError(
                                    "Only one view update is permitted per action."
                                )
                            update = result.data
                        elif isinstance(result, ProviderRequest):
                            if request is not None or result.conversation is not None:
                                raise ValueError(
                                    "Only one request in the current conversation is permitted."
                                )
                            request = result
                        else:
                            yield
                error = event.get_extra("ui_action_error")
            except Exception:
                error = {
                    "code": "ACTION_FAILED",
                    "message": "The plugin action failed or timed out.",
                }
            receipt = await asyncio.to_thread(
                view_store.finish,
                interaction.view.id,
                interaction.interaction_id,
                update,
                error,
            )
            await event.send(
                MessageChain(chain=[Json(receipt)], type="ui_action_result")
            )
            event.set_extra("ui_action_acknowledged", True)
            if request is not None and not error:
                await asyncio.to_thread(view_store.get, interaction.view.id)
                event.set_extra("provider_request", request)
                async with aclosing(self.agent_sub_stage.process(event)) as responses:
                    async for _ in responses:
                        yield
            return
        # 有插件 Handler 被激活
        if activated_handlers:
            async for resp in self.star_request_sub_stage.process(event):
                # 生成器返回值处理
                if isinstance(resp, ProviderRequest):
                    # Handler 的 LLM 请求
                    event.set_extra("provider_request", resp)
                    _t = False
                    async with aclosing(
                        self.agent_sub_stage.process(event)
                    ) as responses:
                        async for _ in responses:
                            _t = True
                            yield
                    if not _t:
                        yield
                else:
                    yield

        # 调用 LLM 相关请求
        if not self.ctx.astrbot_config["provider_settings"].get("enable", True):
            return

        if (
            not event._has_send_oper
            and event.is_at_or_wake_command
            and not event.call_llm
        ):
            # 是否有过发送操作 and 是否是被 @ 或者通过唤醒前缀
            if (
                event.get_result() and not event.is_stopped()
            ) or not event.get_result():
                async with aclosing(self.agent_sub_stage.process(event)) as responses:
                    async for _ in responses:
                        yield
