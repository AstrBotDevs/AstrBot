import typing as T
from collections.abc import Mapping
from typing import override

import astrbot.core.message.components as Comp
from astrbot.core import astrbot_config, logger, sp
from astrbot.core.i18n import get_config_locale, translate
from astrbot.core.message.message_event_result import MessageChain
from astrbot.core.provider.entities import (
    LLMResponse,
    ProviderRequest,
)
from astrbot.core.utils.media_utils import MediaResolver

from ...hooks import BaseAgentRunHooks
from ...response import AgentResponseData
from ...run_context import ContextWrapper, TContext
from ..base import AgentResponse, AgentState, BaseAgentRunner
from .dify_api_client import DifyAPIClient


class DifyAgentRunner(BaseAgentRunner[TContext]):
    """Dify Agent Runner"""

    @override
    async def reset(
        self,
        request: ProviderRequest,
        run_context: ContextWrapper[TContext],
        agent_hooks: BaseAgentRunHooks[TContext],
        provider_config: dict,
        **kwargs: T.Any,
    ) -> None:
        self.req = request
        self.streaming = kwargs.get("streaming", False)
        self.final_llm_resp = None
        self._state = AgentState.IDLE
        self.agent_hooks = agent_hooks
        self.run_context = run_context

        self.api_key = provider_config.get("dify_api_key", "")
        self.api_base = provider_config.get("dify_api_base", "https://api.dify.ai/v1")
        self.api_type = provider_config.get("dify_api_type", "chat")
        self.workflow_output_key = provider_config.get(
            "dify_workflow_output_key",
            "astrbot_wf_output",
        )
        self.dify_query_input_key = provider_config.get(
            "dify_query_input_key",
            "astrbot_text_query",
        )
        self.variables: dict = provider_config.get("variables", {}) or {}
        self.timeout = provider_config.get("timeout", 60)
        if isinstance(self.timeout, str):
            self.timeout = int(self.timeout)

        self.api_client = DifyAPIClient(self.api_key, self.api_base)

    @override
    async def step(self):
        """
        执行 Dify Agent 的一个步骤
        """
        if not self.req:
            raise ValueError("Request is not set. Please call reset() first.")

        if self._state == AgentState.IDLE:
            try:
                await self.agent_hooks.on_agent_begin(self.run_context)
            except Exception as e:
                logger.error(f"Error in on_agent_begin hook: {e}", exc_info=True)

        # 开始处理，转换到运行状态
        self._transition_state(AgentState.RUNNING)

        try:
            # 执行 Dify 请求并处理结果
            async for response in self._execute_dify_request():
                yield response
        except Exception as e:
            logger.error(f"Dify 请求失败：{str(e)}")
            self._transition_state(AgentState.ERROR)
            self.final_llm_resp = LLMResponse(
                role="err", completion_text=f"Dify 请求失败：{str(e)}"
            )
            yield AgentResponse(
                type="err",
                data=AgentResponseData(
                    chain=MessageChain().message(f"Dify 请求失败：{str(e)}")
                ),
            )
        finally:
            await self.api_client.close()

    @override
    async def step_until_done(
        self, max_step: int = 128
    ) -> T.AsyncGenerator[AgentResponse, None]:
        while not self.done():
            async for resp in self.step():
                yield resp

    async def _upload_image_for_dify(
        self,
        image_url: str,
        session_id: str,
    ) -> dict[str, str] | None:
        image_data = await MediaResolver(
            image_url,
            media_type="image",
        ).to_base64_data(strict=True)
        if image_data is None:
            logger.warning("Dify 图片预处理结果为空，将忽略。")
            return None

        image_extension = image_data.mime_type.split("/", 1)[-1] or "png"
        if image_extension == "jpeg":
            image_extension = "jpg"

        file_response = await self.api_client.file_upload(
            file_data=image_data.to_bytes(),
            user=session_id,
            mime_type=image_data.mime_type,
            file_name=f"image.{image_extension}",
        )
        logger.debug(f"Dify 上传图片响应：{file_response}")
        if "id" not in file_response:
            logger.warning(
                f"上传图片后得到未知的 Dify 响应：{file_response}，图片将忽略。"
            )
            return None

        return {
            "type": "image",
            "transfer_method": "local_file",
            "upload_file_id": file_response["id"],
        }

    async def _execute_dify_request(self):
        """执行 Dify 请求的核心逻辑"""
        prompt = self.req.prompt or ""
        session_id = self.req.session_id or "unknown"
        image_urls = self.req.image_urls or []
        system_prompt = self.req.system_prompt

        conversation_id = await sp.get_async(
            scope="umo",
            scope_id=session_id,
            key="dify_conversation_id",
            default="",
        )
        result = ""
        agent_message_texts: dict[str, str] = {}

        # 处理图片上传
        files_payload = []
        for image_url in image_urls:
            try:
                image_payload = await self._upload_image_for_dify(image_url, session_id)
            except Exception as e:
                logger.warning(f"上传图片失败：{e}")
                continue
            if image_payload:
                files_payload.append(image_payload)

        # 获得会话变量
        payload_vars = self.variables.copy()
        # 动态变量
        session_var = await sp.get_async(
            scope="umo",
            scope_id=session_id,
            key="session_variables",
            default={},
        )
        payload_vars.update(session_var)
        payload_vars["system_prompt"] = system_prompt

        # 处理不同的 API 类型
        match self.api_type:
            case "chat" | "agent" | "chatflow":
                if not prompt:
                    locale = get_config_locale(astrbot_config)
                    agent_ctx = getattr(self, "run_context", None)
                    ctx_obj = getattr(agent_ctx, "context", None)
                    ctx = getattr(ctx_obj, "context", None)
                    event = getattr(ctx_obj, "event", None)
                    if ctx is not None and hasattr(ctx, "get_config"):
                        umo = getattr(event, "unified_msg_origin", None)
                        cfg = ctx.get_config(umo=umo)
                        if isinstance(cfg, Mapping):
                            locale = get_config_locale(cfg)
                    prompt = translate("dify_image_default_prompt", locale=locale)

                async for chunk in self.api_client.chat_messages(
                    inputs={
                        **payload_vars,
                    },
                    query=prompt,
                    user=session_id,
                    conversation_id=conversation_id,
                    files=files_payload,
                    timeout=self.timeout,
                ):
                    logger.debug(f"dify resp chunk: {chunk}")
                    if chunk["event"] == "message" or chunk["event"] == "agent_message":
                        answer = chunk["answer"]
                        message_id = chunk.get("message_id", "")
                        if chunk["event"] == "agent_message":
                            agent_message_texts[message_id] = (
                                agent_message_texts.get(message_id, "") + answer
                            )
                        else:
                            # Agent deltas may include process text before the final
                            # answer. Remove only the longest suffix/prefix overlap
                            # with the closing message; preserve same-event deltas.
                            streamed_text = agent_message_texts.pop(message_id, "")
                            for overlap in range(
                                min(len(streamed_text), len(answer)), 0, -1
                            ):
                                if streamed_text.endswith(answer[:overlap]):
                                    answer = answer[overlap:]
                                    break
                        result += answer
                        if not conversation_id:
                            await sp.put_async(
                                scope="umo",
                                scope_id=session_id,
                                key="dify_conversation_id",
                                value=chunk["conversation_id"],
                            )
                            conversation_id = chunk["conversation_id"]

                        # 如果是流式响应，发送增量数据
                        if self.streaming and answer:
                            yield AgentResponse(
                                type="streaming_delta",
                                data=AgentResponseData(
                                    chain=MessageChain().message(answer)
                                ),
                            )
                    elif chunk["event"] == "message_end":
                        logger.debug("Dify message end")
                        break
                    elif chunk["event"] == "error":
                        logger.error(f"Dify 出现错误：{chunk}")
                        raise Exception(
                            f"Dify 出现错误 status: {chunk['status']} message: {chunk['message']}"
                        )

            case "workflow":
                async for chunk in self.api_client.workflow_run(
                    inputs={
                        self.dify_query_input_key: prompt,
                        "astrbot_session_id": session_id,
                        **payload_vars,
                    },
                    user=session_id,
                    files=files_payload,
                    timeout=self.timeout,
                ):
                    logger.debug(f"dify workflow resp chunk: {chunk}")
                    match chunk["event"]:
                        case "error":
                            logger.error(
                                f"Dify workflow error (status: {chunk.get('status')}, "
                                f"code: {chunk.get('code')}): "
                                f"{chunk.get('message') or 'No error details provided.'}"
                            )
                            raise Exception(
                                "Dify workflow execution failed. Please contact the administrator."
                            )
                        case "workflow_started":
                            logger.info(
                                f"Dify 工作流(ID: {chunk['workflow_run_id']})开始运行。"
                            )
                        case "node_finished":
                            logger.debug(
                                f"Dify 工作流节点(ID: {chunk['data']['node_id']} Title: {chunk['data'].get('title', '')})运行结束。"
                            )
                        case "text_chunk":
                            if self.streaming and chunk["data"]["text"]:
                                yield AgentResponse(
                                    type="streaming_delta",
                                    data=AgentResponseData(
                                        chain=MessageChain().message(
                                            chunk["data"]["text"]
                                        )
                                    ),
                                )
                        case "workflow_finished":
                            logger.info(
                                f"Dify 工作流(ID: {chunk['workflow_run_id']})运行结束"
                            )
                            logger.debug(f"Dify 工作流结果：{chunk}")
                            status = chunk["data"].get("status")
                            if chunk["data"].get("error") or status not in (
                                "succeeded",
                                "partial-succeeded",
                            ):
                                logger.error(
                                    f"Dify workflow failed (status: {status}): "
                                    f"{chunk['data'].get('error') or 'No error details provided.'}"
                                )
                                raise Exception(
                                    "Dify workflow execution failed. Please contact the administrator."
                                )
                            if self.workflow_output_key not in chunk["data"]["outputs"]:
                                raise Exception(
                                    f"Dify 工作流的输出不包含指定的键名：{self.workflow_output_key}"
                                )
                            result = chunk
                if not result:
                    raise Exception(
                        "Dify workflow stream ended without a successful workflow_finished event."
                    )
            case _:
                raise Exception(f"未知的 Dify API 类型：{self.api_type}")

        if not result:
            logger.warning("Dify 请求结果为空，请查看 Debug 日志。")

        # 解析结果
        chain = await self.parse_dify_result(result)

        # 创建最终响应
        self.final_llm_resp = LLMResponse(role="assistant", result_chain=chain)
        self._transition_state(AgentState.DONE)

        if self.final_llm_resp.role == "assistant":
            try:
                await self.agent_hooks.on_llm_response(
                    self.run_context, self.final_llm_resp
                )
            except Exception as e:
                logger.error(f"Error in on_llm_response hook: {e}", exc_info=True)
        try:
            await self.agent_hooks.on_agent_done(self.run_context, self.final_llm_resp)
        except Exception as e:
            logger.error(f"Error in on_agent_done hook: {e}", exc_info=True)

        # 返回最终结果
        yield AgentResponse(
            type="llm_result",
            data=AgentResponseData(chain=chain),
        )

    async def parse_dify_result(self, chunk: dict | str) -> MessageChain:
        """解析 Dify 的响应结果"""
        if isinstance(chunk, str):
            # Chat
            return MessageChain(chain=[Comp.Plain(chunk)])

        async def parse_file(item: dict):
            match item["type"]:
                case "image":
                    return Comp.Image(file=item["url"], url=item["url"])
                case "audio":
                    audio_path = await MediaResolver(
                        item["url"],
                        media_type="audio",
                        default_suffix=".wav",
                    ).to_path(target_format="wav")
                    return Comp.Record(file=audio_path, url=audio_path)
                case "video":
                    return Comp.Video(file=item["url"])
                case _:
                    return Comp.File(name=item["filename"], file=item["url"])

        output = chunk["data"]["outputs"][self.workflow_output_key]
        chains = []
        if isinstance(output, str):
            # 纯文本输出
            chains.append(Comp.Plain(output))
        elif isinstance(output, list):
            # 主要适配 Dify 的 HTTP 请求结点的多模态输出
            for item in output:
                # handle Array[File]
                if (
                    not isinstance(item, dict)
                    or item.get("dify_model_identity", "") != "__dify__file__"
                ):
                    chains.append(Comp.Plain(str(output)))
                    break
        else:
            chains.append(Comp.Plain(str(output)))

        # scan file
        files = chunk["data"].get("files", [])
        for item in files:
            comp = await parse_file(item)
            chains.append(comp)

        return MessageChain(chain=chains)

    @override
    def done(self) -> bool:
        """检查 Agent 是否已完成工作"""
        return self._state in (AgentState.DONE, AgentState.ERROR)

    @override
    def get_final_llm_resp(self) -> LLMResponse | None:
        return self.final_llm_resp
