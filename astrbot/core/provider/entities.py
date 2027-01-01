from __future__ import annotations

import enum
import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal, TypeAlias

from deprecated import deprecated

import astrbot.core.message.components as Comp
from astrbot import logger
from astrbot.core.agent.message import (
    AssistantMessageSegment,
    ContentPart,
    ThinkPart,
    ToolCall,
    ToolCallMessageSegment,
)
from astrbot.core.agent.prompt import PromptSection, SystemPrompt
from astrbot.core.agent.tool import ToolSet
from astrbot.core.db.po import Conversation
from astrbot.core.message.message_event_result import MessageChain
from astrbot.core.utils.media_utils import (
    MediaResolver,
    is_recoverable_image_error,
    resolve_image_ref_to_base64_data,
)

if TYPE_CHECKING:
    from anthropic.types import Message as AnthropicMessage
    from google.genai.types import GenerateContentResponse
    from openai.types.chat.chat_completion import ChatCompletion
    from openai.types.responses import Response


class ProviderType(enum.Enum):
    CHAT_COMPLETION = "chat_completion"
    SPEECH_TO_TEXT = "speech_to_text"
    TEXT_TO_SPEECH = "text_to_speech"
    EMBEDDING = "embedding"
    RERANK = "rerank"
    DECISION = "decision"


@dataclass(frozen=True, slots=True)
class DecisionChoiceQuestion:
    """A decision question with a fixed set of choices.

    Attributes:
        instructions: The question or instruction evaluated by the model. Providers
            that support it also accept explicit DecisionInput content.
        criteria: Mapping of option IDs to descriptions. At least two entries are required.
    """

    instructions: str | DecisionInput
    criteria: Mapping[str, str]


@dataclass(frozen=True, slots=True)
class DecisionBooleanQuestion:
    """A decision question that asks for the probability of a statement being true.

    Attributes:
        instructions: The statement or question evaluated by the model. Providers
            that support it also accept explicit DecisionInput content.
        criteria: Optional descriptions for the "true" and/or "false" outcomes.
    """

    instructions: str | DecisionInput
    criteria: Mapping[str, str] | None = None


@dataclass(frozen=True, slots=True)
class DecisionScoreQuestion:
    """A decision question scored against ordered levels.

    Attributes:
        instructions: The question or instruction evaluated by the model. Providers
            that support it also accept explicit DecisionInput content.
        criteria: At least two level descriptions, ordered from lowest to highest.
            The maximum number of levels depends on the provider.
    """

    instructions: str | DecisionInput
    criteria: list[str]


DecisionQuestion: TypeAlias = (
    DecisionChoiceQuestion | DecisionBooleanQuestion | DecisionScoreQuestion
)


@dataclass(frozen=True, slots=True)
class DecisionMedia:
    """Explicit media content for a decision provider that supports it.

    Attributes:
        type: Media kind. Supported kinds depend on the provider.
        mime_type: Actual media MIME type, such as image/png or application/pdf.
        data: Base64-encoded media bytes. Supply exactly one of data or uri.
        uri: Media URI accepted by the provider, not a local filesystem path.
        resolution: Optional resolution for images, videos, or PDFs.
            Only images support ultra_high.
    """

    type: Literal["image", "audio", "video", "document"]
    mime_type: str
    data: str | None = None
    uri: str | None = None
    resolution: Literal["low", "medium", "high", "ultra_high"] | None = None


@dataclass(frozen=True, slots=True)
class DecisionInput:
    """Explicit text and media input, distinct from ordinary business JSON.

    Attributes:
        content: Non-empty ordered list of text strings and media blocks.
            Text separators must be included by the caller. Provider support
            is required; ordinary dict/list state retains its JSON semantics.
    """

    content: list[str | DecisionMedia]


DecisionState: TypeAlias = str | list[Any] | dict[str, Any] | DecisionInput


@dataclass(frozen=True, slots=True)
class DecisionChoiceAnswer:
    """The normalized answer for a choice question.

    Attributes:
        choice: Selected option ID.
        probability: Probability of the selected option.
        probabilities: Full probability distribution over option IDs.
        confidence: Model confidence in the selected option.
    """

    choice: str
    probability: float
    probabilities: Mapping[str, float]
    confidence: float


@dataclass(frozen=True, slots=True)
class DecisionBooleanAnswer:
    """The normalized answer for a boolean question.

    Attributes:
        probability: Probability of the statement being true.
    """

    probability: float


@dataclass(frozen=True, slots=True)
class DecisionScoreAnswer:
    """The normalized answer for a score question.

    Attributes:
        score: Probability-weighted level number, possibly fractional.
        legend: Mapping of string level numbers to descriptions.
        probabilities: Full probability distribution over string level numbers.
        confidence: Model confidence in the score.
    """

    score: float
    legend: Mapping[str, str]
    probabilities: Mapping[str, float]
    confidence: float


DecisionAnswer: TypeAlias = (
    DecisionChoiceAnswer | DecisionBooleanAnswer | DecisionScoreAnswer
)


class DecisionError(RuntimeError):
    """Raised when a decision provider is unavailable or returns an invalid answer."""


@dataclass
class ProviderMeta:
    """The basic metadata of a provider instance."""

    id: str
    """the unique id of the provider instance that user configured"""
    model: str | None
    """the model name of the provider instance currently used"""
    type: str
    """the name of the provider adapter, such as openai, ollama"""
    provider_type: ProviderType = ProviderType.CHAT_COMPLETION
    """the capability type of the provider adapter"""


@dataclass
class ProviderMetaData(ProviderMeta):
    """The metadata of a provider adapter for registration."""

    desc: str = ""
    """the short description of the provider adapter"""
    cls_type: Any = None
    """the class type of the provider adapter"""
    default_config_tmpl: dict | None = None
    """the default configuration template of the provider adapter"""
    provider_display_name: str | None = None
    """the display name of the provider shown in the WebUI configuration page; if empty, the type is used"""


@dataclass
class ToolCallsResult:
    """工具调用结果"""

    tool_calls_info: AssistantMessageSegment
    """函数调用的信息"""
    tool_calls_result: list[ToolCallMessageSegment]
    """函数调用的结果"""

    def to_openai_messages(self) -> list[dict]:
        ret = [
            self.tool_calls_info.model_dump(),
            *[item.model_dump() for item in self.tool_calls_result],
        ]
        return ret

    def to_openai_messages_model(
        self,
    ) -> list[AssistantMessageSegment | ToolCallMessageSegment]:
        return [
            self.tool_calls_info,
            *self.tool_calls_result,
        ]


@dataclass
class ProviderRequest:
    prompt: str | None = None
    """提示词"""
    session_id: str | None = ""
    """会话 ID"""
    image_urls: list[str] = field(default_factory=list)
    """图片 URL 列表"""
    audio_urls: list[str] = field(default_factory=list)
    """音频 URL 列表，也支持本地路径"""
    extra_user_content_parts: list[ContentPart] = field(default_factory=list)
    """额外的用户消息内容部分列表，用于在用户消息后添加额外的内容块（如系统提醒、指令等）。支持 dict 或 ContentPart 对象"""
    func_tool: ToolSet | None = None
    """可用的函数工具"""
    contexts: list[dict] = field(default_factory=list)
    """
    OpenAI 格式上下文列表。
    参考 https://platform.openai.com/docs/api-reference/chat/create#chat-create-messages
    """
    system_prompt: str = ""
    """系统提示词"""
    conversation: Conversation | None = None
    """关联的对话对象"""
    tool_calls_result: list[ToolCallsResult] | ToolCallsResult | None = None
    """附加的上次请求后工具调用的结果。参考: https://platform.openai.com/docs/guides/function-calling#handling-function-calls"""
    model: str | None = None
    """模型名称，为 None 时使用提供商的默认模型"""
    provider_id: str | None = field(default=None, init=False, compare=False)
    """Provider selected for the request hook, before any retries."""
    _provider_id_override: str | None = field(
        default=None, init=False, compare=False, repr=False
    )
    """Explicit SDK selection. Legacy writes to provider_id remain informational."""
    _plugin_id: str | None = field(default=None, init=False, repr=False)
    _prompt: SystemPrompt = field(
        default=SystemPrompt(), init=False, repr=False, compare=False
    )

    @property
    def system_sections(self) -> tuple[PromptSection, ...]:
        """Return the ordered declarations without temporary string writes."""
        return self._prompt.sections

    @property
    def prompt_blocks(self) -> tuple[PromptSection, ...]:
        """Return the current working blocks for the SDK request hook."""
        return self._prompt.visible(self.system_prompt or "")

    def _adopt_prompt(self, candidate: ProviderRequest) -> None:
        """Commit a validated batch of SDK section edits."""
        self._prompt = candidate._prompt
        self.system_prompt = candidate.system_prompt

    def _set_core_section(self, name: str, text: str, *, prepend: bool = False) -> None:
        """Add instructions from the agent builder, independent of plugin scope."""
        if text:
            self._prompt = self._prompt.edit(
                self.system_prompt or "", name, text, core=True, prepend=prepend
            )
            self.system_prompt = self._prompt.text

    def set_system_section(self, name: str, text: str) -> None:
        """Declare a system section or replace it in its original position.

        Args:
            name: Plugin-local name of up to 64 ASCII letters, digits, underscores
                or hyphens.
            text: Nonblank instructions of at most 64 KiB in UTF-8.

        Raises:
            RuntimeError: The caller has no active plugin identity.
            ValueError: The section name or text is invalid.
        """
        if text is None:
            raise ValueError("Invalid system section text")
        self._prompt = self._prompt.edit(self.system_prompt or "", name, text)
        self.system_prompt = self._prompt.text

    def remove_system_section(self, name: str) -> None:
        """Remove a contribution owned by the current plugin if present.

        Args:
            name: Plugin-local section name.

        Raises:
            RuntimeError: The caller has no active plugin identity.
            ValueError: The section name is invalid.
        """
        self._prompt = self._prompt.edit(self.system_prompt or "", name, None)
        self.system_prompt = self._prompt.text

    def __repr__(self) -> str:
        return (
            f"ProviderRequest(prompt={self.prompt}, session_id={self.session_id}, "
            f"image_count={len(self.image_urls or [])}, "
            f"audio_count={len(self.audio_urls or [])}, "
            f"func_tool={self.func_tool}, "
            f"contexts={self._print_friendly_context()}, "
            f"system_prompt={self.system_prompt}, "
            f"conversation_id={self.conversation.cid if self.conversation else 'N/A'}, "
        )

    def __str__(self) -> str:
        return self.__repr__()

    def append_tool_calls_result(self, tool_calls_result: ToolCallsResult) -> None:
        """添加工具调用结果到请求中"""
        if not self.tool_calls_result:
            self.tool_calls_result = []
        if isinstance(self.tool_calls_result, ToolCallsResult):
            self.tool_calls_result = [self.tool_calls_result]
        self.tool_calls_result.append(tool_calls_result)

    def _print_friendly_context(self):
        """打印友好的消息上下文。将多模态内容折叠为简短标记。"""
        if not self.contexts:
            return (
                f"prompt: {self.prompt}, image_count: {len(self.image_urls or [])}, "
                f"audio_count: {len(self.audio_urls or [])}"
            )

        result_parts = []

        for ctx in self.contexts:
            role = ctx.get("role", "unknown")
            content = ctx.get("content", "")

            if isinstance(content, str):
                result_parts.append(f"{role}: {content}")
            elif isinstance(content, list):
                msg_parts = []
                image_count = 0
                audio_count = 0

                for item in content:
                    item_type = item.get("type", "")

                    if item_type == "text":
                        msg_parts.append(item.get("text", ""))
                    elif item_type == "image_url":
                        image_count += 1
                    elif item_type == "audio_url":
                        audio_count += 1

                if image_count > 0:
                    if msg_parts:
                        msg_parts.append(f"[+{image_count} images]")
                    else:
                        msg_parts.append(f"[{image_count} images]")
                if audio_count > 0:
                    if msg_parts:
                        msg_parts.append(f"[+{audio_count} audios]")
                    else:
                        msg_parts.append(f"[{audio_count} audios]")

                result_parts.append(f"{role}: {''.join(msg_parts)}")

        return "\n".join(result_parts)

    async def assemble_context(self) -> dict:
        """Serialize current media references without transforming image content.

        Returns:
            A user message containing encoded media, text or a failure placeholder.
        """
        # 构建内容块列表
        content_blocks = []
        image_capture_failed = False

        # 1. 用户原始发言（OpenAI 建议：用户发言在前）
        if self.prompt and self.prompt.strip():
            content_blocks.append({"type": "text", "text": self.prompt})
        elif self.image_urls:
            # 如果没有文本但有图片，添加占位文本
            content_blocks.append({"type": "text", "text": "[图片]"})
        elif self.audio_urls:
            # 如果没有文本但有音频，添加占位文本
            content_blocks.append({"type": "text", "text": "[音频]"})

        # 2. 额外的内容块（系统提醒、指令等）
        if self.extra_user_content_parts:
            for part in self.extra_user_content_parts:
                dumped = (
                    part if isinstance(part, dict) else part.model_dump_for_context()
                )
                # Capture bytes before event cleanup. Extra image paths must also
                # reach providers and persisted history as portable data URIs.
                if isinstance(dumped, dict) and dumped.get("type") == "image_url":
                    image_url = dumped.get("image_url")
                    url = image_url.get("url") if isinstance(image_url, dict) else None
                    if isinstance(url, str) and url:
                        try:
                            resolved = await resolve_image_ref_to_base64_data(url)
                        except Exception as exc:
                            if not is_recoverable_image_error(exc):
                                raise
                            logger.warning(
                                "Image source capture failed; skipping image (%s).",
                                type(exc).__name__,
                            )
                            image_capture_failed = True
                            continue
                        if resolved is None:
                            logger.warning(
                                "Image source capture returned no data; skipping image."
                            )
                            image_capture_failed = True
                            continue
                        dumped = {
                            **dumped,
                            "image_url": {
                                **image_url,
                                "url": resolved.to_data_url(),
                            },
                        }
                content_blocks.append(dumped)

        # 3. Read image references without resizing or transcoding.
        if self.image_urls:
            for image_url in self.image_urls:
                try:
                    image_data = await resolve_image_ref_to_base64_data(image_url)
                except Exception as exc:
                    if not is_recoverable_image_error(exc):
                        raise
                    logger.warning(
                        "Image source capture failed; skipping image (%s).",
                        type(exc).__name__,
                    )
                    image_capture_failed = True
                    continue
                if image_data is None:
                    logger.warning(
                        "Image source capture returned no data; skipping image."
                    )
                    image_capture_failed = True
                    continue
                content_blocks.append(
                    {
                        "type": "image_url",
                        "image_url": {"url": image_data.to_data_url()},
                    },
                )

        # 4. 音频内容
        if self.audio_urls:
            for audio_url in self.audio_urls:
                try:
                    audio_data = await MediaResolver(
                        audio_url,
                        media_type="audio",
                        default_suffix=".wav",
                    ).to_base64_data(
                        strict=True,
                        target_format="wav",
                    )
                except Exception as exc:
                    logger.warning("音频预处理失败，将忽略。错误: %s", exc)
                    continue
                if not audio_data:
                    logger.warning("音频预处理结果为空，将忽略。")
                    continue
                content_blocks.append(
                    {
                        "type": "audio_url",
                        "audio_url": {"url": audio_data.to_data_url()},
                    },
                )

        if image_capture_failed and not any(
            block.get("type") != "text" or block.get("text", "").strip()
            for block in content_blocks
        ):
            content_blocks = [{"type": "text", "text": "[Image unavailable]"}]

        # 只有当只有一个来自 prompt 的文本块且没有额外内容块时，才降级为简单格式以保持向后兼容
        if (
            len(content_blocks) == 1
            and content_blocks[0]["type"] == "text"
            and not self.extra_user_content_parts
            and not self.image_urls
            and not self.audio_urls
        ):
            return {"role": "user", "content": content_blocks[0]["text"]}

        # 否则返回多模态格式
        return {"role": "user", "content": content_blocks}


@dataclass
class TokenUsage:
    input_other: int = 0
    """The number of input tokens, excluding cached tokens."""
    input_cached: int = 0
    """The number of input cached tokens."""
    output: int = 0
    """The number of output tokens."""

    @property
    def total(self) -> int:
        return self.input_other + self.input_cached + self.output

    @property
    def input(self) -> int:
        return self.input_other + self.input_cached

    def __add__(self, other: TokenUsage) -> TokenUsage:
        return TokenUsage(
            input_other=self.input_other + other.input_other,
            input_cached=self.input_cached + other.input_cached,
            output=self.output + other.output,
        )

    def __sub__(self, other: TokenUsage) -> TokenUsage:
        return TokenUsage(
            input_other=self.input_other - other.input_other,
            input_cached=self.input_cached - other.input_cached,
            output=self.output - other.output,
        )


@dataclass(frozen=True, slots=True)
class LLMChunk:
    """A read-only increment of the model's output.

    Attributes:
        delta: New response text, empty for a reasoning-only chunk.
        reasoning_delta: New reasoning text when exposed by the model.
    """

    delta: str
    reasoning_delta: str | None = None


def parse_tool_call_arguments(raw_args: Any) -> tuple[dict[str, Any], str | None]:
    """Parse tool-call arguments into a dict and an optional safe error message.

    Omits raw argument text so sensitive payloads cannot leak into user-facing errors.
    """
    if isinstance(raw_args, str):
        if not raw_args.strip():
            return {}, None
        try:
            parsed = json.loads(raw_args)
        except json.JSONDecodeError as exc:
            return {}, f"Invalid JSON arguments ({exc.msg} at pos {exc.pos})."
    else:
        parsed = raw_args

    if parsed is None:
        return {}, None
    if not isinstance(parsed, dict):
        return (
            {},
            f"Arguments must be a JSON object (got {type(parsed).__name__}).",
        )
    return parsed, None


@dataclass
class LLMResponse:
    role: str
    """The role of the message, e.g., assistant, tool, err"""
    result_chain: MessageChain | None = None
    """A chain of message components representing the text completion from LLM."""
    tools_call_args: list[dict[str, Any]] = field(default_factory=list)
    """Tool call arguments."""
    tools_call_name: list[str] = field(default_factory=list)
    """Tool call names."""
    tools_call_ids: list[str] = field(default_factory=list)
    """Tool call IDs."""
    tools_call_extra_content: dict[str, dict[str, Any]] = field(default_factory=dict)
    """Tool call extra content. tool_call_id -> extra_content dict"""
    tools_call_errors: dict[str, str] = field(default_factory=dict)
    """Tool call argument errors. tool_call_id -> error description."""
    finish_reason: str | None = None
    """Provider finish/stop reason; token-limit reasons normalized to 'length'."""
    reasoning_content: str | None = None
    """The reasoning content extracted from the LLM, if any."""
    reasoning_signature: str | None = None
    """The signature of the reasoning content, if any."""
    replay_origin: str | None = None
    """Opaque origin fingerprint scoping provider replay state."""

    web_search_sources: list[dict[str, Any]] = field(default_factory=list)
    """Structured web search sources (e.g. xAI url_citation), each with index/url/title."""

    raw_completion: (
        ChatCompletion | Response | GenerateContentResponse | AnthropicMessage | None
    ) = None
    """The raw completion response from the LLM provider."""

    _completion_text: str = ""
    """The plain text of the completion."""

    is_chunk: bool = False
    """Indicates if the response is a chunked response."""

    id: str | None = None
    """The ID of the response. For chunked responses, it's the ID of the chunk; for non-chunked responses, it's the ID of the response."""
    usage: TokenUsage | None = None
    """The usage of the response. For chunked responses, it's the usage of the chunk; for non-chunked responses, it's the usage of the response."""
    context_token_usage: int | None = None
    """Provider estimate of tokens retained in the conversation after this response."""

    def __init__(
        self,
        role: str,
        completion_text: str | None = None,
        result_chain: MessageChain | None = None,
        tools_call_args: list[dict[str, Any]] | None = None,
        tools_call_name: list[str] | None = None,
        tools_call_ids: list[str] | None = None,
        tools_call_extra_content: dict[str, dict[str, Any]] | None = None,
        reasoning_content: str | None = None,
        reasoning_signature: str | None = None,
        raw_completion: ChatCompletion
        | Response
        | GenerateContentResponse
        | AnthropicMessage
        | None = None,
        is_chunk: bool = False,
        id: str | None = None,
        usage: TokenUsage | None = None,
        replay_origin: str | None = None,
        tools_call_errors: dict[str, str] | None = None,
        finish_reason: str | None = None,
        web_search_sources: list[dict[str, Any]] | None = None,
    ) -> None:
        """初始化 LLMResponse

        Args:
            role (str): 角色, assistant, tool, err
            completion_text (str, optional): 返回的结果文本，已经过时，推荐使用 result_chain. Defaults to "".
            result_chain (MessageChain, optional): 返回的消息链. Defaults to None.
            tools_call_args (List[Dict[str, any]], optional): 工具调用参数. Defaults to None.
            tools_call_name (List[str], optional): 工具调用名称. Defaults to None.
            web_search_sources: Native search citations with a URL, title, and index.
            raw_completion (ChatCompletion, optional): 原始响应, OpenAI 格式. Defaults to None.

        """
        if tools_call_args is None:
            tools_call_args = []
        if tools_call_name is None:
            tools_call_name = []
        if tools_call_ids is None:
            tools_call_ids = []
        if tools_call_extra_content is None:
            tools_call_extra_content = {}
        if tools_call_errors is None:
            tools_call_errors = {}

        self.role = role
        self.completion_text = completion_text
        self.result_chain = result_chain
        self.tools_call_args = tools_call_args
        self.tools_call_name = tools_call_name
        self.tools_call_ids = tools_call_ids
        self.tools_call_extra_content = tools_call_extra_content
        self.tools_call_errors = tools_call_errors
        self.finish_reason = finish_reason
        self.reasoning_content = reasoning_content
        self.reasoning_signature = reasoning_signature
        self.replay_origin = replay_origin
        self.web_search_sources = web_search_sources or []
        self.raw_completion = raw_completion
        self.is_chunk = is_chunk

        if id is not None:
            self.id = id
        if usage is not None:
            self.usage = usage

    @property
    def is_truncated(self) -> bool:
        """Whether the response stopped due to an output token limit."""
        return self.finish_reason in {"length", "max_tokens"}

    @property
    def completion_text(self):
        if self.result_chain:
            return self.result_chain.get_plain_text()
        return self._completion_text

    @completion_text.setter
    def completion_text(self, value) -> None:
        if self.result_chain:
            self.result_chain.chain = [
                comp
                for comp in self.result_chain.chain
                if not isinstance(comp, Comp.Plain)
            ]  # 清空 Plain 组件
            self.result_chain.chain.insert(0, Comp.Plain(value))
        else:
            self._completion_text = value

    def to_think_part(self) -> ThinkPart | None:
        """Convert reasoning text and signature into a history ``ThinkPart``.

        Returns:
            A ``ThinkPart`` carrying ``replay_origin`` only when an encrypted
            signature is present, or ``None`` when neither text nor signature exists.
        """
        if not self.reasoning_content and not self.reasoning_signature:
            return None
        return ThinkPart(
            think=self.reasoning_content or "",
            encrypted=self.reasoning_signature,
            replay_origin=self.replay_origin if self.reasoning_signature else None,
        )

    @deprecated(reason="Use to_openai_tool_calls_model instead.")
    def to_openai_tool_calls(self) -> list[dict]:
        """Convert to OpenAI tool calls format. Deprecated, use to_openai_tool_calls_model instead."""
        ret = []
        for idx, tool_call_arg in enumerate(self.tools_call_args):
            payload = {
                "id": self.tools_call_ids[idx],
                "function": {
                    "name": self.tools_call_name[idx],
                    # backslashreplace re-escapes lone surrogates as \uXXXX so
                    # the request body stays valid UTF-8.
                    "arguments": json.dumps(tool_call_arg, ensure_ascii=False)
                    .encode("utf-8", "backslashreplace")
                    .decode("utf-8"),
                },
                "type": "function",
            }
            if self.tools_call_extra_content.get(self.tools_call_ids[idx]):
                payload["extra_content"] = self.tools_call_extra_content[
                    self.tools_call_ids[idx]
                ]
            ret.append(payload)
        return ret

    def to_openai_tool_calls_model(self) -> list[ToolCall]:
        """The same as to_openai_tool_calls but return pydantic model."""
        ret = []
        for idx, tool_call_arg in enumerate(self.tools_call_args):
            ret.append(
                ToolCall(
                    id=self.tools_call_ids[idx],
                    function=ToolCall.FunctionBody(
                        name=self.tools_call_name[idx],
                        # backslashreplace re-escapes lone surrogates as \uXXXX
                        # so the request body stays valid UTF-8.
                        arguments=json.dumps(tool_call_arg, ensure_ascii=False)
                        .encode("utf-8", "backslashreplace")
                        .decode("utf-8"),
                    ),
                    # the extra_content will not serialize if it's None when calling ToolCall.model_dump()
                    extra_content=self.tools_call_extra_content.get(
                        self.tools_call_ids[idx]
                    ),
                ),
            )
        return ret

    @deprecated(reason="Use to_openai_tool_calls_model instead.")
    def to_openai_to_calls_model(self) -> list[ToolCall]:
        """Deprecated alias of to_openai_tool_calls_model (legacy misspelled name)."""
        return self.to_openai_tool_calls_model()


@dataclass
class RerankResult:
    index: int
    """在候选列表中的索引位置"""
    relevance_score: float
    """相关性分数"""
