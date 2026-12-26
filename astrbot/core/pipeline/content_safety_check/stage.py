from collections.abc import AsyncGenerator

from astrbot.core import logger
from astrbot.core.message.components import Reply
from astrbot.core.message.message_event_result import MessageChain, MessageEventResult
from astrbot.core.platform.astr_message_event import AstrMessageEvent
from astrbot.core.utils.quoted_message.chain_parser import ReplyChainParser

from ..context import PipelineContext
from ..stage import Stage, register_stage
from .strategies.strategy import StrategySelector

BLOCKED_MESSAGE = (
    "Your message or the model response contains inappropriate content and has "
    "been blocked."
)


@register_stage
class ContentSafetyCheckStage(Stage):
    """检查内容安全

    当前只会检查文本的。
    """

    async def initialize(self, ctx: PipelineContext) -> None:
        config = ctx.astrbot_config["content_safety"]
        self.strategy_selector = StrategySelector(config)

    async def process(self, event: AstrMessageEvent) -> None:
        """Block unsafe input before any downstream stage can use it.

        Args:
            event: Incoming message, including any quoted text to check.
        """
        texts = [event.get_message_str()]
        reply_parser = ReplyChainParser()
        for component in event.get_messages():
            if isinstance(component, Reply) and (
                quoted_text := reply_parser.extract_text_from_reply_component(component)
            ):
                texts.append(quoted_text)

        ok, info = self.strategy_selector.check("\n".join(texts))
        if ok:
            return
        # Yielding a result here would run the plugins and the LLM first.
        event.stop_event()
        logger.info(f"Content safety check failed: {info}")
        if event.is_at_or_wake_command:
            await event.send(MessageChain().message(BLOCKED_MESSAGE))

    async def process_response(
        self, event: AstrMessageEvent, text: str
    ) -> AsyncGenerator[None, None]:
        """Replace an unsafe model response, then stop the event.

        Args:
            event: Event whose result holds the model response.
            text: Plain text of the response to check.

        Yields:
            Control to the respond stage to deliver the replacement.
        """
        ok, info = self.strategy_selector.check(text)
        if not ok:
            if event.is_at_or_wake_command:
                event.set_result(MessageEventResult().message(BLOCKED_MESSAGE))
                yield
            event.stop_event()
            logger.info(f"Content safety check failed: {info}")
