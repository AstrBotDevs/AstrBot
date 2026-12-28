import copy
import hashlib
import inspect
import json
import re
from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from typing import Any

from openai import AsyncAzureOpenAI
from openai.types.responses import Response

import astrbot.core.message.components as Comp
from astrbot import logger
from astrbot.core.agent.message import ContentPart, Message
from astrbot.core.agent.tool import ToolSet
from astrbot.core.exceptions import EmptyModelOutputError, ToolCallArgumentError
from astrbot.core.message.message_event_result import MessageChain
from astrbot.core.platform.astr_message_event import current_message_event
from astrbot.core.provider.entities import (
    LLMResponse,
    TokenUsage,
    ToolCallsResult,
    parse_tool_call_arguments,
)

from ..headers import build_conversation_headers
from ..register import register_provider_adapter
from .chat_request import ChatAttempt, chat_request, current_chat_origin
from .openai_source import ProviderOpenAIOfficial


@register_provider_adapter(
    "openai_responses",
    "OpenAI-compatible Responses API provider adapter",
)
class ProviderOpenAIResponses(ProviderOpenAIOfficial):
    """OpenAI-compatible stateless Responses API provider adapter."""

    _REASONING_STATE_TYPE = "openai_responses_reasoning"
    _REJECTION = re.compile(
        r"unsupported|not\s+supported|does\s+not\s+support|unknown|unrecognized|"
        r"unexpected|extra|disallowed|forbidden|not\s+allowed|not\s+permitted",
        re.IGNORECASE,
    )
    # Match the parameter name in prose, excluding fields in echoed request bodies.
    _KEY_NAME = r"['\"`]?prompt_cache_key['\"`]?(?![a-z0-9_]|['\"`]?\s*:)"
    _UNSUPPORTED_CACHE_KEY = re.compile(
        rf"(?:{_REJECTION.pattern})(?:[:\s]+[a-z_]+){{0,4}}[:\s]+{_KEY_NAME}"
        rf"|(?<![a-z0-9_]){_KEY_NAME}(?:[:\s]+[a-z_]+){{0,4}}\s+(?:{_REJECTION.pattern})",
        re.IGNORECASE,
    )

    def __init__(self, provider_config: dict, provider_settings: dict) -> None:
        """Initialize the Responses API client.

        Args:
            provider_config: Provider source and model configuration.
            provider_settings: Global provider settings.
        """
        super().__init__(provider_config, provider_settings)
        self.default_params = inspect.signature(
            self.client.responses.create,
        ).parameters.keys()
        self._unsupported_cache_key_models: set[str] = set()

    @staticmethod
    def _field(value: Any, name: str, default: Any = None) -> Any:
        """Read a field from an SDK model or a plain dictionary.

        Args:
            value: SDK model or dictionary to inspect.
            name: Field name to read.
            default: Value returned when the field is absent.

        Returns:
            The field value or the provided default.
        """
        if isinstance(value, dict):
            return value.get(name, default)
        return getattr(value, name, default)

    def _convert_chat_messages_to_response_input(
        self,
        messages: list[dict],
        *,
        replay_origin: str | None = None,
    ) -> list[dict]:
        """Convert AstrBot's OpenAI chat history to Responses input items.

        The conversion sanitizes legacy tool-call history and preserves valid
        function call IDs and serialized reasoning output items so the complete
        history can be replayed without server-side state.

        Args:
            messages: AstrBot context in OpenAI Chat Completions format.
            replay_origin: Expected replay origin fingerprint for this request.

        Returns:
            A list of Responses API input items.
        """
        expected_origin = replay_origin or self.get_replay_origin()
        sanitized_payload: dict[str, Any] = {
            "messages": [dict(m) if isinstance(m, dict) else m for m in messages]
        }
        self._sanitize_assistant_messages(sanitized_payload)
        messages = sanitized_payload["messages"]

        response_input: list[dict] = []
        host = (self.client.base_url.host or "").rstrip(".").lower()
        is_deepseek = (
            self.provider_config.get("provider") == "deepseek"
            or host == "api.deepseek.com"
        )

        for message in messages:
            if not isinstance(message, dict):
                continue

            role = message.get("role")
            if role == "tool":
                tool_call_id = message.get("tool_call_id")
                if not tool_call_id:
                    continue
                output = message.get("content", "")
                if not isinstance(output, str):
                    output = json.dumps(output, ensure_ascii=False, default=str)
                response_input.append(
                    {
                        "type": "function_call_output",
                        "call_id": tool_call_id,
                        "output": output,
                    }
                )
                continue

            if role not in {"user", "assistant", "system", "developer"}:
                continue

            content = message.get("content")
            converted_content: str | list[dict] | None = None
            reasoning_items: list[dict] = []

            if isinstance(content, str):
                converted_content = content
            elif isinstance(content, list):
                content_parts: list[dict] = []
                assistant_text: list[str] = []
                for part in content:
                    if not isinstance(part, dict):
                        continue
                    part_type = part.get("type")
                    if part_type == "think":
                        if role != "assistant":
                            continue
                        serialized_state = part.get("encrypted")
                        restored_items: list[dict] = []
                        if part.get("replay_origin") == expected_origin and isinstance(
                            serialized_state, str
                        ):
                            try:
                                state = json.loads(serialized_state)
                            except json.JSONDecodeError:
                                state = None
                            if (
                                isinstance(state, dict)
                                and state.get("type") == self._REASONING_STATE_TYPE
                                and isinstance(state.get("items"), list)
                            ):
                                restored_items = [
                                    item
                                    for item in state["items"]
                                    if isinstance(item, dict)
                                    and item.get("type") == "reasoning"
                                ]
                        if restored_items:
                            reasoning_items.extend(restored_items)
                        elif is_deepseek and part.get("think"):
                            reasoning_items.append(
                                {
                                    "type": "reasoning",
                                    "content": [
                                        {
                                            "type": "reasoning_text",
                                            "text": str(part["think"]),
                                        }
                                    ],
                                    "summary": [],
                                }
                            )
                        continue
                    if part_type == "text":
                        text = str(part.get("text", ""))
                        if role == "assistant":
                            assistant_text.append(text)
                        else:
                            content_parts.append({"type": "input_text", "text": text})
                        continue
                    if part_type == "image_url" and role != "assistant":
                        image_data = part.get("image_url")
                        if not isinstance(image_data, dict):
                            continue
                        image_url = image_data.get("url")
                        if not image_url:
                            continue
                        detail = image_data.get("detail", "auto")
                        if detail not in {"low", "high", "auto"}:
                            detail = "auto"
                        content_parts.append(
                            {
                                "type": "input_image",
                                "detail": detail,
                                "image_url": image_url,
                            }
                        )
                        continue
                    if part_type in {"audio_url", "input_audio"}:
                        if role == "assistant":
                            assistant_text.append("[Audio]")
                        else:
                            content_parts.append(
                                {"type": "input_text", "text": "[Audio]"}
                            )

                if role == "assistant":
                    converted_content = "".join(assistant_text)
                elif content_parts:
                    converted_content = content_parts
            elif content is not None:
                converted_content = str(content)

            response_input.extend(reasoning_items)
            if (
                converted_content is not None
                and converted_content != ""
                and converted_content != []
            ):
                response_input.append(
                    {
                        "type": "message",
                        "role": role,
                        "content": converted_content,
                    }
                )

            if role == "assistant":
                tool_calls = message.get("tool_calls")
                if isinstance(tool_calls, list):
                    for tool_call in tool_calls:
                        if not isinstance(tool_call, dict):
                            continue
                        function = tool_call.get("function")
                        call_id = tool_call.get("id")
                        if not isinstance(function, dict) or not call_id:
                            continue
                        arguments = function.get("arguments", "{}")
                        if not isinstance(arguments, str):
                            arguments = json.dumps(
                                arguments,
                                ensure_ascii=False,
                                default=str,
                            )
                        response_input.append(
                            {
                                "type": "function_call",
                                "call_id": call_id,
                                "name": function.get("name", ""),
                                "arguments": arguments,
                            }
                        )

        return response_input

    async def _prepare_chat_payload(
        self,
        prompt: str | None,
        image_urls: list[str] | None = None,
        audio_urls: list[str] | None = None,
        contexts: list[dict] | list[Message] | None = None,
        system_prompt: str | None = None,
        tool_calls_result: ToolCallsResult | list[ToolCallsResult] | None = None,
        model: str | None = None,
        extra_user_content_parts: list[ContentPart] | None = None,
        **kwargs: Any,
    ) -> tuple[dict, list[dict]]:
        """Build a stateless Responses API payload and replayable context.

        Args:
            prompt: Current user prompt.
            image_urls: Image references attached to the prompt.
            audio_urls: Audio references attached to the prompt.
            contexts: Existing AstrBot conversation history.
            system_prompt: System-level instructions for this request.
            tool_calls_result: Function calls and their returned outputs.
            model: Optional per-request model override.
            extra_user_content_parts: Additional user content blocks.
            **kwargs: Reserved provider request arguments.

        Returns:
            The Responses payload and its chat-format source context.
        """
        context_query = [dict(m) for m in self._ensure_message_to_dicts(contexts)]
        if prompt is not None:
            context_query.append(
                await self.assemble_context(
                    prompt or "",
                    image_urls,
                    audio_urls,
                    extra_user_content_parts,
                )
            )

        for message in context_query:
            if isinstance(message, dict):
                message.pop("_no_save", None)

        if tool_calls_result:
            if isinstance(tool_calls_result, ToolCallsResult):
                context_query.extend(tool_calls_result.to_openai_messages())
            else:
                for result in tool_calls_result:
                    context_query.extend(result.to_openai_messages())

        if self._context_contains_image(context_query):
            context_query = await self._materialize_context_image_parts(context_query)

        effective_model = model or self.get_model()
        replay_origin = self.get_replay_origin(model=effective_model)
        payloads: dict[str, Any] = {
            "input": self._convert_chat_messages_to_response_input(
                context_query,
                replay_origin=replay_origin,
            ),
            "model": effective_model,
            "store": False,
        }
        if system_prompt:
            payloads["instructions"] = system_prompt
        if "prompt_cache_key" in kwargs:
            payloads["prompt_cache_key"] = kwargs["prompt_cache_key"]

        return payloads, context_query

    def _build_response_tools(
        self, tools: ToolSet | None, extra_body: dict
    ) -> list[dict]:
        """Build function tools and optionally include xAI native search.

        Args:
            tools: Function tools exposed to the model.
            extra_body: Request-local body from which configured xAI tools are consumed.

        Returns:
            Tool definitions for the Responses request.
        """
        response_tools: list[dict] = []
        if tools:
            for tool in tools.openai_schema():
                function = tool.get("function", {})
                response_tools.append({"type": "function", **function})

        if self.provider_config.get("provider") == "xai" and bool(
            self.provider_config.get("xai_native_search", False)
        ):
            configured = extra_body.pop("tools", None) or []
            configured_names = {
                tool["name"] for tool in configured if tool["type"] == "function"
            }
            response_tools = [
                tool for tool in response_tools if tool["name"] not in configured_names
            ]
            response_tools.extend(configured)
            if not any(tool["type"] == "web_search" for tool in configured):
                response_tools.append({"type": "web_search"})

        return response_tools

    def _build_prompt_cache_key(
        self,
        payloads: dict[str, Any],
        extra_body: dict[str, Any],
        conversation_id: str | None,
    ) -> str:
        """Build a stable hashed prompt_cache_key without leaking raw identifiers."""
        if not conversation_id:
            event = current_message_event.get()
            if event is None and (origin := current_chat_origin.get()) is not None:
                conversation_id = origin.conversation_id
            session = getattr(event, "agent_session", None)
            session_id = getattr(session, "session_id", None)
            if isinstance(session_id, str):
                conversation_id = session_id.strip()

        if conversation_id:
            seed = f"conv:{conversation_id}"
        else:
            provider = self.provider_config.get("id") or self.get_model()
            prefix = extra_body.get("instructions") or payloads.get("instructions")
            items = payloads.get("input")
            if not prefix and isinstance(items, list):
                roles = {"system", "developer"}
                for item in items:
                    if isinstance(item, dict) and item.get("role") in roles:
                        prefix = item.get("content")
                        break
            if isinstance(prefix, (dict, list)):
                prefix = json.dumps(
                    prefix, sort_keys=True, ensure_ascii=False, default=str
                )
            else:
                prefix = str(prefix) if prefix else ""
            seed = f"provider:{provider}:{prefix}"

        return hashlib.sha256(f"astrbot-responses:{seed}".encode()).hexdigest()[:32]

    @classmethod
    def _is_unsupported_prompt_cache_key_error(cls, exc: Exception) -> bool:
        """Return whether an upstream HTTP 400/422 error rejected prompt_cache_key."""
        status = getattr(exc, "status_code", None)
        if not isinstance(status, int) or isinstance(status, bool):
            status = getattr(getattr(exc, "response", None), "status_code", None)
        if status not in (400, 422):
            return False

        body = getattr(exc, "body", None)
        if isinstance(body, dict):
            detail = body.get("detail")
            if isinstance(detail, list) and detail:
                return any(
                    cls._REJECTION.search(f"{e.get('type', '')} {e.get('msg', '')}")
                    for e in detail
                    if isinstance(e, dict)
                    and isinstance(e.get("loc"), (list, tuple))
                    and tuple(e["loc"])
                    in (("body", "prompt_cache_key"), ("prompt_cache_key",))
                )
            err = body.get("error")
            if not isinstance(err, dict):
                err = body
            if err.get("param") is not None:
                reason = f"{err.get('code', '')} {err.get('message', '')}"
                return err["param"] == "prompt_cache_key" and bool(
                    cls._REJECTION.search(reason)
                )
            if isinstance(err.get("message"), str):
                return bool(cls._UNSUPPORTED_CACHE_KEY.search(err["message"]))

        return bool(cls._UNSUPPORTED_CACHE_KEY.search(str(exc)))

    @asynccontextmanager
    async def _open_responses_request(
        self,
        payloads: dict[str, Any],
        tools: ToolSet | None,
        *,
        stream: bool,
        conversation_id: str | None,
        request_max_retries: int | None,
    ) -> AsyncIterator[tuple[Any, ChatAttempt, str]]:
        """Open a stateless request, falling back only if the generated key is rejected."""
        conversation_id = (
            conversation_id.strip() or None
            if isinstance(conversation_id, str)
            else None
        )
        payloads = dict(payloads)
        extra_body: dict[str, Any] = {}
        custom_extra_body = self.provider_config.get("custom_extra_body", {})
        if isinstance(custom_extra_body, dict):
            extra_body.update(custom_extra_body)

        response_tools = self._build_response_tools(tools, extra_body)
        if response_tools:
            payloads["tools"] = response_tools
            payloads["tool_choice"] = payloads.get("tool_choice", "auto")

        for key in list(payloads):
            if key not in self.default_params:
                extra_body[key] = payloads.pop(key)

        reasoning_effort = extra_body.pop("reasoning_effort", None)
        if reasoning_effort is not None and "reasoning" not in extra_body:
            extra_body["reasoning"] = {"effort": reasoning_effort}
        extra_body.pop("previous_response_id", None)
        extra_body.pop("conversation", None)
        extra_body.pop("store", None)
        payloads.pop("previous_response_id", None)
        payloads.pop("conversation", None)
        payloads["store"] = False

        # Per-call values override configured keys. None opts out without sending null.
        cache_field = "prompt_cache_key"
        if cache_field in payloads:
            extra_body.pop(cache_field, None)
        use_sdk = cache_field in self.default_params and cache_field not in extra_body
        target = payloads if use_sdk else extra_body
        model = extra_body.get("model") or payloads.get("model") or self.get_model()
        auto_key = (
            cache_field not in target
            and model not in self._unsupported_cache_key_models
        )
        if cache_field in target and target[cache_field] is None:
            del target[cache_field]

        replay_origin = self.get_replay_origin(
            model=payloads.get("model"),
            extra_body=extra_body,
        )
        if auto_key:
            target[cache_field] = self._build_prompt_cache_key(
                payloads, extra_body, conversation_id
            )

        # Pin before the first await. Azure fills api-key before merging default headers.
        headers = build_conversation_headers(conversation_id)
        api_key = getattr(self.client, "api_key", None)
        if isinstance(api_key, str) and api_key:
            custom = getattr(self, "custom_headers", None) or {}
            configured = {k.lower(): v for k, v in custom.items()}
            existing = {k.lower() for k in headers}
            if isinstance(self.client, AsyncAzureOpenAI) and "api-key" not in existing:
                headers["api-key"] = configured.get("api-key", api_key)
            if "authorization" not in configured and "authorization" not in existing:
                headers["Authorization"] = f"Bearer {api_key}"

        def open_request():
            return chat_request(
                self,
                "OpenAI Responses",
                model,
                lambda: self.client.responses.create(
                    **payloads,
                    stream=stream,
                    extra_body=extra_body,
                    extra_headers=headers,
                ),
                streaming=stream,
                conversation_id=conversation_id,
                max_attempts=request_max_retries,
            )

        async with AsyncExitStack() as stack:
            try:
                response, attempt = await stack.enter_async_context(open_request())
            except Exception as exc:
                if not auto_key or not self._is_unsupported_prompt_cache_key_error(exc):
                    raise
                self._unsupported_cache_key_models.add(model)
                del target[cache_field]
                logger.warning(
                    "Responses endpoint rejected prompt_cache_key for model %s; "
                    "retrying without cache routing",
                    model,
                )
                response, attempt = await stack.enter_async_context(open_request())
            yield response, attempt, replay_origin

    async def _query(
        self,
        payloads: dict,
        tools: ToolSet | None,
        *,
        request_max_retries: int | None = None,
        conversation_id: str | None = None,
    ) -> LLMResponse:
        """Send a non-streaming Responses API request.

        Args:
            payloads: Prepared Responses API payload.
            tools: Functions available to the model.
            request_max_retries: Maximum transport-level request attempts.

        Returns:
            Normalized AstrBot LLM response.

        Raises:
            TypeError: If the SDK returns an unexpected response type.
        """
        async with self._open_responses_request(
            payloads,
            tools,
            stream=False,
            conversation_id=conversation_id,
            request_max_retries=request_max_retries,
        ) as (response, request, replay_origin):
            request.usage = self._extract_response_usage(response)
            if self._field(response, "status") == "failed":
                request.status = "error"

        if not isinstance(response, Response):
            raise TypeError(
                f"Responses API returned an unexpected type: {type(response)}: "
                f"{response}."
            )

        logger.debug("response: %s", response)
        return await self._parse_response(
            response,
            tools,
            replay_origin=replay_origin,
        )

    async def _query_stream(
        self,
        payloads: dict,
        tools: ToolSet | None,
        *,
        request_max_retries: int | None = None,
        conversation_id: str | None = None,
    ) -> AsyncGenerator[LLMResponse, None]:
        """Send a streaming Responses API request.

        Args:
            payloads: Prepared Responses API payload.
            tools: Functions available to the model.
            request_max_retries: Maximum transport-level request attempts.

        Yields:
            Text/reasoning deltas followed by one complete normalized response.

        Raises:
            EmptyModelOutputError: If the stream ends without a terminal event.
        """
        async with self._open_responses_request(
            payloads,
            tools,
            stream=True,
            conversation_id=conversation_id,
            request_max_retries=request_max_retries,
        ) as (stream, request, replay_origin):
            response_id: str | None = None
            async for event in stream:
                event_type = self._field(event, "type", "")
                event_response = self._field(event, "response")
                if event_response is not None:
                    response_id = self._field(event_response, "id", response_id)
                    usage = self._extract_response_usage(event_response)
                    if usage is not None:
                        request.usage = usage

                if event_type == "error":
                    code = self._field(event, "code", "stream_error")
                    message = self._field(event, "message", "Responses stream failed")
                    raise RuntimeError(
                        f"Responses API stream failed: {code}: {message}. "
                        f"response_id={response_id}"
                    )

                if event_type in {
                    "response.output_text.delta",
                    "response.refusal.delta",
                }:
                    delta = self._field(event, "delta", "")
                    if delta:
                        request.mark_first_token()
                        yield LLMResponse(
                            "assistant",
                            result_chain=MessageChain(chain=[Comp.Plain(str(delta))]),
                            is_chunk=True,
                            id=response_id,
                        )
                    continue

                if event_type in {
                    "response.reasoning_text.delta",
                    "response.reasoning_summary_text.delta",
                }:
                    delta = self._field(event, "delta", "")
                    if delta:
                        request.mark_first_token()
                        yield LLMResponse(
                            "assistant",
                            reasoning_content=str(delta),
                            is_chunk=True,
                            id=response_id,
                        )
                    continue

                if event_type in {
                    "response.completed",
                    "response.incomplete",
                    "response.failed",
                }:
                    if event_response is None:
                        raise EmptyModelOutputError(
                            f"Responses stream terminal event has no response: {event_type}"
                        )
                    if event_type == "response.failed":
                        request.status = "error"
                    break
            else:
                raise EmptyModelOutputError(
                    f"Responses stream ended without a terminal event. response_id={response_id}"
                )
        yield await self._parse_response(
            event_response,
            tools,
            replay_origin=replay_origin,
        )

    def _extract_response_usage(self, response: Response) -> TokenUsage | None:
        """Normalize an upstream Responses API usage report.

        Args:
            response: Upstream response or a snapshot from a stream event.

        Returns:
            Normalized token counts, or None when usage was not reported.
        """
        usage = self._field(response, "usage")
        if usage is None:
            return None
        input_details = self._field(usage, "input_tokens_details")
        cached = self._field(input_details, "cached_tokens", 0) or 0
        return TokenUsage(
            input_other=(self._field(usage, "input_tokens", 0) or 0) - cached,
            input_cached=cached,
            output=self._field(usage, "output_tokens", 0) or 0,
        )

    async def _parse_response(
        self,
        response: Response,
        tools: ToolSet | None,
        *,
        replay_origin: str | None = None,
    ) -> LLMResponse:
        """Normalize a Responses API response into AstrBot's LLM response.

        Args:
            response: SDK Responses API response object.
            tools: Functions available for resolving function call output items.

        Returns:
            Normalized AstrBot LLM response.

        Raises:
            EmptyModelOutputError: If the response contains no usable output.
            RuntimeError: If the provider reports a failed response.
        """
        response_id = self._field(response, "id")
        status = self._field(response, "status")
        if status == "failed":
            error = self._field(response, "error")
            code = self._field(error, "code", "unknown_error")
            message = self._field(error, "message", "Responses API request failed")
            raise RuntimeError(
                f"Responses API request failed: {code}: {message}. "
                f"response_id={response_id}"
            )

        incomplete_details = self._field(response, "incomplete_details")
        incomplete_reason = self._field(incomplete_details, "reason")
        if incomplete_reason == "content_filter":
            raise RuntimeError(
                "Responses API output was rejected by the provider content filter. "
                f"response_id={response_id}"
            )

        llm_response = LLMResponse("assistant", id=response_id)
        llm_response.finish_reason = (
            "length"
            if status == "incomplete" and incomplete_reason == "max_output_tokens"
            else (str(status) if status is not None else None)
        )
        text_parts: list[str] = []
        reasoning_parts: list[str] = []
        serialized_reasoning_items: list[dict] = []
        seen_call_ids: set[str] = set()
        has_ambiguous_ids = False
        web_search_sources: list[dict[str, Any]] = []
        seen_source_urls: set[str] = set()
        is_xai = self.provider_config.get("provider") == "xai"

        for item in self._field(response, "output", []) or []:
            item_type = self._field(item, "type")
            if item_type == "message":
                for content in self._field(item, "content", []) or []:
                    content_type = self._field(content, "type")
                    if content_type == "output_text":
                        text_parts.append(str(self._field(content, "text", "")))
                        if not is_xai:
                            continue
                        for annotation in self._field(content, "annotations", []) or []:
                            if self._field(annotation, "type") != "url_citation":
                                continue
                            url = self._field(annotation, "url")
                            if not url or url in seen_source_urls:
                                continue
                            seen_source_urls.add(url)
                            title = self._field(annotation, "title") or url
                            web_search_sources.append(
                                {
                                    "index": str(len(web_search_sources) + 1),
                                    "url": url,
                                    "title": title,
                                }
                            )
                    elif content_type == "refusal":
                        text_parts.append(str(self._field(content, "refusal", "")))
                continue

            if item_type == "reasoning":
                if hasattr(item, "model_dump"):
                    serialized_item = item.model_dump(mode="json", exclude_none=True)
                elif isinstance(item, dict):
                    serialized_item = copy.deepcopy(item)
                else:
                    serialized_item = {}
                if serialized_item:
                    serialized_reasoning_items.append(serialized_item)

                item_reasoning: list[str] = []
                for content in self._field(item, "content", []) or []:
                    if self._field(content, "type") == "reasoning_text":
                        item_reasoning.append(str(self._field(content, "text", "")))
                if not item_reasoning:
                    for summary in self._field(item, "summary", []) or []:
                        summary_text = self._field(summary, "text", "")
                        if summary_text:
                            item_reasoning.append(str(summary_text))
                reasoning_parts.extend(item_reasoning)
                continue

            if item_type == "function_call" and tools is not None:
                raw_call_id = self._field(item, "call_id", None)
                call_id = raw_call_id if isinstance(raw_call_id, str) else ""
                stripped_id = call_id.strip()
                if not stripped_id or stripped_id in seen_call_ids:
                    has_ambiguous_ids = True
                else:
                    seen_call_ids.add(stripped_id)
                tool_name = str(self._field(item, "name", ""))
                item_status = self._field(item, "status")
                parsed_arguments, arg_err = parse_tool_call_arguments(
                    self._field(item, "arguments", None)
                )
                if arg_err is not None:
                    llm_response.tools_call_errors[call_id] = arg_err
                if (
                    item_status in {"incomplete", "in_progress"}
                    and call_id not in llm_response.tools_call_errors
                ):
                    llm_response.tools_call_errors[call_id] = (
                        f"Tool call is unfinished (status={item_status})."
                    )
                    parsed_arguments = {}
                llm_response.tools_call_args.append(parsed_arguments)
                llm_response.tools_call_name.append(tool_name)
                llm_response.tools_call_ids.append(call_id)

        if (
            llm_response.tools_call_errors or llm_response.is_truncated
        ) and has_ambiguous_ids:
            raise ToolCallArgumentError(
                "OpenAI Responses returned truncated or invalid tool calls with "
                "empty or duplicate tool call IDs; tool execution was skipped."
            )

        completion_text = "".join(text_parts)
        if completion_text:
            llm_response.result_chain = MessageChain().message(completion_text)
        if reasoning_parts:
            llm_response.reasoning_content = "\n".join(reasoning_parts)
        if serialized_reasoning_items:
            llm_response.replay_origin = replay_origin or self.get_replay_origin()
            llm_response.reasoning_signature = json.dumps(
                {
                    "type": self._REASONING_STATE_TYPE,
                    "items": serialized_reasoning_items,
                },
                ensure_ascii=False,
            )
        if llm_response.tools_call_args:
            llm_response.role = "tool"

        if is_xai and not web_search_sources:
            for url in self._field(response, "citations", []) or []:
                if not url or url in seen_source_urls:
                    continue
                seen_source_urls.add(url)
                web_search_sources.append(
                    {
                        "index": str(len(web_search_sources) + 1),
                        "url": url,
                        "title": url,
                    }
                )

        llm_response.web_search_sources = web_search_sources

        llm_response.usage = self._extract_response_usage(response) or TokenUsage()

        has_text = bool((llm_response.completion_text or "").strip())
        has_reasoning = bool((llm_response.reasoning_content or "").strip())
        if not has_text and not has_reasoning and not llm_response.tools_call_args:
            raise EmptyModelOutputError(
                "Responses API returned no usable output. "
                f"response_id={response_id}, status={status}"
            )

        llm_response.raw_completion = response
        return llm_response

    async def _handle_api_error(
        self,
        error: Exception,
        payloads: dict,
        context_query: list,
        func_tool: ToolSet | None,
        chosen_key: str,
        available_api_keys: list[str],
        retry_cnt: int,
        max_retries: int,
        image_fallback_used: bool = False,
    ) -> tuple:
        """Reuse common recovery behavior with chat-format source history.

        Args:
            error: Provider request error.
            payloads: Current Responses payload.
            context_query: Chat-format source history used to build ``input``.
            func_tool: Functions currently available to the model.
            chosen_key: API key used for the failed request.
            available_api_keys: Remaining API keys available for rotation.
            retry_cnt: Current retry index.
            max_retries: Maximum provider-level retries.
            image_fallback_used: Whether image fallback already ran.

        Returns:
            The common retry state tuple with a rebuilt Responses input payload.
        """
        compatibility_payloads = dict(payloads)
        compatibility_payloads["messages"] = context_query
        result = await super()._handle_api_error(
            error,
            compatibility_payloads,
            context_query,
            func_tool,
            chosen_key,
            available_api_keys,
            retry_cnt,
            max_retries,
            image_fallback_used=image_fallback_used,
        )

        (
            success,
            chosen_key,
            available_api_keys,
            retry_payloads,
            context_query,
            func_tool,
            image_fallback_used,
        ) = result
        retry_payloads.pop("messages", None)
        replay_origin = self.get_replay_origin(model=retry_payloads.get("model"))
        retry_payloads["input"] = self._convert_chat_messages_to_response_input(
            context_query,
            replay_origin=replay_origin,
        )
        retry_payloads["store"] = False
        return (
            success,
            chosen_key,
            available_api_keys,
            retry_payloads,
            context_query,
            func_tool,
            image_fallback_used,
        )
