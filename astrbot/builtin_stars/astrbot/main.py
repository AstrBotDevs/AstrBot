import copy
import traceback
from asyncio import QueueFull
from collections.abc import Iterable
from sys import maxsize

import astrbot.api.message_components as Comp
from astrbot.api import star
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.message_components import Image, Json, Plain
from astrbot.api.provider import LLMResponse, ProviderRequest
from astrbot.core import logger
from astrbot.core.agent_input import matches_provider_wake_prefix
from astrbot.core.event_queue import EventQueue, EventQueueUnavailable
from astrbot.core.message.message_event_result import MessageChain
from astrbot.core.platform.message_type import MessageType
from astrbot.core.utils.session_waiter import (
    DefaultSessionFilter,
    SessionController,
    SessionWaiter,
)

from .group_chat_context import GroupChatContext
from .i18n import MESSAGES


def _iter_message_components(event: AstrMessageEvent):
    messages = getattr(getattr(event, "message_obj", None), "message", None)
    if not isinstance(messages, Iterable) or isinstance(messages, (str, bytes)):
        return ()
    return tuple(messages)


class Main(star.Star):
    def __init__(self, context: star.Context) -> None:
        self.context = context
        self.group_chat_context = None
        try:
            self.group_chat_context = GroupChatContext(
                self.context.astrbot_config_mgr,
                self.context,
            )
            context.conversation_manager.on_current_conversation_deleted = (
                self.group_chat_context.clear_session
            )
            context.conversation_manager.on_platform_conversations_deleted = (
                self.group_chat_context.clear_platform
            )
        except BaseException as e:
            logger.error(f"group chat context init failed: {e}")

    async def terminate(self) -> None:
        manager = self.context.conversation_manager
        if (
            self.group_chat_context
            and manager.on_current_conversation_deleted
            == self.group_chat_context.clear_session
        ):
            manager.on_current_conversation_deleted = None
            manager.on_platform_conversations_deleted = None

    @filter.event_message_type(filter.EventMessageType.ALL, priority=maxsize - 1)
    async def handle_empty_mention(self, event: AstrMessageEvent):
        """处理只有一个 @ 或仅有唤醒前缀的消息，并等待用户下一条内容。"""
        try:
            # Ignore empty text segments for detection without changing the event.
            messages = [
                message
                for message in event.get_messages()
                if not (isinstance(message, Comp.Plain) and not message.text.strip())
            ]
            cfg = self.context.get_config(umo=event.unified_msg_origin)
            p_settings = cfg["platform_settings"]
            wake_prefix = cfg.get("wake_prefix", [])
            if len(messages) != 1:
                return

            is_empty_mention = (
                isinstance(messages[0], Comp.At)
                and str(messages[0].qq) == str(event.get_self_id())
                and p_settings.get("empty_mention_waiting", True)
            )
            is_wake_prefix_only = (
                isinstance(messages[0], Comp.Plain)
                and messages[0].text.strip() in wake_prefix
            )

            if not (is_empty_mention or is_wake_prefix_only):
                return

            messages_i18n = MESSAGES["zh-CN"]

            provider_wake_prefix = cfg.get("provider_settings", {}).get(
                "wake_prefix", ""
            )
            for prefix in wake_prefix:
                provider_wake_prefix = provider_wake_prefix.removeprefix(prefix)
            should_reply = p_settings.get(
                "empty_mention_waiting_need_reply", True
            ) and matches_provider_wake_prefix(event, provider_wake_prefix)
            prepare_group_context = (
                should_reply
                and self.group_chat_context is not None
                and cfg["provider_ltm_settings"]["group_icl_enable"]
                and event.get_message_type() == MessageType.GROUP_MESSAGE
            )
            group_context_recorded = False
            pending_follow_up: AstrMessageEvent | None = None
            queue = self.context.get_event_queue()

            def enqueue_follow_up(replay: AstrMessageEvent) -> None:
                try:
                    queue.put_nowait(replay)
                except QueueFull:
                    replay.discard_before_pipeline("queue_full")
                except EventQueueUnavailable as exc:
                    replay.discard_before_pipeline(str(exc), status="cancelled")

            async def empty_mention_waiter(
                controller: SessionController,
                event: AstrMessageEvent,
            ) -> None:
                nonlocal pending_follow_up
                if not event.message_str or not event.message_str.strip():
                    return
                event.message_obj.message.insert(
                    0,
                    Comp.At(qq=event.get_self_id(), name=event.get_self_id()),
                )
                new_event = copy.copy(event)
                # Let the second pass recognize the mention we just added.
                new_event.is_wake = False
                new_event.is_at_or_wake_command = False
                new_event._extras = dict(event.get_extra())
                if prepare_group_context:
                    pending_follow_up = new_event
                else:
                    enqueue_follow_up(new_event)
                event.stop_event()
                controller.stop()

            waiter = SessionWaiter(
                DefaultSessionFilter(), event.unified_msg_origin, False
            )
            parked = False
            try:
                # A queued follow-up can run at the first yield.
                completion = waiter.start_wait(empty_mention_waiter, timeout=60)
                if should_reply:
                    try:
                        messages_i18n = MESSAGES.get(
                            await self.context.get_locale(event.unified_msg_origin),
                            messages_i18n,
                        )
                        # Record the mention before letting newer messages through.
                        if prepare_group_context and self.group_chat_context:
                            try:
                                await self.group_chat_context.handle_message(event)
                                group_context_recorded = True
                            except Exception as e:
                                logger.error(f"group chat context: {e}")
                        curr_cid = await self.context.conversation_manager.get_curr_conversation_id(
                            event.unified_msg_origin,
                        )
                        conversation = None

                        if curr_cid:
                            conversation = await self.context.conversation_manager.get_conversation(
                                event.unified_msg_origin,
                                curr_cid,
                            )
                        else:
                            curr_cid = await self.context.conversation_manager.new_conversation(
                                event.unified_msg_origin,
                                platform_id=event.get_platform_id(),
                            )

                        request = event.request_llm(
                            prompt=messages_i18n["empty_mention_prompt"],
                            session_id=curr_cid,
                            contexts=[],
                            system_prompt="",
                            conversation=conversation,
                        )
                        if group_context_recorded and self.group_chat_context:
                            try:
                                # Take the greeting's history before replaying the
                                # follow-up, which also uses the group context.
                                await self.group_chat_context.on_req_llm(event, request)
                                event.set_extra("_empty_mention_context_prepared", True)
                            except Exception as e:
                                logger.error(f"group chat context: {e}")
                        reply = request
                    except Exception as e:
                        logger.error(f"LLM response failed: {e!s}")
                        reply = event.plain_result(messages_i18n["empty_mention"])
                    finally:
                        prepare_group_context = False
                        if pending_follow_up is not None:
                            enqueue_follow_up(pending_follow_up)
                    yield reply
                if isinstance(queue, EventQueue) and not completion.done():
                    # The next message must run through the pipeline to trigger us,
                    # even when this platform (or the entire bus) has only one slot.
                    try:
                        queue.park_follow_up(
                            event.get_platform_id(), completion, waiter.close
                        )
                        parked = True
                    except EventQueueUnavailable as exc:
                        logger.warning(
                            "Cannot wait for empty-mention follow-up: %s", exc
                        )
                        event.trace.record("follow_up_rejected", reason=str(exc))
                else:
                    await completion
            except TimeoutError:
                pass
            except Exception as e:
                yield event.plain_result(messages_i18n["error"].format(detail=str(e)))
            finally:
                if not parked:
                    waiter.close()
                event.stop_event()
        except Exception as e:
            logger.error("handle_empty_mention error: " + str(e))

    def group_context_enabled(self, event: AstrMessageEvent):
        group_context_settings = self.context.get_config(umo=event.unified_msg_origin)[
            "provider_ltm_settings"
        ]
        return (
            group_context_settings["group_icl_enable"]
            or group_context_settings["active_reply"]["enable"]
        )

    @filter.event_message_type(
        filter.EventMessageType.GROUP_MESSAGE,
        priority=maxsize - 2,
    )
    async def persist_group_message(self, event: AstrMessageEvent) -> None:
        """Persist an incoming message for an enabled group session.

        Args:
            event: Current platform message event.
        """
        if (
            event.get_message_type() != MessageType.GROUP_MESSAGE
            or event.get_platform_name() == "webchat"
        ):
            return

        settings = self.context.get_config(umo=event.unified_msg_origin).get(
            "provider_ltm_settings",
            {},
        )
        if not settings.get("group_message_history_enable", False):
            return

        try:
            max_messages = max(
                1,
                int(settings.get("group_message_history_max_cnt", 700)),
            )
        except (TypeError, ValueError):
            max_messages = 700

        try:
            history = await self.context.message_history_manager.insert_message_chain(
                platform_id=event.get_platform_id(),
                user_id=event.unified_msg_origin,
                message_chain=MessageChain(chain=list(event.get_messages())),
                role="user",
                sender_id=event.get_sender_id(),
                sender_name=event.get_sender_name(),
                max_messages=max_messages,
            )
            if history and history.id is not None:
                event.set_extra("_current_platform_message_history_id", history.id)
        except Exception:
            logger.exception("Failed to persist an incoming group message.")

    @filter.event_message_type(
        filter.EventMessageType.GROUP_MESSAGE,
        priority=maxsize - 2,
    )
    async def on_message(self, event: AstrMessageEvent):
        """群聊上下文感知"""
        message_components = _iter_message_components(event)
        has_context_content = False
        for comp in message_components:
            if isinstance(comp, Plain | Image | Json):
                has_context_content = True
                break

        group_context_enabled = False
        if self.group_chat_context:
            try:
                group_context_enabled = self.group_context_enabled(event)
            except BaseException as e:
                logger.error(f"group chat context: {e}")

        if group_context_enabled and self.group_chat_context and has_context_content:
            need_active = await self.group_chat_context.need_active_reply(event)

            group_icl_enable = self.context.get_config(umo=event.unified_msg_origin)[
                "provider_ltm_settings"
            ]["group_icl_enable"]
            if group_icl_enable:
                # Skip recording if a command handler matched (e.g. /reset,
                # /help, /new). Slash commands are bot instructions, not group
                # chat context that should be injected into future LLM requests.
                if not event.get_extra("handlers_parsed_params", {}):
                    try:
                        await self.group_chat_context.handle_message(event)
                    except BaseException as e:
                        logger.error(e)

            if need_active:
                provider = await self.context.get_using_provider_async(
                    event.unified_msg_origin
                )
                if not provider:
                    logger.error("未找到任何 LLM 提供商。请先配置。无法主动回复")
                    return
                try:
                    session_curr_cid = await self.context.conversation_manager.get_curr_conversation_id(
                        event.unified_msg_origin,
                    )

                    if not session_curr_cid:
                        logger.error(
                            "No active conversation is available for proactive replies. "
                            "Disable Isolate Conversation in Config -> Platforms & Messages "
                            "-> General, then use /new to create a conversation.",
                        )
                        return

                    conv = await self.context.conversation_manager.get_conversation(
                        event.unified_msg_origin,
                        session_curr_cid,
                    )

                    if not conv:
                        logger.error("未找到对话，无法主动回复")
                        return

                    prompt = event.message_str
                    image_urls = []
                    for comp in message_components:
                        if isinstance(comp, Image):
                            try:
                                image_urls.append(await comp.convert_to_file_path())
                            except Exception:
                                logger.exception("主动回复处理图片失败")

                    yield event.request_llm(
                        prompt=prompt,
                        session_id=event.session_id,
                        image_urls=image_urls,
                        conversation=conv,
                    )
                except BaseException as e:
                    logger.error(traceback.format_exc())
                    logger.error(f"主动回复失败: {e}")

    @filter.on_llm_response()
    async def persist_llm_response(
        self,
        event: AstrMessageEvent,
        response: LLMResponse,
    ) -> None:
        """Persist the final LLM response for an enabled group session.

        Args:
            event: Current platform message event.
            response: Complete response produced when the agent finishes.
        """
        if (
            event.get_message_type() != MessageType.GROUP_MESSAGE
            or event.get_platform_name() == "webchat"
        ):
            return

        settings = self.context.get_config(umo=event.unified_msg_origin).get(
            "provider_ltm_settings",
            {},
        )
        if not settings.get("group_message_history_enable", False):
            return

        chain = response.result_chain
        if not chain and response.completion_text:
            chain = MessageChain().message(response.completion_text)
        if not chain or not chain.chain:
            return

        try:
            max_messages = max(
                1,
                int(settings.get("group_message_history_max_cnt", 700)),
            )
        except (TypeError, ValueError):
            max_messages = 700

        try:
            await self.context.message_history_manager.insert_message_chain(
                platform_id=event.get_platform_id(),
                user_id=event.unified_msg_origin,
                message_chain=chain,
                role="bot",
                sender_id=event.get_self_id() or "bot",
                sender_name="bot",
                max_messages=max_messages,
            )
        except Exception:
            logger.exception("Failed to persist an outgoing group message.")

    @filter.on_llm_request()
    async def decorate_llm_req(
        self, event: AstrMessageEvent, req: ProviderRequest
    ) -> None:
        """在请求 LLM 前注入人格信息、Identifier、时间、回复内容等 System Prompt"""
        if event.get_extra("_empty_mention_context_prepared", False):
            return
        if self.group_chat_context and self.group_context_enabled(event):
            try:
                await self.group_chat_context.on_req_llm(event, req)
            except BaseException as e:
                logger.error(f"group chat context: {e}")

    @filter.after_message_sent()
    async def after_message_sent(self, event: AstrMessageEvent) -> None:
        """消息发送后处理"""
        if self.group_chat_context and self.group_context_enabled(event):
            try:
                clean_session = event.get_extra("_clean_group_context_session", False)
                if clean_session:
                    await self.group_chat_context.remove_session(event)
            except Exception as e:
                logger.error(f"group chat context: {e}")
