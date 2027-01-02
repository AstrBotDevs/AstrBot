import asyncio
import random
import re
import time
import traceback
from collections.abc import AsyncGenerator
from itertools import groupby

from astrbot.core import file_token_service, logger
from astrbot.core.i18n import get_config_locale, translate
from astrbot.core.message.components import At, Image, Json, Node, Plain, Record, Reply
from astrbot.core.message.message_event_result import ResultContentType
from astrbot.core.pipeline.content_safety_check.stage import ContentSafetyCheckStage
from astrbot.core.platform.astr_message_event import AstrMessageEvent
from astrbot.core.platform.message_type import MessageType
from astrbot.core.star.star import star_map
from astrbot.core.star.star_handler import EventType, star_handlers_registry
from astrbot.core.utils.media_utils import resolve_image_ref_to_base64_data
from astrbot.core.utils.plugin_scope import PluginInvocation

from ..context import PipelineContext
from ..stage import Stage, register_stage, registered_stages

_DUAL_OUTPUT_RENDER_TIMEOUT = 3.0
_T2I_SLOW_RENDER_SECONDS = 3.0


@register_stage
class ResultDecorateStage(Stage):
    async def initialize(self, ctx: PipelineContext) -> None:
        self.ctx = ctx
        self.reply_prefix = ctx.astrbot_config["platform_settings"]["reply_prefix"]
        self.reply_with_mention = ctx.astrbot_config["platform_settings"][
            "reply_with_mention"
        ]
        self.reply_with_quote = ctx.astrbot_config["platform_settings"][
            "reply_with_quote"
        ]
        self.t2i_word_threshold = ctx.astrbot_config["t2i_word_threshold"]
        try:
            self.t2i_word_threshold = int(self.t2i_word_threshold)
            self.t2i_word_threshold = max(self.t2i_word_threshold, 50)
        except BaseException:
            self.t2i_word_threshold = 150
        self.t2i_strategy = ctx.astrbot_config["t2i_strategy"]
        self.t2i_use_network = self.t2i_strategy == "remote"
        self.t2i_active_template = ctx.astrbot_config["t2i_active_template"]

        self.forward_threshold = ctx.astrbot_config["platform_settings"][
            "forward_threshold"
        ]

        trigger_probability = ctx.astrbot_config["provider_tts_settings"].get(
            "trigger_probability",
            1,
        )
        try:
            self.tts_trigger_probability = max(
                0.0,
                min(float(trigger_probability), 1.0),
            )
        except (TypeError, ValueError):
            self.tts_trigger_probability = 1.0

        # 分段回复
        self.words_count_threshold = int(
            ctx.astrbot_config["platform_settings"]["segmented_reply"][
                "words_count_threshold"
            ],
        )
        self.enable_segmented_reply = ctx.astrbot_config["platform_settings"][
            "segmented_reply"
        ]["enable"]
        self.only_llm_result = ctx.astrbot_config["platform_settings"][
            "segmented_reply"
        ]["only_llm_result"]
        self.split_mode = ctx.astrbot_config["platform_settings"][
            "segmented_reply"
        ].get("split_mode", "regex")
        self.regex = ctx.astrbot_config["platform_settings"]["segmented_reply"]["regex"]
        self.split_words = ctx.astrbot_config["platform_settings"][
            "segmented_reply"
        ].get("split_words", ["。", "？", "！", "~", "…"])
        if self.split_words:
            escaped_words = sorted(
                [re.escape(word) for word in self.split_words], key=len, reverse=True
            )
            self.split_words_pattern = re.compile(
                f"(.*?({'|'.join(escaped_words)})|.+$)", re.DOTALL
            )
        else:
            self.split_words_pattern = None
        self.content_cleanup_rule = ctx.astrbot_config["platform_settings"][
            "segmented_reply"
        ]["content_cleanup_rule"]

        # exception
        self.content_safe_check_reply = ctx.astrbot_config["content_safety"][
            "also_use_in_response"
        ]
        self.content_safe_check_stage = None
        if self.content_safe_check_reply:
            for stage_cls in registered_stages:
                if stage_cls.__name__ == "ContentSafetyCheckStage":
                    self.content_safe_check_stage = stage_cls()
                    await self.content_safe_check_stage.initialize(ctx)

        provider_cfg = ctx.astrbot_config.get("provider_settings", {})
        self.show_reasoning = provider_cfg.get("display_reasoning_text", False)

    def _split_text_by_words(self, text: str) -> list[str]:
        """使用分段词列表分段文本"""
        if not self.split_words_pattern:
            return [text]

        segments = self.split_words_pattern.findall(text)
        result = []
        for seg in segments:
            if isinstance(seg, tuple):
                content = seg[0]
                if not isinstance(content, str):
                    continue
                for word in self.split_words:
                    if content.endswith(word):
                        content = content[: -len(word)]
                        break
                if content.strip():
                    result.append(content)
            elif seg and seg.strip():
                result.append(seg)
        return result if result else [text]

    async def _render_text_image(
        self, text: str, *, dual_output_platform: str | None
    ) -> Image | None:
        if len(text) <= self.t2i_word_threshold:
            return None
        started = time.monotonic()
        config = self.ctx.astrbot_config
        url = await self.ctx.plugin_manager.context.html_renderer.render_t2i(
            text,
            return_url=True,
            use_network=self.t2i_use_network,
            template_name=self.t2i_active_template,
            endpoint=config.get("t2i_endpoint") or None,
        )
        if time.monotonic() - started > _T2I_SLOW_RENDER_SECONDS:
            logger.warning(
                f"Text-to-image rendering took more than {_T2I_SLOW_RENDER_SECONDS:g} seconds. Disable "
                "text-to-image mode in the WebUI if it is too slow."
            )
        if not url:
            return None
        if url.startswith("http"):
            image = Image.fromURL(url)
            # Slack accepts HTTP(S) links directly, but LINE requires HTTPS.
            if (
                dual_output_platform is None
                or dual_output_platform == "slack"
                or (dual_output_platform == "line" and url.startswith("https://"))
            ):
                return image
            # Check the download while the original text is still available.
            data = await resolve_image_ref_to_base64_data(url)
            if data is None:
                raise ValueError("Could not load the rendered image.")
            return Image.fromBase64(data.base64_data)
        if config["t2i_use_file_service"] and config["callback_api_base"]:
            token = await file_token_service.register_file(url)
            return Image.fromURL(f"{config['callback_api_base']}/api/file/{token}")
        return Image.fromFileSystem(url)

    async def process(
        self,
        event: AstrMessageEvent,
    ) -> AsyncGenerator[None, None]:
        result = event.get_result()
        if result is None or not result.chain:
            return

        if result.result_content_type == ResultContentType.STREAMING_RESULT:
            return

        is_stream = result.result_content_type == ResultContentType.STREAMING_FINISH

        # 回复时检查内容安全
        if (
            self.content_safe_check_reply
            and self.content_safe_check_stage
            and result.is_llm_result()
            and not is_stream  # 流式输出不检查内容安全
        ):
            text = ""
            for comp in result.chain:
                if isinstance(comp, Plain):
                    text += comp.text

            if isinstance(self.content_safe_check_stage, ContentSafetyCheckStage):
                was_stopped = event.is_stopped()
                was_force_stopped = bool(getattr(event, "_force_stopped", False))
                async for _ in self.content_safe_check_stage.process(
                    event,
                    check_text=text,
                ):
                    yield
                newly_stopped = event.is_stopped() and not was_stopped
                newly_force_stopped = (
                    bool(getattr(event, "_force_stopped", False))
                    and not was_force_stopped
                )
                if event.get_result() is None or newly_stopped or newly_force_stopped:
                    return

        # 发送消息前事件钩子
        handlers = star_handlers_registry.get_handlers_by_event_type(
            EventType.OnDecoratingResultEvent,
            plugins_name=event.plugins_name,
        )
        for handler in handlers:
            hook_was_stopped = event.is_stopped()
            hook_was_force_stopped = bool(getattr(event, "_force_stopped", False))
            try:
                logger.debug(
                    f"hook(on_decorating_result) -> {star_map[handler.handler_module_path].name} - {handler.handler_name}",
                )
                if is_stream:
                    logger.warning(
                        "Plugins that depend on the pre-send event hook may not work "
                        "correctly when streaming output is enabled.",
                    )
                owner = star_map[handler.handler_module_path]
                call = PluginInvocation(owner.plugin_id, handler.handler_name, owner)
                with call, call.scope():
                    await handler.handler(event)

                if (result := event.get_result()) is None or not result.chain:
                    logger.debug(
                        "hook(on_decorating_result) -> "
                        f"{star_map[handler.handler_module_path].name} - "
                        f"{handler.handler_name} cleared the message result.",
                    )
            except BaseException:
                logger.error(traceback.format_exc())

            if (event.is_stopped() and not hook_was_stopped) or (
                bool(getattr(event, "_force_stopped", False))
                and not hook_was_force_stopped
            ):
                logger.info(
                    f"{star_map[handler.handler_module_path].name} - "
                    f"{handler.handler_name} stopped event propagation.",
                )
                if hasattr(event, "clear_result"):
                    event.clear_result()
                return

        # 流式输出不执行下面的逻辑
        if is_stream:
            return

        # 需要再获取一次。插件可能直接对 chain 进行了替换。
        result = event.get_result()
        if result is None:
            return

        if len(result.chain) > 0:
            # 回复前缀
            if self.reply_prefix:
                for comp in result.chain:
                    if isinstance(comp, Plain):
                        comp.text = self.reply_prefix + comp.text
                        break

            # 分段回复
            if self.enable_segmented_reply and event.get_platform_name() not in [
                "qq_official_webhook",
                "weixin_official_account",
                "dingtalk",
            ]:
                if (
                    self.only_llm_result and result.is_model_result()
                ) or not self.only_llm_result:
                    new_chain = []
                    for comp in result.chain:
                        if isinstance(comp, Plain):
                            if len(comp.text) > self.words_count_threshold:
                                # 不分段回复
                                new_chain.append(comp)
                                continue

                            # 根据 split_mode 选择分段方式
                            if self.split_mode == "words":
                                split_response = self._split_text_by_words(comp.text)
                            else:  # regex 模式
                                try:
                                    pattern = re.compile(
                                        self.regex, re.DOTALL | re.MULTILINE
                                    )
                                    # Preserve single-group extraction. With multiple
                                    # groups findall returns tuples, not reply text.
                                    if pattern.groups > 1:
                                        split_response = [
                                            match.group(0)
                                            for match in pattern.finditer(comp.text)
                                            if match.end() > match.start()
                                        ]
                                    else:
                                        split_response = pattern.findall(comp.text)
                                except re.error:
                                    logger.error(
                                        "Invalid segmented-reply regular expression; "
                                        "using the default segmentation method: "
                                        f"{traceback.format_exc()}",
                                    )
                                    split_response = re.findall(
                                        r".*?[。？！~…]+|.+$",
                                        comp.text,
                                        re.DOTALL | re.MULTILINE,
                                    )

                            if not split_response:
                                new_chain.append(comp)
                                continue
                            for seg in split_response:
                                if self.content_cleanup_rule:
                                    try:
                                        seg = re.sub(self.content_cleanup_rule, "", seg)
                                    except re.error:
                                        logger.error(
                                            "The segmented-reply filter expression "
                                            "failed, so the text could not be filtered: "
                                            f"{traceback.format_exc()}"
                                        )
                                        self.content_cleanup_rule = None
                                seg = seg.strip()
                                if seg:
                                    new_chain.append(Plain(seg))
                        else:
                            # 非 Plain 类型的消息段不分段
                            new_chain.append(comp)
                    result.chain = new_chain

            # TTS
            context = self.ctx.plugin_manager.context
            tts_provider = await context.get_using_tts_provider_async(
                event.unified_msg_origin,
            )

            should_tts = (
                bool(
                    context.get_config(umo=event.unified_msg_origin)[
                        "provider_tts_settings"
                    ]["enable"]
                )
                and result.is_llm_result()
                and random.random() <= self.tts_trigger_probability
                and tts_provider
            )
            if should_tts and not tts_provider:
                logger.warning(
                    f"Session {event.unified_msg_origin} has no text-to-speech "
                    "provider configured.",
                )

            show_reasoning = self.show_reasoning
            if (enable_reasoning := event.get_extra("enable_reasoning")) is not None:
                show_reasoning = bool(enable_reasoning)

            if (
                not should_tts
                and show_reasoning
                and event.get_extra("_llm_reasoning_content")
            ):
                # inject reasoning content to chain
                reasoning_content = str(event.get_extra("_llm_reasoning_content"))
                if event.get_platform_name() == "webchat":
                    # Deliver reasoning with the reply, outside its plain-text segments.
                    event.set_extra("_webchat_pending_reasoning", reasoning_content)
                elif event.get_platform_name() == "lark":
                    result.chain.insert(
                        0,
                        Json(
                            data={
                                "type": "lark_collapsible_panel_reasoning",
                                "title": "💭 Thinking",
                                "expanded": False,
                                "content": reasoning_content,
                            },
                        ),
                    )
                else:
                    result.chain.insert(
                        0,
                        Plain(
                            translate(
                                "reasoning",
                                get_config_locale(self.ctx.astrbot_config),
                                content=reasoning_content,
                            )
                        ),
                    )

            dual_audio_indices: set[int] = set()
            tts_failed = False
            if should_tts and tts_provider:
                dual_output = self.ctx.astrbot_config["provider_tts_settings"][
                    "dual_output"
                ]
                new_chain = []
                for comp in result.chain:
                    if isinstance(comp, Plain) and len(comp.text) > 1:
                        try:
                            logger.info(f"TTS request: {comp.text}")
                            audio_path = await tts_provider.get_audio(comp.text)
                            logger.info(f"TTS result: {audio_path}")
                            if not audio_path:
                                tts_failed = True
                                logger.error(
                                    "Failed to convert the message segment to speech "
                                    f"because no TTS audio file was found: {comp.text}",
                                )
                                new_chain.append(comp)
                                continue

                            use_file_service = self.ctx.astrbot_config[
                                "provider_tts_settings"
                            ]["use_file_service"]
                            callback_api_base = self.ctx.astrbot_config[
                                "callback_api_base"
                            ]

                            url = None
                            if use_file_service and callback_api_base:
                                token = await file_token_service.register_file(
                                    audio_path,
                                )
                                url = f"{callback_api_base}/api/file/{token}"
                                logger.debug(f"Registered: {url}")

                            new_chain.append(
                                Record(
                                    file=url or audio_path,
                                    url=url or audio_path,
                                    text=comp.text,
                                ),
                            )
                            if dual_output:
                                dual_audio_indices.add(len(new_chain) - 1)
                                new_chain.append(comp)
                        except Exception:
                            tts_failed = True
                            logger.error(traceback.format_exc())
                            logger.error("TTS failed; sending text instead.")
                            new_chain.append(comp)
                    else:
                        new_chain.append(comp)
                result.chain = new_chain

            # 文本转图片
            use_t2i = (
                self.ctx.astrbot_config["t2i"]
                if result.use_t2i_ is None
                else result.use_t2i_
            )
            # Leave the fallback text intact if any segment failed to synthesize.
            has_dual_output = bool(dual_audio_indices)
            if use_t2i and not tts_failed and (not should_tts or has_dual_output):
                dual_platform = event.get_platform_name() if has_dual_output else None
                timeout = (
                    _DUAL_OUTPUT_RENDER_TIMEOUT
                    if has_dual_output and self.t2i_use_network
                    else None
                )

                # Only generated audio belongs to a text run. Attachments separate runs.
                blocks = groupby(
                    enumerate(result.chain),
                    key=lambda item: (
                        item[0] in dual_audio_indices or isinstance(item[1], Plain)
                    ),
                )
                new_chain = []
                rendered_records: list[Record] = []
                try:
                    async with asyncio.timeout(timeout):
                        for is_text, group in blocks:
                            if not is_text:
                                if not has_dual_output:
                                    break
                                new_chain.extend(comp for _, comp in group)
                                continue
                            block = [comp for _, comp in group]
                            text = "".join(
                                "\n\n" + c.text for c in block if isinstance(c, Plain)
                            )
                            image = await self._render_text_image(
                                text, dual_output_platform=dual_platform
                            )
                            if image is None:
                                new_chain.extend(block)
                                continue
                            if not has_dual_output:
                                result.chain = [image]
                                break
                            records = [c for c in block if isinstance(c, Record)]
                            rendered_records.extend(records)
                            new_chain.extend(records)
                            new_chain.append(image)
                except TimeoutError:
                    logger.warning(
                        "Text-to-image rendering timed out. Keeping the original reply."
                    )
                    if not has_dual_output:
                        return
                except Exception:
                    logger.exception(
                        "Text-to-image conversion failed. Keeping the original reply."
                    )
                    if not has_dual_output:
                        return
                else:
                    if has_dual_output:
                        # An empty KOOK title exposes the generated filename.
                        if dual_platform == "kook":
                            for record in rendered_records:
                                record.text = "Voice"
                        result.chain = new_chain

            # 触发转发消息
            if event.get_platform_name() == "aiocqhttp":
                word_cnt = 0
                for comp in result.chain:
                    if isinstance(comp, Plain):
                        word_cnt += len(comp.text)
                if word_cnt > self.forward_threshold:
                    node = Node(
                        uin=event.get_self_id(),
                        name="AstrBot",
                        content=[*result.chain],
                    )
                    result.chain = [node]

            # at 回复 / 引用回复仅适用于纯文本或图文消息
            can_decorate = all(
                isinstance(item, (Plain, Image)) for item in result.chain
            )
            if can_decorate:
                # at 回复
                if (
                    self.reply_with_mention
                    and event.get_message_type() != MessageType.FRIEND_MESSAGE
                ):
                    result.chain.insert(
                        0,
                        At(qq=event.get_sender_id(), name=event.get_sender_name()),
                    )
                    if len(result.chain) > 1 and isinstance(result.chain[1], Plain):
                        result.chain[1].text = "\n" + result.chain[1].text

                # 引用回复
                if self.reply_with_quote:
                    result.chain.insert(0, Reply(id=event.message_obj.message_id))
