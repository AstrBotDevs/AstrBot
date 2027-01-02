from collections.abc import AsyncGenerator
from contextlib import aclosing

from astrbot import logger
from astrbot.core.config.agent import normalize_agent
from astrbot.core.config.runtime import current_message_config
from astrbot.core.platform.agent_wakeup_event import AgentWakeupEvent
from astrbot.core.platform.astr_message_event import AstrMessageEvent

from ...context import PipelineContext
from ...stage import Stage
from .agent_sub_stages.internal import InternalAgentSubStage

_THIRD_PARTY_RUNTIMES = ("dify", "coze", "dashscope", "deerflow")


class AgentRequestSubStage(Stage):
    async def initialize(self, ctx: PipelineContext) -> None:
        self.ctx = ctx
        self.config = ctx.astrbot_config

        agent_runner = normalize_agent(self.config.get("agent"))
        self.config["agent"] = agent_runner
        agent_runner_type = agent_runner["runtime"]
        self.runtime_sub_stage = InternalAgentSubStage()
        await self.runtime_sub_stage.initialize(ctx)
        self.third_party_sub_stage = None
        if agent_runner_type in ctx.agent_runtimes:
            self.agent_sub_stage = self.runtime_sub_stage
        elif agent_runner_type in _THIRD_PARTY_RUNTIMES:
            from .agent_sub_stages.third_party import ThirdPartyAgentSubStage

            self.third_party_sub_stage = ThirdPartyAgentSubStage()
            await self.third_party_sub_stage.initialize(ctx)
            self.agent_sub_stage = self.third_party_sub_stage
        else:
            logger.warning(
                "Configured agent runtime %r is not registered yet; requests using it will be skipped until it becomes available.",
                agent_runner_type,
            )
            self.agent_sub_stage = None
        self._default_sub_stage = self.agent_sub_stage

    async def process(self, event: AstrMessageEvent) -> AsyncGenerator[None, None]:
        config = self.ctx.plugin_manager.context.get_config(
            umo=event.unified_msg_origin
        )
        if not config["provider_settings"]["enable"]:
            return

        provider_wake_prefix = config["provider_settings"]["wake_prefix"]
        for prefix in config["wake_prefix"]:
            if provider_wake_prefix.startswith(prefix):
                provider_wake_prefix = provider_wake_prefix[len(prefix) :]

        agent_config = config.get("agent", {})
        is_targeted_wakeup = (
            isinstance(event, AgentWakeupEvent) and event.agent_session is not None
        )
        runtime_name = (
            event.agent_session.runtime
            if is_targeted_wakeup
            else agent_config.get("runtime", "astrbot")
        )
        event.trace.record(
            "agent_start",
            kind="agent",
            status="running",
            runner_type=runtime_name,
            provider_wake_prefix=provider_wake_prefix,
        )
        try:
            if is_targeted_wakeup:
                stage = self.runtime_sub_stage
            elif self.agent_sub_stage is not self._default_sub_stage:
                stage = self.agent_sub_stage
            elif runtime_name in self.ctx.agent_runtimes:
                stage = self.runtime_sub_stage
            elif runtime_name in _THIRD_PARTY_RUNTIMES:
                if self.third_party_sub_stage is None:
                    from .agent_sub_stages.third_party import ThirdPartyAgentSubStage

                    stage_inst = ThirdPartyAgentSubStage()
                    token = current_message_config.set(None)
                    try:
                        await stage_inst.initialize(self.ctx)
                    finally:
                        current_message_config.reset(token)
                    self.third_party_sub_stage = stage_inst
                stage = self.third_party_sub_stage
            else:
                error_msg = f"Agent runtime unavailable: {runtime_name}"
                if isinstance(event, AgentWakeupEvent):
                    raise RuntimeError(error_msg)
                if callable(suppress := getattr(event, "should_call_llm", None)):
                    suppress(True)
                logger.error(
                    "Agent runtime %r is unavailable; skipping agent request.",
                    runtime_name,
                )
                event.trace.record(
                    "agent_end",
                    kind="agent",
                    status="error",
                    error=error_msg,
                    runner_type=runtime_name,
                )
                return
            async with aclosing(
                stage.process(event, provider_wake_prefix)
            ) as responses:
                async for resp in responses:
                    yield resp
        except BaseException as exc:
            event.trace.record(
                "agent_end",
                kind="agent",
                status="error",
                error=str(exc),
                runner_type=runtime_name,
            )
            raise
        else:
            event.trace.record(
                "agent_end",
                kind="agent",
                status="success",
                runner_type=runtime_name,
            )
