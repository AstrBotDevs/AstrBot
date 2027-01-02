from collections.abc import AsyncGenerator

from astrbot.core import logger
from astrbot.core.message.components import Reply
from astrbot.core.message.message_event_result import MessageChain
from astrbot.core.platform.astr_message_event import AstrMessageEvent
from astrbot.core.utils.quoted_message.chain_parser import ReplyChainParser

from ..context import PipelineContext
from ..stage import Stage, register_stage
from .strategies.strategy import StrategySelector


@register_stage
class ContentSafetyCheckStage(Stage):
    """检查内容安全

    当前只会检查文本的。
    """

    async def initialize(self, ctx: PipelineContext) -> None:
        config = ctx.astrbot_config["content_safety"]
        self.strategy_selector = StrategySelector(config)

    async def process(
        self,
        event: AstrMessageEvent,
        check_text: str | None = None,
    ) -> AsyncGenerator[None, None]:
        """检查内容安全"""
        if check_text is None:
            texts = [event.get_message_str()]
            reply_parser = ReplyChainParser()
            for component in event.get_messages():
                if isinstance(component, Reply) and (
                    quoted_text := reply_parser.extract_text_from_reply_component(
                        component
                    )
                ):
                    texts.append(quoted_text)
        else:
            texts = [check_text]

        ok, info = self.strategy_selector.check("\n".join(texts))
        if not ok:
            if event.is_at_or_wake_command:
                await event.send(
                    MessageChain().message(
                        "Your message or the model response contains inappropriate "
                        "content and has been blocked.",
                    ),
                )
            if hasattr(event, "clear_result"):
                event.clear_result()
            event.stop_event()
            logger.info(f"Content safety check failed: {info}")
            return
        if False:
            yield
