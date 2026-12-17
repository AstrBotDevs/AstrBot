import base64
import builtins
import json
import time
from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import aclosing, asynccontextmanager
from functools import partial
from typing import Any, Literal

import anthropic
import httpx
from anthropic import AsyncAnthropic
from anthropic.types import Message
from anthropic.types.message_delta_usage import MessageDeltaUsage
from anthropic.types.usage import Usage

from astrbot import logger
from astrbot.api.provider import Provider
from astrbot.core.agent.message import AudioURLPart, ContentPart, ImageURLPart, TextPart
from astrbot.core.exceptions import EmptyModelOutputError
from astrbot.core.provider.entities import LLMResponse, TokenUsage
from astrbot.core.provider.func_tool_manager import ToolSet
from astrbot.core.utils.media_utils import (
    describe_media_ref,
    resolve_media_ref_to_base64_data,
)
from astrbot.core.utils.network_utils import (
    create_proxy_client,
    is_connection_error,
    log_connection_failure,
)

from ..headers import build_conversation_headers, build_provider_headers
from ..register import register_provider_adapter
from .chat_request import chat_request
from .request_retry import retry_provider_request


class _ClassOrInstanceMethod:
    """Descriptor binding the instance when accessed on one, or the class otherwise."""

    def __init__(self, func):
        self._func = func

    def __get__(self, instance, owner=None):
        return partial(self._func, instance if instance is not None else owner)


@register_provider_adapter(
    "anthropic_chat_completion",
    "Anthropic Claude API 提供商适配器",
)
class ProviderAnthropic(Provider):
    # !Important! Claude requests must include max_tokens.
    _DEFAULT_MAX_TOKENS = (
        65536  # TODO: Latest Claude models all supports 128k max output
    )
    _PROMPT_CACHE_CONTROL = {"type": "ephemeral"}
    _PROMPT_CACHE_TTL_EXTENDED = "1h"
    _PROMPT_CACHE_TTL_NEGATIVE_SECONDS: float = 1800.0
    _MAX_PROMPT_CACHE_BREAKPOINTS = 4
    _NON_CACHEABLE_BLOCK_TYPES = frozenset({"thinking", "redacted_thinking"})
    _SYSTEM_CACHE_BOUNDARY_MARKERS = (
        "<!-- astrbot:cache_boundary -->",
        "<!-- cache_boundary -->",
    )
    _ZONE_B_SECTION_MARKERS = (
        "<astrbot_session_context>",
        "<astrbot_session_context ",
    )

    @staticmethod
    def _ensure_usable_response(
        llm_response: LLMResponse,
        *,
        completion_id: str | None = None,
        stop_reason: str | None = None,
    ) -> None:
        has_text_output = bool((llm_response.completion_text or "").strip())
        has_reasoning_output = bool((llm_response.reasoning_content or "").strip())
        has_tool_output = bool(llm_response.tools_call_args)
        if has_text_output or has_reasoning_output or has_tool_output:
            return
        raise EmptyModelOutputError(
            "Anthropic completion has no usable output. "
            f"completion_id={completion_id}, stop_reason={stop_reason}"
        )

    @staticmethod
    def _normalize_custom_headers(provider_config: dict) -> dict[str, str] | None:
        custom_headers = provider_config.get("custom_headers", {})
        if not isinstance(custom_headers, dict) or not custom_headers:
            return None
        normalized_headers: dict[str, str] = {}
        for key, value in custom_headers.items():
            normalized_headers[str(key)] = str(value)
        return normalized_headers or None

    @classmethod
    def _resolve_custom_headers(
        cls,
        provider_config: dict,
        *,
        required_headers: dict[str, str] | None = None,
    ) -> dict[str, str] | None:
        merged_headers = build_provider_headers(
            cls._normalize_custom_headers(provider_config)
        )
        if required_headers:
            for header_name, header_value in required_headers.items():
                if not merged_headers.get(header_name, "").strip():
                    merged_headers[header_name] = header_value
        return merged_headers

    def __init__(
        self,
        provider_config,
        provider_settings,
        *,
        use_api_key: bool = True,
    ) -> None:
        super().__init__(
            provider_config,
            provider_settings,
        )

        api_base = str(provider_config.get("api_base", "") or "").strip()
        self.base_url = (api_base or "https://api.anthropic.com").rstrip("/")
        self.base_url = self.base_url.removesuffix("/v1")
        self.timeout = provider_config.get("timeout", 120)
        if isinstance(self.timeout, str):
            self.timeout = int(self.timeout)
        self.thinking_config = provider_config.get("anth_thinking_config", {})
        self.custom_headers = self._resolve_custom_headers(provider_config)

        if use_api_key:
            self._init_api_key(provider_config)

        self.set_model(provider_config.get("model", "unknown"))

    def _init_api_key(self, provider_config: dict) -> None:
        self.chosen_api_key: str = ""
        self.api_keys: list = super().get_keys()
        self.chosen_api_key = self.api_keys[0] if len(self.api_keys) > 0 else ""
        if not self.chosen_api_key.strip():
            raise ValueError(
                "Anthropic API Key is required. Configure and save it first."
            )
        # SDK 2.x uses Bearer auth; compatible endpoints may require X-Api-Key.
        default_headers = {"X-Api-Key": self.chosen_api_key}
        for name, value in (self.custom_headers or {}).items():
            # Match older SDK casing to avoid duplicate API key headers.
            name = "X-Api-Key" if name.lower() == "x-api-key" else name
            default_headers[name] = value
        self.client = AsyncAnthropic(
            api_key=self.chosen_api_key,
            timeout=self.timeout,
            max_retries=0,  # Retry each attempt through the AstrBot request wrapper.
            base_url=self.base_url,
            default_headers=default_headers,
            http_client=self._create_http_client(provider_config),
        )

    def _create_http_client(self, provider_config: dict) -> httpx.AsyncClient | None:
        """Create an HTTP client with optional proxy and system SSL trust store.

        The Anthropic SDK validates ``http_client`` with
        ``isinstance(..., httpx.AsyncClient)`` against its own ``httpx`` import.
        When multiple ``httpx`` installations are present on ``sys.path``
        (e.g. bundled Python + system Python), constructing the client from a
        different ``httpx`` module makes that check fail. We therefore prefer
        the SDK's own ``httpx`` module when available.
        """
        proxy = provider_config.get("proxy", "")
        if not proxy:
            return None
        httpx_module: Any = httpx
        try:
            from anthropic import _base_client as anthropic_base_client

            # anthropic <1.0.0 exposes the bundled httpx as ``_base_client.httpx``;
            # 1.0.0+ renamed it to ``_base_client.httpx2``. Prefer the SDK's own
            # module in either case and fall back to the global httpx import.
            httpx_module = getattr(
                anthropic_base_client,
                "httpx",
                getattr(anthropic_base_client, "httpx2", httpx),
            )
        except ImportError:
            pass
        return create_proxy_client(
            "Anthropic",
            proxy,
            headers=self.custom_headers,
            httpx_module=httpx_module,
        )

    def _apply_thinking_config(self, payloads: dict) -> None:
        thinking_type = self.thinking_config.get("type", "")
        if thinking_type == "adaptive":
            payloads["thinking"] = {"type": "adaptive"}
            effort = self.thinking_config.get("effort", "")
            output_cfg = dict(payloads.get("output_config", {}))
            if effort:
                output_cfg["effort"] = effort
            if output_cfg:
                payloads["output_config"] = output_cfg
        elif not thinking_type and self.thinking_config.get("budget"):
            payloads["thinking"] = {
                "budget_tokens": self.thinking_config.get("budget"),
                "type": "enabled",
            }

    def _prepare_payload(self, messages: list[dict]):
        """准备 Anthropic API 的请求 payload

        Args:
            messages: OpenAI 格式的消息列表，包含用户输入和系统提示等信息
        Returns:
            system_prompt: 系统提示内容
            new_messages: 处理后的消息列表，去除系统提示

        """
        system_blocks: list[dict[str, Any]] = []
        new_messages = []
        for message in messages:
            if message["role"] == "system":
                content = message.get("content")
                if isinstance(content, list):
                    for block in content:
                        if isinstance(block, dict):
                            system_blocks.append(block)
                        elif isinstance(block, str) and block:
                            system_blocks.append({"type": "text", "text": block})
                else:
                    text = content or "<empty system prompt>"
                    system_blocks.append({"type": "text", "text": str(text)})
            elif message["role"] == "assistant":
                blocks = []
                reasoning_content = ""
                thinking_signature = ""
                if isinstance(message["content"], str) and message["content"].strip():
                    blocks.append({"type": "text", "text": message["content"]})
                elif isinstance(message["content"], list):
                    for part in message["content"]:
                        if part.get("type") == "think":
                            # only pick the last think part for now
                            reasoning_content = part.get("think")
                            thinking_signature = part.get("encrypted")
                        else:
                            blocks.append(part)

                if reasoning_content and thinking_signature:
                    blocks.insert(
                        0,
                        {
                            "type": "thinking",
                            "thinking": reasoning_content,
                            "signature": thinking_signature,
                        },
                    )

                if "tool_calls" in message and isinstance(message["tool_calls"], list):
                    for tool_call in message["tool_calls"]:
                        blocks.append(  # noqa: PERF401
                            {
                                "type": "tool_use",
                                "name": tool_call["function"]["name"],
                                "input": (
                                    json.loads(tool_call["function"]["arguments"])
                                    if isinstance(
                                        tool_call["function"]["arguments"],
                                        str,
                                    )
                                    else tool_call["function"]["arguments"]
                                ),
                                "id": tool_call["id"],
                            },
                        )
                new_messages.append(
                    {
                        "role": "assistant",
                        "content": blocks,
                    },
                )
            elif message["role"] == "tool":
                tool_result_block = {
                    "type": "tool_result",
                    "tool_use_id": message["tool_call_id"],
                    "content": message["content"] or "<empty response>",
                }
                last_message = new_messages[-1] if new_messages else None
                last_content = (
                    last_message.get("content")
                    if isinstance(last_message, dict)
                    else None
                )

                if (
                    last_message is not None
                    and last_message.get("role") == "user"
                    and isinstance(last_content, list)
                    and len(last_content) > 0
                    and all(
                        isinstance(block, dict) and block.get("type") == "tool_result"
                        for block in last_content
                    )
                ):
                    last_content.append(tool_result_block)
                else:
                    new_messages.append(
                        {
                            "role": "user",
                            "content": [tool_result_block],
                        },
                    )
            elif message["role"] == "user":
                if isinstance(message.get("content"), list):
                    converted_content = []
                    for part in message["content"]:
                        if part.get("type") == "image_url":
                            # Convert OpenAI image_url format to Anthropic image format
                            image_url_data = part.get("image_url", {})
                            url = image_url_data.get("url", "")
                            if url.startswith("data:"):
                                try:
                                    _, base64_data = url.split(",", 1)
                                    # Detect actual image format from binary data
                                    image_bytes = base64.b64decode(base64_data)
                                    media_type = self._detect_image_mime_type(
                                        image_bytes
                                    )
                                    converted_content.append(
                                        {
                                            "type": "image",
                                            "source": {
                                                "type": "base64",
                                                "media_type": media_type,
                                                "data": base64_data,
                                            },
                                        }
                                    )
                                except ValueError:
                                    logger.warning(
                                        f"Failed to parse image data URI: {url[:50]}..."
                                    )
                            else:
                                logger.warning(
                                    f"Unsupported image URL format for Anthropic: {url[:50]}..."
                                )
                        elif part.get("type") == "audio_url":
                            converted_content.append(
                                {
                                    "type": "text",
                                    "text": "[Audio Attachment]",
                                }
                            )
                        else:
                            converted_content.append(part)
                    new_messages.append(
                        {
                            "role": "user",
                            "content": converted_content,
                        }
                    )
                else:
                    new_messages.append(message)
            else:
                new_messages.append(message)

        if not system_blocks:
            system_prompt: str | list[dict[str, Any]] = ""
        elif (
            len(system_blocks) == 1
            and system_blocks[0].get("type") == "text"
            and "cache_control" not in system_blocks[0]
        ):
            system_prompt = str(system_blocks[0].get("text", ""))
        else:
            system_prompt = system_blocks

        return system_prompt, new_messages

    @staticmethod
    def _merge_consecutive_anthropic_messages(messages: list[Any]) -> list[Any]:
        """Merge adjacent Anthropic messages with the same role.

        Args:
            messages: Anthropic messages to merge.

        Returns:
            Merged Anthropic messages. When merging user messages, tool result
            blocks are moved before other blocks to satisfy Anthropic ordering.
        """
        merged: list[Any] = []
        for msg in messages:
            if not isinstance(msg, dict):
                merged.append(msg)
                continue

            if (
                msg.get("role")
                and merged
                and isinstance(merged[-1], dict)
                and merged[-1].get("role") == msg.get("role")
            ):
                prev = merged[-1]
                prev_content = prev.get("content") or []
                if isinstance(prev_content, str):
                    prev_content = [{"type": "text", "text": prev_content}]
                elif isinstance(prev_content, list):
                    prev_content = list(prev_content)
                else:
                    prev_content = [prev_content]

                cur_content = msg.get("content") or []
                if isinstance(cur_content, str):
                    cur_content = [{"type": "text", "text": cur_content}]
                elif isinstance(cur_content, list):
                    cur_content = list(cur_content)
                else:
                    cur_content = [cur_content]

                combined_content = prev_content + cur_content
                if msg.get("role") == "user":
                    tool_results = [
                        block
                        for block in combined_content
                        if isinstance(block, dict)
                        and block.get("type") == "tool_result"
                    ]
                    if tool_results:
                        combined_content = tool_results + [
                            block
                            for block in combined_content
                            if not (
                                isinstance(block, dict)
                                and block.get("type") == "tool_result"
                            )
                        ]

                merged[-1] = {**prev, "content": combined_content}
            else:
                merged.append(msg)

        return merged

    @staticmethod
    def _sanitize_assistant_messages(payloads: dict) -> None:
        """Remove empty user messages, orphaned tool results, and unmatched tool_use blocks.

        Args:
            payloads: Anthropic request payload containing a messages list.
        """
        messages = payloads.get("messages")
        if not isinstance(messages, list):
            return

        merged = ProviderAnthropic._merge_consecutive_anthropic_messages(messages)
        sanitized: list[Any] = []
        pending_tool_use_ids: set[str] = set()
        for msg in merged:
            if not isinstance(msg, dict):
                sanitized.append(msg)
                pending_tool_use_ids = set()
                continue

            role = msg.get("role")
            content = msg.get("content")
            if role == "assistant":
                pending_tool_use_ids = set()
                seen_ids: set[str] = set()
                if isinstance(content, list):
                    for block in content:
                        if isinstance(block, dict) and block.get("type") == "tool_use":
                            tool_use_id = block.get("id")
                            if isinstance(tool_use_id, str) and tool_use_id:
                                if tool_use_id in seen_ids:
                                    pending_tool_use_ids.discard(tool_use_id)
                                else:
                                    seen_ids.add(tool_use_id)
                                    pending_tool_use_ids.add(tool_use_id)
                sanitized.append(msg)
                continue

            if role == "user" and content == "":
                pending_tool_use_ids = set()
                continue

            if role == "user" and isinstance(content, list):
                tool_results: list[Any] = []
                other_blocks: list[Any] = []
                for block in content:
                    if (
                        isinstance(block, dict)
                        and block.get("type") == "text"
                        and block.get("text") == ""
                    ):
                        continue
                    if isinstance(block, dict) and block.get("type") == "tool_result":
                        tool_use_id = block.get("tool_use_id")
                        if (
                            isinstance(tool_use_id, str)
                            and tool_use_id in pending_tool_use_ids
                        ):
                            tool_results.append(block)
                            pending_tool_use_ids.remove(tool_use_id)
                        continue
                    other_blocks.append(block)

                cleaned_content = tool_results + other_blocks
                if cleaned_content:
                    sanitized.append({**msg, "content": cleaned_content})
                pending_tool_use_ids = set()
                continue

            sanitized.append(msg)
            pending_tool_use_ids = set()

        cleaned: list[Any] = []
        for idx, msg in enumerate(sanitized):
            if (
                isinstance(msg, dict)
                and msg.get("role") == "assistant"
                and isinstance(msg.get("content"), list)
            ):
                nxt = sanitized[idx + 1] if idx + 1 < len(sanitized) else None
                matched = (
                    {
                        b["tool_use_id"]
                        for b in nxt["content"]
                        if isinstance(b, dict) and b.get("type") == "tool_result"
                    }
                    if isinstance(nxt, dict)
                    and nxt.get("role") == "user"
                    and isinstance(nxt.get("content"), list)
                    else set()
                )
                blocks = [
                    b
                    for b in msg["content"]
                    if not (isinstance(b, dict) and b.get("type") == "tool_use")
                    or (isinstance(b.get("id"), str) and b["id"] in matched)
                ]
                if not blocks:
                    continue
                msg = {**msg, "content": blocks}
            cleaned.append(msg)

        payloads["messages"] = ProviderAnthropic._merge_consecutive_anthropic_messages(
            cleaned
        )

    def _extract_usage(self, usage: Usage | None) -> TokenUsage:
        if usage is None:
            return TokenUsage()
        # https://docs.claude.com/en/docs/build-with-claude/prompt-caching#tracking-cache-performance
        # Anthropic's input_tokens excludes cache served reads AND writes, so
        # cache_creation_input_tokens must be added back into input_other to
        # keep total input (and context-occupancy stats) accurate.
        return TokenUsage(
            input_other=(usage.input_tokens or 0)
            + (usage.cache_creation_input_tokens or 0),
            input_cached=usage.cache_read_input_tokens or 0,
            output=usage.output_tokens or 0,
        )

    def _update_usage(self, token_usage: TokenUsage, usage: MessageDeltaUsage) -> None:
        if usage.input_tokens is not None:
            token_usage.input_other = usage.input_tokens + (
                usage.cache_creation_input_tokens or 0
            )
        if usage.cache_read_input_tokens is not None:
            token_usage.input_cached = usage.cache_read_input_tokens
        if usage.output_tokens is not None:
            token_usage.output = usage.output_tokens

    @staticmethod
    def _normalize_tool_choice(tool_choice) -> dict:
        """将 tool_choice 转换为 Anthropic API 要求的格式

        参考: https://platform.claude.com/docs/en/agents-and-tools/tool-use/define-tools#controlling-claudes-output

        Args:
            tool_choice: 原始 tool_choice 值，支持 str 或 dict

        Returns:
            Anthropic API 格式的 tool_choice 字典
        """
        if isinstance(tool_choice, dict):
            return tool_choice

        if tool_choice == "required":
            # 兼容 OpenAI 命名：required → any
            return {"type": "any"}

        if tool_choice in ("auto", "any", "none"):
            return {"type": tool_choice}

        if tool_choice == "tool":
            # {"type": "tool"} 必须配合 name 字段指定具体工具
            # 纯字符串 "tool" 无法指定工具名，回退为 auto
            logger.warning("tool_choice='tool' 无法指定工具名，已回退为 'auto'")
            return {"type": "auto"}

        logger.warning(f"未知的 tool_choice 值: {tool_choice}，已回退为 'auto'")
        return {"type": "auto"}

    @classmethod
    def _count_prompt_cache_breakpoints(cls, payloads: dict) -> int:
        """Count explicit ``cache_control`` breakpoints across an Anthropic payload."""
        count = 0
        for key in ("tools", "system"):
            items = payloads.get(key)
            if isinstance(items, list):
                for item in items:
                    if isinstance(item, dict) and "cache_control" in item:
                        count += 1
        messages = payloads.get("messages")
        if isinstance(messages, list):
            for msg in messages:
                if not isinstance(msg, dict):
                    continue
                content = msg.get("content")
                if isinstance(content, list):
                    for block in content:
                        if isinstance(block, dict) and "cache_control" in block:
                            count += 1
        return count

    @classmethod
    def _with_message_cache_control(
        cls,
        message: dict,
        *,
        prefer_tool_result: bool = False,
        cache_control: dict[str, str] | None = None,
    ) -> tuple[dict | None, bool]:
        """Return a copy of ``message`` with a ``cache_control`` breakpoint attached."""
        resolved_control = (
            dict(cache_control)
            if cache_control is not None
            else dict(cls._PROMPT_CACHE_CONTROL)
        )
        content = message.get("content")
        if isinstance(content, str):
            if not content:
                return None, False
            return (
                {
                    **message,
                    "content": [
                        {
                            "type": "text",
                            "text": content,
                            "cache_control": resolved_control,
                        }
                    ],
                },
                False,
            )

        if not isinstance(content, list) or not content:
            return None, False

        target_idx: int | None = None
        if prefer_tool_result:
            for idx in range(len(content) - 1, -1, -1):
                block = content[idx]
                if isinstance(block, dict) and block.get("type") == "tool_result":
                    target_idx = idx
                    break
        if target_idx is None:
            for idx in range(len(content) - 1, -1, -1):
                block = content[idx]
                if not isinstance(block, dict):
                    continue
                block_type = block.get("type")
                if block_type in cls._NON_CACHEABLE_BLOCK_TYPES:
                    continue
                if block_type == "text" and not block.get("text"):
                    continue
                target_idx = idx
                break

        if target_idx is None:
            return None, False
        target_block = content[target_idx]
        if "cache_control" in target_block:
            return None, True

        new_content = list(content)
        new_content[target_idx] = {
            **target_block,
            "cache_control": resolved_control,
        }
        return {**message, "content": new_content}, False

    @classmethod
    def _split_system_text_zones(cls, text: str) -> tuple[str, str] | None:
        """Split a system prompt into permanent static Zone A and semi-static Zone B.

        Checks explicit ``<!-- astrbot:cache_boundary -->`` / ``<!-- cache_boundary -->``
        delimiters first, then AstrBot's generic ``<astrbot_session_context>``
        boundary so session/daily Zone B refreshes preserve the Zone A cache prefix.
        """
        if not text:
            return None

        best_explicit: tuple[int, int] | None = None
        for marker in cls._SYSTEM_CACHE_BOUNDARY_MARKERS:
            idx = text.find(marker)
            if idx != -1 and (best_explicit is None or idx < best_explicit[0]):
                best_explicit = (idx, len(marker))
        if best_explicit is not None:
            idx, marker_len = best_explicit
            zone_a = text[:idx].rstrip()
            zone_b = text[idx + marker_len :].lstrip()
            if zone_a and zone_b:
                return zone_a, zone_b
            return None

        best_section_idx: int | None = None
        for marker in cls._ZONE_B_SECTION_MARKERS:
            idx = text.find(marker)
            if idx > 0 and (best_section_idx is None or idx < best_section_idx):
                best_section_idx = idx
        if best_section_idx is not None:
            zone_a = text[:best_section_idx].rstrip()
            zone_b = text[best_section_idx:].lstrip()
            if zone_a and zone_b:
                return zone_a, zone_b
        return None

    @staticmethod
    def _strip_cache_control_ttl(
        payloads: dict[str, Any],
    ) -> tuple[dict[str, Any], bool]:
        """Return a shallow copy of ``payloads`` with ``cache_control.ttl`` removed."""
        changed = False
        updated = dict(payloads)

        def _strip_block(block: Any) -> Any:
            nonlocal changed
            if not isinstance(block, dict):
                return block
            cc = block.get("cache_control")
            if isinstance(cc, dict) and "ttl" in cc:
                changed = True
                return {
                    **block,
                    "cache_control": {k: v for k, v in cc.items() if k != "ttl"},
                }
            return block

        for key in ("tools", "system"):
            items = updated.get(key)
            if isinstance(items, list):
                updated[key] = [_strip_block(item) for item in items]

        messages = updated.get("messages")
        if isinstance(messages, list):
            new_messages = []
            for msg in messages:
                if isinstance(msg, dict) and isinstance(msg.get("content"), list):
                    new_messages.append(
                        {
                            **msg,
                            "content": [_strip_block(b) for b in msg["content"]],
                        }
                    )
                else:
                    new_messages.append(msg)
            updated["messages"] = new_messages

        return updated, changed

    @staticmethod
    def _is_unsupported_cache_ttl_error(exc: Exception) -> bool:
        """Return True when an upstream Anthropic relay rejects ``cache_control.ttl``."""
        status_code = getattr(exc, "status_code", None)
        if status_code is None:
            response = getattr(exc, "response", None)
            status_code = getattr(response, "status_code", None)
        if status_code not in (400, 422):
            return False
        parts = [str(exc)]
        body = getattr(exc, "body", None)
        if body is not None:
            parts.append(str(body))
        combined = " ".join(parts).lower()
        if "ttl" in combined:
            return True
        return "cache_control" in combined and any(
            token in combined
            for token in (
                "extra",
                "unexpected",
                "invalid",
                "unsupported",
                "unknown",
                "not allowed",
                "not permitted",
            )
        )

    def _extended_ttl_neg_cache(self) -> dict[str, float]:
        cache = getattr(self, "_unsupported_cache_ttl_until", None)
        if cache is None:
            cache = {}
            self._unsupported_cache_ttl_until = cache
        return cache

    def _is_extended_ttl_unsupported(self, model_name: str) -> bool:
        cache = self._extended_ttl_neg_cache()
        return time.monotonic() < cache.get(model_name, 0.0)

    def _mark_extended_ttl_unsupported(self, model_name: str) -> None:
        cache = self._extended_ttl_neg_cache()
        cache[model_name] = time.monotonic() + self._PROMPT_CACHE_TTL_NEGATIVE_SECONDS

    @classmethod
    def _has_cacheable_message_breakpoint_target(cls, messages: Any) -> bool:
        """Return True when ``messages`` needs a new history/tool_result breakpoint."""
        if not isinstance(messages, list) or not messages:
            return False
        last_msg = messages[-1]
        last_content = last_msg.get("content") if isinstance(last_msg, dict) else None
        if (
            isinstance(last_msg, dict)
            and last_msg.get("role") == "user"
            and isinstance(last_content, list)
            and any(
                isinstance(block, dict) and block.get("type") == "tool_result"
                for block in last_content
            )
        ):
            updated, _already_cached = cls._with_message_cache_control(
                last_msg, prefer_tool_result=True
            )
            return updated is not None
        if len(messages) < 2:
            return False
        for idx in range(len(messages) - 2, -1, -1):
            msg = messages[idx]
            if not isinstance(msg, dict):
                continue
            updated, already_cached = cls._with_message_cache_control(msg)
            if already_cached:
                return False
            if updated is not None:
                return True
        return False

    @_ClassOrInstanceMethod
    def _apply_explicit_prompt_cache_breakpoints(
        self_or_cls,
        payloads: dict,
        *,
        model_name: str | None = None,
    ) -> None:
        """Place up to four explicit cache breakpoints (tools + Zone A + Zone B + history)."""
        existing = self_or_cls._count_prompt_cache_breakpoints(payloads)
        if existing >= self_or_cls._MAX_PROMPT_CACHE_BREAKPOINTS:
            return

        provider_config = getattr(self_or_cls, "provider_config", None) or {}
        raw_ttl = provider_config.get("anthropic_cache_ttl")
        extra_body = provider_config.get("custom_extra_body")
        extra_model = extra_body.get("model") if isinstance(extra_body, dict) else None
        resolved_model = str(
            model_name
            or extra_model
            or payloads.get("model")
            or provider_config.get("model")
            or ""
        ).strip()
        use_extended_ttl = (
            isinstance(raw_ttl, str)
            and raw_ttl.strip().lower() == self_or_cls._PROMPT_CACHE_TTL_EXTENDED
            and not (
                not isinstance(self_or_cls, type)
                and self_or_cls._is_extended_ttl_unsupported(resolved_model)
            )
        )
        cache_control = (
            {"type": "ephemeral", "ttl": self_or_cls._PROMPT_CACHE_TTL_EXTENDED}
            if use_extended_ttl
            else dict(self_or_cls._PROMPT_CACHE_CONTROL)
        )

        tools = payloads.get("tools")
        if isinstance(tools, list) and tools:
            for idx in range(len(tools) - 1, -1, -1):
                tool = tools[idx]
                if (
                    isinstance(tool, dict)
                    and isinstance(tool.get("name"), str)
                    and tool["name"]
                    and "input_schema" in tool
                ):
                    if "cache_control" not in tool:
                        updated_tools = list(tools)
                        updated_tools[idx] = {
                            **tool,
                            "cache_control": dict(cache_control),
                        }
                        payloads["tools"] = updated_tools
                        existing += 1
                    break

        if existing >= self_or_cls._MAX_PROMPT_CACHE_BREAKPOINTS:
            return

        system_blocks = payloads.get("system")
        if isinstance(system_blocks, str) and system_blocks:
            system_blocks = [{"type": "text", "text": system_blocks}]
        if isinstance(system_blocks, list) and system_blocks:
            new_system = list(system_blocks)
            if (
                len(new_system) == 1
                and isinstance(new_system[0], dict)
                and new_system[0].get("type") == "text"
                and isinstance(new_system[0].get("text"), str)
                and "cache_control" not in new_system[0]
            ):
                zones = self_or_cls._split_system_text_zones(new_system[0]["text"])
                if zones is not None:
                    zone_a_text, zone_b_text = zones
                    new_system = [
                        {"type": "text", "text": zone_a_text},
                        {"type": "text", "text": zone_b_text},
                    ]

            cacheable_indices = [
                idx
                for idx, block in enumerate(new_system)
                if isinstance(block, dict)
                and not (block.get("type") == "text" and not block.get("text"))
            ]
            system_mutated = new_system != system_blocks
            if cacheable_indices:
                last_idx = cacheable_indices[-1]
                if "cache_control" not in new_system[last_idx]:
                    new_system[last_idx] = {
                        **new_system[last_idx],
                        "cache_control": dict(cache_control),
                    }
                    existing += 1
                    system_mutated = True

                needs_msg_bp = self_or_cls._has_cacheable_message_breakpoint_target(
                    payloads.get("messages")
                )
                reserved = 1 if needs_msg_bp else 0
                if (
                    len(cacheable_indices) >= 2
                    and existing + reserved < self_or_cls._MAX_PROMPT_CACHE_BREAKPOINTS
                ):
                    zone_a_idx = cacheable_indices[-2]
                    if "cache_control" not in new_system[zone_a_idx]:
                        new_system[zone_a_idx] = {
                            **new_system[zone_a_idx],
                            "cache_control": dict(cache_control),
                        }
                        existing += 1
                        system_mutated = True

            if system_mutated:
                payloads["system"] = new_system

        if existing >= self_or_cls._MAX_PROMPT_CACHE_BREAKPOINTS:
            return

        messages = payloads.get("messages")
        if not isinstance(messages, list) or not messages:
            return

        last_msg = messages[-1]
        last_content = last_msg.get("content") if isinstance(last_msg, dict) else None
        if (
            isinstance(last_msg, dict)
            and last_msg.get("role") == "user"
            and isinstance(last_content, list)
            and any(
                isinstance(block, dict) and block.get("type") == "tool_result"
                for block in last_content
            )
        ):
            updated, _already_cached = self_or_cls._with_message_cache_control(
                last_msg, prefer_tool_result=True, cache_control=cache_control
            )
            if updated is not None:
                new_messages = list(messages)
                new_messages[-1] = updated
                payloads["messages"] = new_messages
            return

        if len(messages) < 2:
            return
        for idx in range(len(messages) - 2, -1, -1):
            msg = messages[idx]
            if not isinstance(msg, dict):
                continue
            updated, already_cached = self_or_cls._with_message_cache_control(
                msg, cache_control=cache_control
            )
            if already_cached:
                return
            if updated is not None:
                new_messages = list(messages)
                new_messages[idx] = updated
                payloads["messages"] = new_messages
                return

    @asynccontextmanager
    async def _open_messages_request(
        self,
        payloads: dict[str, Any],
        extra_body: dict[str, Any],
        *,
        stream: bool,
        conversation_id: str | None,
        request_max_retries: int | None,
    ) -> AsyncIterator[tuple[Any, Any]]:
        """Open an Anthropic Messages call with safe 1h TTL downgrade on relays."""
        model_name = str(
            extra_body.get("model") or payloads.get("model") or self.get_model()
        ).strip()
        active_payloads = payloads
        retried_without_ttl = False

        def _create_request():
            if stream:
                return self.client.messages.stream(
                    **active_payloads,
                    extra_body=extra_body,
                    extra_headers=build_conversation_headers(conversation_id),
                )
            return self.client.messages.create(
                **active_payloads,
                stream=False,
                extra_body=extra_body,
                extra_headers=build_conversation_headers(conversation_id),
            )

        while True:
            entered = False
            try:
                async with chat_request(
                    self,
                    "Anthropic",
                    model_name,
                    _create_request,
                    conversation_id=conversation_id,
                    max_attempts=request_max_retries,
                    streaming=stream,
                ) as result:
                    entered = True
                    yield result
                return
            except Exception as exc:
                if (
                    entered
                    or retried_without_ttl
                    or not self._is_unsupported_cache_ttl_error(exc)
                ):
                    raise
                stripped_payloads, changed = self._strip_cache_control_ttl(
                    active_payloads
                )
                if not changed:
                    raise
                self._mark_extended_ttl_unsupported(model_name)
                logger.info(
                    "Anthropic endpoint rejected extended cache TTL for model %s; "
                    "falling back to default ephemeral cache_control for %ds.",
                    model_name,
                    int(self._PROMPT_CACHE_TTL_NEGATIVE_SECONDS),
                )
                active_payloads = stripped_payloads
                retried_without_ttl = True

    async def _query(
        self,
        payloads: dict,
        tools: ToolSet | None,
        *,
        request_max_retries: int | None = None,
        conversation_id: str | None = None,
    ) -> LLMResponse:
        if tools:
            if tool_list := tools.get_func_desc_anthropic_style():
                payloads["tools"] = tool_list
                payloads["tool_choice"] = self._normalize_tool_choice(
                    payloads.get("tool_choice", "auto")
                )

        extra_body = self.provider_config.get("custom_extra_body") or {}
        if not isinstance(extra_body, dict):
            # An explicit null or malformed custom body carries nothing to merge.
            extra_body = {}
        # Server-side tools declared in the custom body (e.g. web search on
        # Anthropic-compatible endpoints) must coexist with the registered
        # function tools: extra_body replaces same-named top-level keys,
        # which would silently drop them. Tool definitions get the same
        # override semantics: a custom tool replaces a registered tool of
        # the same name instead of duplicating it (the API rejects duplicate
        # tool names).
        custom_tools = extra_body.get("tools")
        if isinstance(custom_tools, list) and isinstance(payloads.get("tools"), list):
            merged = {}
            for tool in [*payloads["tools"], *custom_tools]:
                key = tool.get("name") if isinstance(tool, dict) else None
                merged[key if key else ("_", id(tool))] = tool
            payloads["tools"] = list(merged.values())
            extra_body = {k: v for k, v in extra_body.items() if k != "tools"}

        payloads.setdefault("max_tokens", self._DEFAULT_MAX_TOKENS)
        self._apply_thinking_config(payloads)
        self._sanitize_assistant_messages(payloads)
        model_name = str(
            extra_body.get("model") or payloads.get("model") or self.get_model()
        ).strip()
        self._apply_explicit_prompt_cache_breakpoints(payloads, model_name=model_name)

        try:
            async with self._open_messages_request(
                payloads,
                extra_body,
                stream=False,
                conversation_id=conversation_id,
                request_max_retries=request_max_retries,
            ) as (completion, request):
                if isinstance(completion, Message) and completion.usage is not None:
                    request.usage = self._extract_usage(completion.usage)
        except httpx.RequestError as e:
            proxy = self.provider_config.get("proxy", "")
            log_connection_failure("Anthropic", e, proxy)
            raise
        except Exception as e:
            if is_connection_error(e):
                proxy = self.provider_config.get("proxy", "")
                log_connection_failure("Anthropic", e, proxy)
            raise

        assert isinstance(completion, Message)
        logger.debug(f"completion: {completion}")

        # Anthropic-compatible endpoints may answer HTTP 200 with a null
        # content field instead of an empty list; `not` covers both.
        if not completion.content:
            raise EmptyModelOutputError(
                f"Anthropic completion is empty. completion_id={completion.id}"
            )

        llm_response = LLMResponse(role="assistant")

        text_parts: list[str] = []
        for content_block in completion.content:
            if content_block.type == "text":
                # Responses with web search/citations carry several text blocks;
                # concatenate them like the streaming path does.
                text_parts.append(str(content_block.text))

            if content_block.type == "thinking":
                reasoning_content = str(content_block.thinking).strip()
                llm_response.reasoning_content = reasoning_content
                llm_response.reasoning_signature = content_block.signature

            if content_block.type == "tool_use":
                llm_response.tools_call_args.append(content_block.input)
                llm_response.tools_call_name.append(content_block.name)
                llm_response.tools_call_ids.append(content_block.id)

        if text_parts:
            llm_response.completion_text = "".join(text_parts).strip()

        llm_response.id = completion.id
        llm_response.usage = self._extract_usage(completion.usage)

        # Handle cases where completion only contains ThinkingBlock (e.g., MiniMax max_tokens)
        # When stop_reason='max_tokens', the model may return only thinking content
        # This is valid and should not raise an exception
        if not llm_response.completion_text and not llm_response.tools_call_args:
            # Guard clause: raise early if no valid content at all
            if not llm_response.reasoning_content:
                raise EmptyModelOutputError(
                    "Anthropic completion has no usable output. "
                    f"completion_id={completion.id}, stop_reason={completion.stop_reason}"
                )

            # We have reasoning content (ThinkingBlock) - this is valid
            stop_reason = getattr(completion, "stop_reason", "unknown")
            logger.debug(
                f"Completion contains only ThinkingBlock (stop_reason={stop_reason})"
            )
            llm_response.completion_text = ""  # Ensure empty string, not None

        self._ensure_usable_response(
            llm_response,
            completion_id=completion.id,
            stop_reason=completion.stop_reason,
        )
        return llm_response

    async def _query_stream(
        self,
        payloads: dict,
        tools: ToolSet | None,
        *,
        request_max_retries: int | None = None,
        conversation_id: str | None = None,
    ) -> AsyncGenerator[LLMResponse, None]:
        if tools:
            if tool_list := tools.get_func_desc_anthropic_style():
                payloads["tools"] = tool_list
                payloads["tool_choice"] = self._normalize_tool_choice(
                    payloads.get("tool_choice", "auto")
                )

        # 用于累积工具调用信息
        tool_use_buffer = {}
        # 用于累积最终结果
        final_text = ""
        final_tool_calls = []
        id = None
        usage = TokenUsage()
        extra_body = self.provider_config.get("custom_extra_body") or {}
        if not isinstance(extra_body, dict):
            extra_body = {}
        # See _query: custom server-side tools must not replace the
        # registered function tools, and a name collision overrides
        # instead of duplicating.
        custom_tools = extra_body.get("tools")
        if isinstance(custom_tools, list) and isinstance(payloads.get("tools"), list):
            merged = {}
            for tool in [*payloads["tools"], *custom_tools]:
                key = tool.get("name") if isinstance(tool, dict) else None
                merged[key if key else ("_", builtins.id(tool))] = tool
            payloads["tools"] = list(merged.values())
            extra_body = {k: v for k, v in extra_body.items() if k != "tools"}
        reasoning_content = ""
        reasoning_signature = ""

        payloads.setdefault("max_tokens", self._DEFAULT_MAX_TOKENS)
        self._apply_thinking_config(payloads)
        self._sanitize_assistant_messages(payloads)
        model_name = str(
            extra_body.get("model") or payloads.get("model") or self.get_model()
        ).strip()
        self._apply_explicit_prompt_cache_breakpoints(payloads, model_name=model_name)

        async with self._open_messages_request(
            payloads,
            extra_body,
            stream=True,
            conversation_id=conversation_id,
            request_max_retries=request_max_retries,
        ) as (stream, request):
            assert isinstance(stream, anthropic.AsyncMessageStream)
            async for event in stream:
                if event.type == "message_start":
                    # the usage contains input token usage
                    id = event.message.id
                    usage = self._extract_usage(event.message.usage)
                    if event.message.usage is not None:
                        request.usage = usage
                if event.type == "content_block_start":
                    if event.content_block.type == "text":
                        # 文本块开始
                        yield LLMResponse(
                            role="assistant",
                            completion_text="",
                            is_chunk=True,
                            usage=usage,
                            id=id,
                        )
                    elif event.content_block.type == "tool_use":
                        # 工具使用块开始，初始化缓冲区
                        # Keep the input from the start event; streamed deltas
                        # replace it only when they carry JSON.
                        start_input = event.content_block.input
                        tool_use_buffer[event.index] = {
                            "id": event.content_block.id,
                            "name": event.content_block.name,
                            "input": start_input
                            if isinstance(start_input, dict)
                            else {},
                        }

                elif event.type == "content_block_delta":
                    request.mark_first_token()
                    if event.delta.type == "text_delta":
                        # 文本增量
                        final_text += event.delta.text
                        yield LLMResponse(
                            role="assistant",
                            completion_text=event.delta.text,
                            is_chunk=True,
                            usage=usage,
                            id=id,
                        )
                    elif event.delta.type == "thinking_delta":
                        # 思考增量
                        reasoning = event.delta.thinking
                        if reasoning:
                            yield LLMResponse(
                                role="assistant",
                                reasoning_content=reasoning,
                                is_chunk=True,
                                usage=usage,
                                id=id,
                                reasoning_signature=reasoning_signature or None,
                            )
                            reasoning_content += reasoning
                    elif event.delta.type == "signature_delta":
                        reasoning_signature = event.delta.signature
                    elif event.delta.type == "input_json_delta":
                        # 工具调用参数增量
                        if event.index in tool_use_buffer:
                            # 累积 JSON 输入
                            if "input_json" not in tool_use_buffer[event.index]:
                                tool_use_buffer[event.index]["input_json"] = ""
                            tool_use_buffer[event.index]["input_json"] += (
                                event.delta.partial_json
                            )

                elif event.type == "content_block_stop":
                    # 内容块结束
                    if event.index in tool_use_buffer:
                        # 解析完整的工具调用
                        tool_info = tool_use_buffer[event.index]
                        try:
                            # 无参数的工具只会收到一个空的 partial_json
                            if tool_info.get("input_json"):
                                tool_info["input"] = json.loads(tool_info["input_json"])

                            # 添加到最终结果
                            final_tool_calls.append(
                                {
                                    "id": tool_info["id"],
                                    "name": tool_info["name"],
                                    "input": tool_info["input"],
                                },
                            )

                            yield LLMResponse(
                                role="tool",
                                completion_text="",
                                tools_call_args=[tool_info["input"]],
                                tools_call_name=[tool_info["name"]],
                                tools_call_ids=[tool_info["id"]],
                                is_chunk=True,
                                usage=usage,
                                id=id,
                            )
                        except json.JSONDecodeError:
                            # JSON 解析失败，跳过这个工具调用
                            logger.warning(f"工具调用参数 JSON 解析失败: {tool_info}")

                        # 清理缓冲区
                        del tool_use_buffer[event.index]

                elif event.type == "message_delta":
                    if event.usage:
                        self._update_usage(usage, event.usage)
                        request.usage = usage

        # 返回最终的完整结果
        final_response = LLMResponse(
            role="assistant",
            completion_text=final_text,
            is_chunk=False,
            usage=usage,
            id=id,
            reasoning_content=reasoning_content,
            reasoning_signature=reasoning_signature or None,
        )

        if final_tool_calls:
            final_response.tools_call_args = [
                call["input"] for call in final_tool_calls
            ]
            final_response.tools_call_name = [call["name"] for call in final_tool_calls]
            final_response.tools_call_ids = [call["id"] for call in final_tool_calls]

        self._ensure_usable_response(
            final_response,
            completion_id=id,
            stop_reason=None,
        )
        yield final_response

    async def text_chat(
        self,
        prompt=None,
        session_id=None,
        image_urls=None,
        audio_urls=None,
        func_tool=None,
        contexts=None,
        system_prompt=None,
        tool_calls_result=None,
        model=None,
        extra_user_content_parts=None,
        tool_choice: Literal["auto", "any", "tool", "none"] | dict[str, str] = "auto",
        request_max_retries: int | None = None,
        **kwargs,
    ) -> LLMResponse:
        conversation_id = kwargs.pop("conversation_id", None)
        if contexts is None:
            contexts = []
        new_record = None
        if prompt is not None:
            new_record = await self.assemble_context(
                prompt or "",
                image_urls,
                audio_urls,
                extra_user_content_parts,
            )
        context_query = self._ensure_message_to_dicts(contexts)
        if new_record:
            context_query.append(new_record)

        if system_prompt:
            context_query.insert(0, {"role": "system", "content": system_prompt})

        for part in context_query:
            if "_no_save" in part:
                del part["_no_save"]

        # tool calls result
        if tool_calls_result:
            if not isinstance(tool_calls_result, list):
                context_query.extend(tool_calls_result.to_openai_messages())
            else:
                for tool_call_result in tool_calls_result:
                    context_query.extend(tool_call_result.to_openai_messages())

        system_prompt, new_messages = self._prepare_payload(context_query)

        model = model or self.get_model()

        payloads = {"messages": new_messages, "model": model}
        if func_tool and not func_tool.empty():
            payloads["tool_choice"] = tool_choice

        # Anthropic has a different way of handling system prompts
        if system_prompt:
            payloads["system"] = (
                [{"type": "text", "text": system_prompt}]
                if isinstance(system_prompt, str)
                else system_prompt
            )

        llm_response = None
        try:
            query_kwargs = {}
            if conversation_id:
                query_kwargs["conversation_id"] = conversation_id
            llm_response = await self._query(
                payloads,
                func_tool,
                request_max_retries=request_max_retries,
                **query_kwargs,
            )
        except Exception as e:
            raise e

        return llm_response

    async def text_chat_stream(
        self,
        prompt=None,
        session_id=None,
        image_urls=None,
        audio_urls=None,
        func_tool=None,
        contexts=None,
        system_prompt=None,
        tool_calls_result=None,
        model=None,
        extra_user_content_parts=None,
        tool_choice: Literal["auto", "any", "tool", "none"] | dict[str, str] = "auto",
        request_max_retries: int | None = None,
        **kwargs,
    ):
        conversation_id = kwargs.pop("conversation_id", None)
        if contexts is None:
            contexts = []
        new_record = None
        if prompt is not None:
            new_record = await self.assemble_context(
                prompt or "",
                image_urls,
                audio_urls,
                extra_user_content_parts,
            )
        context_query = self._ensure_message_to_dicts(contexts)
        if new_record:
            context_query.append(new_record)
        if system_prompt:
            context_query.insert(0, {"role": "system", "content": system_prompt})

        for part in context_query:
            if "_no_save" in part:
                del part["_no_save"]

        # tool calls result
        if tool_calls_result:
            if not isinstance(tool_calls_result, list):
                context_query.extend(tool_calls_result.to_openai_messages())
            else:
                for tool_call_result in tool_calls_result:
                    context_query.extend(tool_call_result.to_openai_messages())

        system_prompt, new_messages = self._prepare_payload(context_query)

        model = model or self.get_model()

        payloads = {"messages": new_messages, "model": model}
        if func_tool and not func_tool.empty():
            payloads["tool_choice"] = tool_choice

        # Anthropic has a different way of handling system prompts
        if system_prompt:
            payloads["system"] = (
                [{"type": "text", "text": system_prompt}]
                if isinstance(system_prompt, str)
                else system_prompt
            )

        query_kwargs = {}
        if conversation_id:
            query_kwargs["conversation_id"] = conversation_id
        async with aclosing(
            self._query_stream(
                payloads,
                func_tool,
                request_max_retries=request_max_retries,
                **query_kwargs,
            )
        ) as responses:
            async for llm_response in responses:
                yield llm_response

    def _detect_image_mime_type(self, data: bytes) -> str:
        """根据图片二进制数据的 magic bytes 检测 MIME 类型"""
        if data[:8] == b"\x89PNG\r\n\x1a\n":
            return "image/png"
        if data[:2] == b"\xff\xd8":
            return "image/jpeg"
        if data[:6] in (b"GIF87a", b"GIF89a"):
            return "image/gif"
        if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
            return "image/webp"
        return "image/jpeg"

    async def assemble_context(
        self,
        text: str,
        image_urls: list[str] | None = None,
        audio_urls: list[str] | None = None,
        extra_user_content_parts: list[ContentPart] | None = None,
    ):
        """组装上下文，支持文本和图片"""

        async def resolve_image_url(image_url: str) -> dict | None:
            image_data = await resolve_media_ref_to_base64_data(
                image_url,
                media_type="image",
            )
            if not image_data:
                logger.warning("图片预处理结果为空，将忽略。")
                return None

            return {
                "type": "image",
                "source": {
                    "type": "base64",
                    "media_type": image_data.mime_type,
                    "data": image_data.base64_data,
                },
            }

        content = []

        # 1. 用户原始发言（OpenAI 建议：用户发言在前）
        if text:
            content.append({"type": "text", "text": text})
        elif image_urls:
            # 如果没有文本但有图片，添加占位文本
            content.append({"type": "text", "text": "[Image]"})
        elif audio_urls:
            content.append({"type": "text", "text": "[Audio]"})
        elif extra_user_content_parts:
            # 如果只有额外内容块，也需要添加占位文本
            content.append({"type": "text", "text": " "})

        # 2. 额外的内容块（系统提醒、指令等）
        if extra_user_content_parts:
            for block in extra_user_content_parts:
                if isinstance(block, TextPart):
                    content.append({"type": "text", "text": block.text})
                elif isinstance(block, ImageURLPart):
                    image_dict = await resolve_image_url(block.image_url.url)
                    if image_dict:
                        content.append(image_dict)
                elif isinstance(block, AudioURLPart):
                    content.append({"type": "text", "text": "[Audio]"})
                else:
                    raise ValueError(f"不支持的额外内容块类型: {type(block)}")

        # 3. 图片内容
        if image_urls:
            for image_url in image_urls:
                image_dict = await resolve_image_url(image_url)
                if image_dict:
                    content.append(image_dict)
        if audio_urls:
            for _audio_path in audio_urls:
                content.append({"type": "text", "text": "[Audio]"})

        # 如果只有主文本且没有额外内容块和图片，返回简单格式以保持向后兼容
        if (
            text
            and not extra_user_content_parts
            and not image_urls
            and not audio_urls
            and len(content) == 1
            and content[0]["type"] == "text"
        ):
            return {"role": "user", "content": content[0]["text"]}

        # 否则返回多模态格式
        return {"role": "user", "content": content}

    async def encode_image_bs64(self, image_url: str) -> tuple[str, str]:
        """将图片转换为 base64，同时检测实际 MIME 类型"""
        image_data = await resolve_media_ref_to_base64_data(
            image_url,
            media_type="image",
            strict=True,
        )
        if image_data is None:
            raise RuntimeError(
                f"Failed to encode image data: {describe_media_ref(image_url)}"
            )
        return image_data.to_data_url(), image_data.mime_type

    def get_current_key(self) -> str:
        return self.chosen_api_key

    async def get_models(self) -> list[str]:
        models_str = []
        models = await retry_provider_request(
            "Anthropic",
            lambda: self.client.models.list(),
        )
        models = sorted(models.data, key=lambda x: x.id)
        for model in models:
            models_str.append(model.id)
        return models_str

    def set_key(self, key: str) -> None:
        self.chosen_api_key = key

    async def terminate(self):
        if self.client:
            await self.client.close()
