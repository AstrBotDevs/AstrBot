from __future__ import annotations

import abc
from collections.abc import AsyncGenerator, Awaitable

from astrbot.core.platform.astr_message_event import AstrMessageEvent

from .context import PipelineContext

registered_stages: list[type[Stage]] = []  # 维护了所有已注册的 Stage 实现类类型


def register_stage(cls):
    """一个简单的装饰器，用于注册 pipeline 包下的 Stage 实现类"""
    registered_stages.append(cls)
    return cls


class Stage(abc.ABC):
    """描述一个 Pipeline 的某个阶段"""

    @abc.abstractmethod
    async def initialize(self, ctx: PipelineContext) -> None:
        """初始化阶段

        Args:
            ctx (PipelineContext): 消息管道上下文对象, 包括配置和插件管理器

        """
        raise NotImplementedError

    @abc.abstractmethod
    def process(
        self,
        event: AstrMessageEvent,
    ) -> Awaitable[None] | AsyncGenerator[None, None]:
        """Process an event in the pipeline.

        Args:
            event: Event to process.

        Returns:
            An awaitable that resolves to None or an async generator that yields
            control to downstream stages.
        """
        raise NotImplementedError
