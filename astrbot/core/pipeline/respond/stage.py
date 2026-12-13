import asyncio
import math
import random
from collections.abc import AsyncGenerator
from contextlib import AsyncExitStack, aclosing

import astrbot.core.message.components as Comp
from astrbot.core import logger
from astrbot.core.message.components import BaseMessageComponent, ComponentType
from astrbot.core.message.message_event_result import MessageChain, ResultContentType
from astrbot.core.platform.astr_message_event import (
    AstrMessageEvent,
    streaming_response_event,
)
from astrbot.core.star.star_handler import EventType, star_handlers_registry, star_map
from astrbot.core.utils.path_util import path_Mapping
from astrbot.core.utils.plugin_scope import current_plugin_id, plugin_scope
from astrbot.core.utils.telemetry import bounded_text

from ..context import PipelineContext, call_event_hook
from ..stage import Stage, register_stage


async def _filter_stream(handler, plugin_id, event, upstream):
    """Run a filter in its own plugin scope without re-consuming upstream.

    Args:
        handler: Async generator registered for outgoing messages.
        plugin_id: Identity of the filter owner.
        event: Active platform event.
        upstream: Single-pass stream from the previous stage.

    Yields:
        Filtered chains, or the remaining input if a filter fails.
    """
    original = current_plugin_id.get()
    iterator = aiter(upstream)
    source_error = None

    async def source():
        nonlocal source_error
        while True:
            try:
                with plugin_scope(original):
                    chunk = await anext(iterator)
            except StopAsyncIteration:
                return
            except Exception as exc:
                source_error = exc
                raise
            yield chunk

    async with aclosing(source()) as incoming:
        try:
            with plugin_scope(plugin_id):
                output = handler(event, incoming)
            try:
                while True:
                    with plugin_scope(plugin_id):
                        chain = await anext(output, None)
                    if chain is None:
                        return
                    if not isinstance(chain, MessageChain):
                        raise TypeError("Stream filter must yield MessageChain")
                    yield chain
            finally:
                with plugin_scope(plugin_id):
                    await output.aclose()
        except Exception:
            if source_error is not None:
                raise source_error
            logger.exception("Message stream filter failed: %s", plugin_id)
            async for chain in incoming:
                yield chain


DEFAULT_LOG_BASE = 2.6


def _resolve_log_base(value: float | str | None) -> float:
    """Return a log base that math.log accepts, or the documented default."""
    if value is None:
        logger.error("The segmented-reply log base is missing. Using default.")
        return DEFAULT_LOG_BASE

    try:
        log_base = float(value)
    except (TypeError, ValueError) as e:
        logger.error(f"Failed to parse the segmented-reply log base: {e}")
        return DEFAULT_LOG_BASE
    if not math.isfinite(log_base) or log_base <= 1:
        # math.log(words, 1) raises ZeroDivisionError and a non-positive base
        # raises ValueError; both escape from _calc_comp_interval before the
        # first send, so the whole reply is dropped.
        logger.error(
            f"Unusable segmented-reply log base: {log_base}, "
            f"using the default {DEFAULT_LOG_BASE} instead.",
        )
        return DEFAULT_LOG_BASE
    return log_base


@register_stage
class RespondStage(Stage):
    # 组件类型到其非空判断函数的映射
    _component_validators = {
        Comp.Plain: lambda comp: bool(
            comp.text and comp.text.strip(),
        ),  # 纯文本消息需要strip
        Comp.Face: lambda comp: comp.id is not None,  # QQ表情
        Comp.Record: lambda comp: bool(comp.file),  # 语音
        Comp.Video: lambda comp: bool(comp.file),  # 视频
        Comp.At: lambda comp: bool(comp.qq) or bool(comp.name),  # @
        Comp.Image: lambda comp: bool(comp.file),  # 图片
        Comp.Reply: lambda comp: bool(comp.id) and comp.sender_id is not None,  # 回复
        Comp.Poke: lambda comp: comp.target_id() is not None,  # 戳一戳
        Comp.Node: lambda comp: bool(comp.content),  # 转发节点
        Comp.Nodes: lambda comp: bool(comp.nodes),  # 多个转发节点
        Comp.File: lambda comp: bool(comp.file_ or comp.url),
        Comp.Json: lambda comp: bool(comp.data),  # Json 卡片
        Comp.Share: lambda comp: bool(comp.url) or bool(comp.title),
        Comp.Music: lambda comp: (
            (comp.id and comp._type and comp._type != "custom")
            or (comp._type == "custom" and comp.url and comp.audio and comp.title)
        ),  # 音乐分享
        Comp.Forward: lambda comp: bool(comp.id),  # 合并转发
        Comp.Location: lambda comp: bool(
            comp.lat is not None and comp.lon is not None
        ),  # 位置
        Comp.Contact: lambda comp: bool(comp._type and comp.id),  # 推荐好友 or 群
        Comp.Shake: lambda _: True,  # 窗口抖动（戳一戳）
        Comp.Dice: lambda _: True,  # 掷骰子魔法表情
        Comp.RPS: lambda _: True,  # 猜拳魔法表情
        Comp.Unknown: lambda comp: bool(comp.text and comp.text.strip()),
    }

    async def initialize(self, ctx: PipelineContext) -> None:
        self.ctx = ctx
        self.config = ctx.astrbot_config
        self.platform_settings: dict = self.config.get("platform_settings", {})

        self.reply_with_mention = ctx.astrbot_config["platform_settings"][
            "reply_with_mention"
        ]
        self.reply_with_quote = ctx.astrbot_config["platform_settings"][
            "reply_with_quote"
        ]

        # 分段回复
        self.enable_seg: bool = ctx.astrbot_config["platform_settings"][
            "segmented_reply"
        ]["enable"]
        self.only_llm_result = ctx.astrbot_config["platform_settings"][
            "segmented_reply"
        ]["only_llm_result"]

        self.interval_method = ctx.astrbot_config["platform_settings"][
            "segmented_reply"
        ]["interval_method"]
        self.log_base = _resolve_log_base(
            ctx.astrbot_config["platform_settings"]["segmented_reply"]["log_base"],
        )
        self.interval = [1.5, 3.5]
        if self.enable_seg:
            interval_str: str = ctx.astrbot_config["platform_settings"][
                "segmented_reply"
            ]["interval"]
            interval_str_ls = interval_str.replace(" ", "").split(",")
            try:
                self.interval = [float(t) for t in interval_str_ls]
            except BaseException as e:
                logger.error(f"Failed to parse the segmented-reply interval: {e}")
            logger.info(f"Segmented-reply interval: {self.interval}")

    async def _word_cnt(self, text: str) -> int:
        """分段回复 统计字数"""
        if all(ord(c) < 128 for c in text):
            word_count = len(text.split())
        else:
            word_count = len([c for c in text if c.isalnum()])
        return word_count

    async def _calc_comp_interval(self, comp: BaseMessageComponent) -> float:
        """分段回复 计算间隔时间"""
        if self.interval_method == "log":
            if isinstance(comp, Comp.Plain):
                wc = await self._word_cnt(comp.text)
                i = math.log(wc + 1, self.log_base)
                return random.uniform(i, i + 0.5)
            return random.uniform(1, 1.75)
        # random
        return random.uniform(self.interval[0], self.interval[1])

    async def _is_empty_message_chain(self, chain: list[BaseMessageComponent]) -> bool:
        """检查消息链是否为空

        Args:
            chain (list[BaseMessageComponent]): 包含消息对象的列表

        """
        if not chain:
            return True

        for comp in chain:
            comp_type = type(comp)

            # 检查组件类型是否在字典中
            if comp_type in self._component_validators:
                if self._component_validators[comp_type](comp):
                    return False

        # 如果所有组件都为空
        return True

    def is_seg_reply_required(self, event: AstrMessageEvent) -> bool:
        """检查是否需要分段回复"""
        if not self.enable_seg:
            return False

        if (result := event.get_result()) is None:
            return False
        if self.only_llm_result and not result.is_model_result():
            return False

        if event.get_platform_name() in [
            "qq_official_webhook",
            "weixin_official_account",
            "dingtalk",
        ]:
            return False

        return True

    def _extract_comp(
        self,
        raw_chain: list[BaseMessageComponent],
        extract_types: set[ComponentType],
        modify_raw_chain: bool = True,
    ):
        extracted = []
        if modify_raw_chain:
            remaining = []
            for comp in raw_chain:
                if comp.type in extract_types:
                    extracted.append(comp)
                else:
                    remaining.append(comp)
            raw_chain[:] = remaining
        else:
            extracted = [comp for comp in raw_chain if comp.type in extract_types]

        return extracted

    async def process(
        self,
        event: AstrMessageEvent,
    ) -> None:
        result = event.get_result()
        if result is None:
            return
        if event.get_extra("_streaming_finished", False):
            # prevent some plugin make result content type to LLM_RESULT after streaming finished, lead to send again
            return
        if result.result_content_type == ResultContentType.STREAMING_FINISH:
            event.set_extra("_streaming_finished", True)
            return
        if (
            not result.chain
            and result.result_content_type != ResultContentType.STREAMING_RESULT
        ):
            # 空消息链没有任何可发内容，直接返回，不打日志、也不触发 after_message_sent
            return
        sent_plain_texts = event.get_extra(
            "_send_message_to_user_current_session_plain_texts",
            [],
        )
        result_plain_text = result.get_plain_text().strip()
        if (
            result_plain_text
            and isinstance(sent_plain_texts, list)
            and result_plain_text in sent_plain_texts
            and all(
                comp.type
                in {
                    ComponentType.Plain,
                    ComponentType.Reply,
                    ComponentType.At,
                }
                for comp in result.chain
            )
        ):
            logger.info(
                "send_message_to_user already delivered the same text in this session, skip respond stage to avoid duplicate reply.",
            )
            return

        logger.info(
            f"Prepare to send - {event.get_sender_name()}/{event.get_sender_id()}: {event._outline_chain(result.chain)}",
            extra={"category": "user_chat"},
        )
        if result.result_content_type == ResultContentType.STREAMING_RESULT:
            if result.async_stream is None:
                logger.warning("async_stream is empty; skipping delivery.")
                return
            # 流式结果直接交付平台适配器处理
            realtime_segmenting = (
                self.config.get("provider_settings", {}).get(
                    "unsupported_streaming_strategy",
                    "realtime_segmenting",
                )
                == "realtime_segmenting"
            )
            logger.info(f"Applying streaming output ({event.get_platform_id()}).")
            stream = result.async_stream
            stream_outline: list[str] = []
            outline_bytes = 0
            outline_truncated = False

            async def traced_stream() -> AsyncGenerator[MessageChain, None]:
                """Collect response outlines as the platform consumes the stream.

                Yields:
                    Original message chunks for platform delivery.
                """
                nonlocal outline_bytes, outline_truncated
                iterator = stream.__aiter__()
                while True:
                    # Tool/plugin sends during generation are independent responses.
                    generation_token = streaming_response_event.set(None)
                    try:
                        chain = await iterator.__anext__()
                    except StopAsyncIteration:
                        break
                    finally:
                        streaming_response_event.reset(generation_token)
                    if chain.type not in {
                        "break",
                        "reasoning",
                        "audio_chunk",
                        "tool_call",
                        "agent_stats",
                    }:
                        fragment = event._outline_chain(chain.chain)
                        remaining = 4096 - outline_bytes
                        if remaining >= 16:
                            preview = bounded_text(fragment, remaining)
                            stream_outline.append(preview)
                            outline_bytes += len(preview.encode())
                            outline_truncated |= preview != fragment
                        elif fragment:
                            outline_truncated = True
                    yield chain

            # Adapter chunks and protocol closing frames share one final trace.
            stream_token = streaming_response_event.set(event)
            try:
                async with AsyncExitStack() as stack:
                    if hasattr(stream, "aclose"):
                        await stack.enter_async_context(aclosing(stream))
                    for handler in star_handlers_registry.get_handlers_by_event_type(
                        EventType.OnMessageStreamEvent,
                        plugins_name=getattr(event, "plugins_name", None),
                    ):
                        owner = star_map[handler.handler_module_path]
                        stream = await stack.enter_async_context(
                            aclosing(
                                _filter_stream(
                                    handler.handler, owner.plugin_id, event, stream
                                )
                            )
                        )
                    async with aclosing(traced_stream()) as output:
                        await event.send_streaming(output, realtime_segmenting)
            finally:
                streaming_response_event.reset(stream_token)
            outline = "".join(stream_outline)
            if outline.strip():
                event.trace.record(
                    "response_sent",
                    kind="response",
                    message=outline,
                    streaming=True,
                    **({"truncated": True} if outline_truncated else {}),
                )
            return
        if len(result.chain) > 0:
            # 检查路径映射
            if mappings := self.platform_settings.get("path_mapping", []):
                for idx, component in enumerate(result.chain):
                    if isinstance(component, Comp.File) and component.file:
                        # 支持 File 消息段的路径映射。
                        component.file = path_Mapping(mappings, component.file)
                        result.chain[idx] = component

            # 检查消息链是否为空
            try:
                if await self._is_empty_message_chain(result.chain):
                    logger.info("The message is empty; skipping the respond stage.")
                    return
            except Exception as e:
                logger.warning(f"Empty-content validation failed: {e}")

            # 将 Plain 为空的消息段移除
            result.chain = [
                comp
                for comp in result.chain
                if not (
                    isinstance(comp, Comp.Plain)
                    and (not comp.text or not comp.text.strip())
                )
            ]

            # 发送消息链
            # Record 需要强制单独发送
            need_separately = {ComponentType.Record}
            sent_any = False
            if self.is_seg_reply_required(event):
                header_comps = self._extract_comp(
                    result.chain,
                    {ComponentType.Reply, ComponentType.At},
                    modify_raw_chain=True,
                )
                if not result.chain or len(result.chain) == 0:
                    # may fix #2670
                    logger.warning(
                        "The effective message chain is empty; skipping the respond "
                        f"stage. header_chain: {header_comps}, "
                        f"actual_chain: {result.chain}",
                    )
                    return
                for comp in result.chain:
                    i = await self._calc_comp_interval(comp)
                    await asyncio.sleep(i)
                    if event.is_stopped() and event.get_extra("agent_stop_requested"):
                        return
                    try:
                        if comp.type in need_separately:
                            await event.send(result.derive([comp]))
                        else:
                            await event.send(result.derive([*header_comps, comp]))
                            header_comps.clear()
                        sent_any = True
                    except Exception as e:
                        logger.error(
                            "Failed to send the message chain: "
                            f"chain = {MessageChain([comp])}, error = {e}",
                            exc_info=True,
                        )
            else:
                if all(
                    comp.type in {ComponentType.Reply, ComponentType.At}
                    for comp in result.chain
                ):
                    # may fix #2670
                    logger.warning(
                        "The message chain contains only Reply and At segments; "
                        f"skipping the respond stage. chain: {result.chain}",
                    )
                    return
                sep_comps = self._extract_comp(
                    result.chain,
                    need_separately,
                    modify_raw_chain=True,
                )
                for comp in sep_comps:
                    chain = result.derive([comp])
                    try:
                        await event.send(chain)
                        sent_any = True
                    except Exception as e:
                        logger.error(
                            f"Failed to send the message chain: chain = {chain}, "
                            f"error = {e}",
                            exc_info=True,
                        )
                chain = result.derive(result.chain)
                if result.chain and len(result.chain) > 0:
                    try:
                        await event.send(chain)
                        sent_any = True
                    except Exception as e:
                        logger.error(
                            f"Failed to send the message chain: chain = {chain}, "
                            f"error = {e}",
                            exc_info=True,
                        )

            if sent_any and await call_event_hook(
                event, EventType.OnAfterMessageSentEvent
            ):
                return

        event.clear_result()
