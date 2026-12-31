from collections.abc import AsyncGenerator
from contextlib import aclosing
from copy import deepcopy
from typing import Any

from astrbot import logger
from astrbot.core.config.agent import normalize_agent
from astrbot.core.config.runtime import MessageConfig, current_message_config
from astrbot.core.config.snapshot import AstrBotConfigSnapshot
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
            raise RuntimeError(f"Agent runtime unavailable: {agent_runner_type}")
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
        selection = (
            None if is_targeted_wakeup else event.get_extra("selected_agent_runtime")
        )
        has_selection = isinstance(selection, (str, dict)) or (
            selection is not None and isinstance(event, AstrMessageEvent)
        )
        selected_config: Any = None
        has_custom_config = False
        if is_targeted_wakeup:
            runtime_name = event.agent_session.runtime
        elif has_selection:
            if isinstance(selection, str):
                selected_runtime: Any = selection
            elif isinstance(selection, dict):
                selected_runtime = selection.get("runtime")
                has_custom_config = (
                    "config" in selection and selection["config"] is not None
                )
                selected_config = selection.get("config")
            else:
                selected_runtime = None
            if (
                not isinstance(selected_runtime, str)
                or not selected_runtime.strip()
                or selected_runtime != selected_runtime.strip()
                or (has_custom_config and not isinstance(selected_config, dict))
            ):
                error_msg = "Invalid selected_agent_runtime extra"
                runner_label = (
                    selected_runtime if isinstance(selected_runtime, str) else ""
                )
                event.trace.record(
                    "agent_start",
                    kind="agent",
                    status="running",
                    runner_type=runner_label,
                    provider_wake_prefix=provider_wake_prefix,
                )
                event.trace.record(
                    "agent_end",
                    kind="agent",
                    status="error",
                    error=error_msg,
                    runner_type=runner_label,
                )
                if isinstance(event, AgentWakeupEvent):
                    raise ValueError(error_msg)
                if callable(suppress := getattr(event, "should_call_llm", None)):
                    suppress(True)
                logger.error(
                    "Invalid selected_agent_runtime extra %r; skipping agent request.",
                    selection,
                )
                return
            runtime_name = selected_runtime
        else:
            runtime_name = agent_config.get("runtime", "astrbot")

        event.trace.record(
            "agent_start",
            kind="agent",
            status="running",
            runner_type=runtime_name,
            provider_wake_prefix=provider_wake_prefix,
        )
        override_scope: MessageConfig | None = None
        scope_token = None
        try:
            if is_targeted_wakeup:
                stage = self.runtime_sub_stage
            elif self.agent_sub_stage is not self._default_sub_stage:
                stage = self.agent_sub_stage
            elif has_selection:
                normalize = None
                if runtime_name in self.ctx.agent_runtimes:
                    stage = self.runtime_sub_stage
                    normalize = getattr(
                        self.ctx.agent_runtimes[runtime_name], "normalize_config", None
                    )
                elif runtime_name in _THIRD_PARTY_RUNTIMES:
                    if self.third_party_sub_stage is None:
                        from .agent_sub_stages.third_party import (
                            ThirdPartyAgentSubStage,
                        )

                        stage_inst = ThirdPartyAgentSubStage()
                        init_token = current_message_config.set(None)
                        try:
                            await stage_inst.initialize(self.ctx)
                        finally:
                            current_message_config.reset(init_token)
                        self.third_party_sub_stage = stage_inst
                    stage = self.third_party_sub_stage
                else:
                    error_msg = f"Selected agent runtime unavailable: {runtime_name}"
                    if isinstance(event, AgentWakeupEvent):
                        raise RuntimeError(error_msg)
                    if callable(suppress := getattr(event, "should_call_llm", None)):
                        suppress(True)
                    logger.error(
                        "Selected agent runtime %r was not found; skipping agent request.",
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

                try:
                    if has_custom_config:
                        raw_cfg = deepcopy(selected_config)
                        resolved_config = (
                            normalize(raw_cfg)
                            if callable(normalize)
                            else normalize_agent(
                                {"runtime": runtime_name, "config": raw_cfg}
                            )["config"]
                        )
                    elif runtime_name == agent_config.get("runtime", "astrbot"):
                        resolved_config = deepcopy(agent_config.get("config", {}))
                    else:
                        resolved_config = (
                            normalize({})
                            if callable(normalize)
                            else normalize_agent(
                                {"runtime": runtime_name, "config": {}}
                            )["config"]
                        )
                except Exception as exc:
                    if isinstance(event, AgentWakeupEvent):
                        raise
                    if callable(suppress := getattr(event, "should_call_llm", None)):
                        suppress(True)
                    logger.error(
                        "Invalid configuration for selected agent runtime %r: %s; skipping agent request.",
                        runtime_name,
                        exc,
                    )
                    event.trace.record(
                        "agent_end",
                        kind="agent",
                        status="error",
                        error=str(exc),
                        runner_type=runtime_name,
                    )
                    return

                parent_scope = current_message_config.get()
                override_paths = (
                    parent_scope.override_paths
                    if parent_scope is not None
                    and parent_scope.active
                    and parent_scope.umo == event.unified_msg_origin
                    else frozenset()
                )
                if (
                    runtime_name == "astrbot"
                    and has_custom_config
                    and isinstance(selected_config.get("persona"), dict)
                    and "persona_id" in selected_config["persona"]
                ):
                    override_paths = override_paths | {
                        "agent.config.persona.persona_id"
                    }
                snapshot = AstrBotConfigSnapshot(config, {})
                snapshot["agent"] = {
                    "runtime": runtime_name,
                    "config": resolved_config,
                }
                override_scope = MessageConfig(
                    event.unified_msg_origin,
                    snapshot,
                    self.ctx,
                    override_paths,
                )
                scope_token = current_message_config.set(override_scope)
            else:
                stage = self.agent_sub_stage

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
        finally:
            if override_scope is not None:
                override_scope.active = False
            if scope_token is not None:
                current_message_config.reset(scope_token)
