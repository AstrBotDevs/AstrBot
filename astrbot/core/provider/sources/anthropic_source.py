import asyncio
import base64
import builtins
import json
import random
from collections.abc import AsyncGenerator
from contextlib import aclosing
from typing import Any, Literal

import httpx
from anthropic import AsyncAnthropic
from anthropic.types import Message
from anthropic.types.message_delta_usage import MessageDeltaUsage
from anthropic.types.usage import Usage

from astrbot import logger
from astrbot.api.provider import Provider
from astrbot.core.agent.message import AudioURLPart, ContentPart, ImageURLPart, TextPart
from astrbot.core.exceptions import EmptyModelOutputError, ToolCallArgumentError
from astrbot.core.provider.entities import (
    LLMResponse,
    TokenUsage,
    parse_tool_call_arguments,
)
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

    def _get_replay_endpoint(self) -> str:
        """Return the effective Anthropic endpoint URL for replay origin scoping."""
        base_url = getattr(self, "base_url", None)
        if isinstance(base_url, str) and base_url.strip():
            return base_url.strip().rstrip("/")
        raw_api_base = str(
            (getattr(self, "provider_config", None) or {}).get("api_base")
            or "https://api.anthropic.com"
        ).strip()
        return raw_api_base.rstrip("/").removesuffix("/v1")

    def _init_api_key(self, provider_config: dict) -> None:
        self.chosen_api_key: str = ""
        self.api_keys: list = super().get_keys()
        self.chosen_api_key = self.api_keys[0] if len(self.api_keys) > 0 else ""
        self._client_request_counts: dict[int, int] = {}
        self._retired_clients: dict[int, Any] = {}
        self._create_client(provider_config, self.chosen_api_key)

    def _create_client(self, provider_config: dict, api_key: str) -> None:
        """Build an SDK client whose credentials match ``chosen_api_key``.

        Key rotation goes through here as well: only changing the stored key
        would leave the SDK client (and its X-Api-Key header) on the old key.
        """
        if not api_key.strip():
            raise ValueError(
                "Anthropic API Key is required. Configure and save it first."
            )
        # SDK 2.x uses Bearer auth; compatible endpoints may require X-Api-Key.
        default_headers = {"X-Api-Key": api_key}
        for name, value in (self.custom_headers or {}).items():
            # Match older SDK casing to avoid duplicate API key headers.
            name = "X-Api-Key" if name.lower() == "x-api-key" else name
            default_headers[name] = value
        # Subclass credentials (e.g. Token Plan Bearer tokens) must follow the
        # active key instead of staying on the key captured at setup time.
        # Normalize casing so a user-supplied lowercase "authorization" cannot
        # survive as a duplicate header next to the rotated one.
        for name, value in self._credential_headers(api_key).items():
            for existing in list(default_headers):
                if existing.lower() == name.lower():
                    del default_headers[existing]
            default_headers[name] = value
        # Construct first: if this raises, the previous client and its key
        # must stay installed so later rotation decisions stay consistent.
        http_client = self._create_http_client(provider_config)
        try:
            new_client = AsyncAnthropic(
                api_key=api_key,
                timeout=self.timeout,
                max_retries=0,  # Retry each attempt through the AstrBot request wrapper.
                base_url=self.base_url,
                default_headers=default_headers,
                http_client=http_client,
            )
        except Exception:
            # A proxy HTTP client built for a failed construction must not
            # leak its connections; the previous client stays installed.
            if http_client is not None:
                self._close_client_soon(http_client)
            raise
        previous_client = getattr(self, "client", None)
        self.chosen_api_key = api_key
        self.client = new_client
        if previous_client is not None and previous_client is not new_client:
            self._retire_client(previous_client)

    def _credential_headers(self, api_key: str) -> dict[str, str]:
        """Credential headers that must follow the key used for this client.

        Applied after custom headers, so subclasses authenticating with
        ``Authorization: Bearer <key>`` rotate cleanly. User-configured
        ``X-Api-Key`` overrides keep their existing precedence.
        """
        return {}

    def _retire_client(self, client) -> None:
        """Retire a replaced client without interrupting its in-flight work."""
        retired = self.__dict__.setdefault("_retired_clients", {})
        counts = self.__dict__.setdefault("_client_request_counts", {})
        if counts.get(id(client)):
            # Another request/stream is still using it; the last release closes it.
            retired[id(client)] = client
            return
        self._close_client_soon(client)

    def _acquire_client(self):
        """Pin the current client for one attempt and track its key pairing."""
        client = self.client
        counts = self.__dict__.setdefault("_client_request_counts", {})
        counts[id(client)] = counts.get(id(client), 0) + 1
        return client

    def _release_client(self, client) -> None:
        """Release one attempt; close the client once retired and unused."""
        counts = self.__dict__.setdefault("_client_request_counts", {})
        remaining = counts.get(id(client), 1) - 1
        if remaining > 0:
            counts[id(client)] = remaining
            return
        counts.pop(id(client), None)
        retired = self.__dict__.setdefault("_retired_clients", {})
        if retired.pop(id(client), None) is not None:
            self._close_client_soon(client)

    def _close_client_soon(self, client) -> None:
        """Close a replaced SDK/HTTP client without making set_key asynchronous."""
        close = getattr(client, "close", None) or getattr(client, "aclose", None)
        if close is None:
            return

        async def _close() -> None:
            try:
                await close()
            except Exception as e:  # noqa: BLE001
                logger.debug(f"Failed to close replaced Anthropic client: {e}")

        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            # No running loop (synchronous setup code): keep the client on the
            # retired list so terminate() closes it instead of leaking it.
            self.__dict__.setdefault("_retired_clients", {})[id(client)] = client
            return
        # Keep a strong reference so the close is not garbage-collected early.
        tasks = self.__dict__.setdefault("_close_tasks", set())
        task = loop.create_task(_close())
        tasks.add(task)
        task.add_done_callback(tasks.discard)

    @staticmethod
    def _get_error_status_code(error: Exception) -> int | None:
        for attr in ("status_code", "status", "code"):
            value = getattr(error, attr, None)
            if isinstance(value, int):
                return value
        response = getattr(error, "response", None)
        status_code = getattr(response, "status_code", None)
        return status_code if isinstance(status_code, int) else None

    def _rotate_api_key(
        self,
        error: Exception,
        request_key: str,
        available_api_keys: list[str],
    ) -> bool:
        """Drop the key that actually failed and select a remaining one.

        ``request_key`` is the key paired with the failed attempt, not whatever
        the shared provider state points to now: a concurrent request may have
        already rotated away. Returns True when a retry with another key is
        ready; non-credential errors, an exhausted pool, and replacement
        construction failures let the caller re-raise the original error.
        """
        status_code = self._get_error_status_code(error)
        if status_code not in (401, 403, 429):
            return False
        if request_key in available_api_keys:
            available_api_keys.remove(request_key)
        if not available_api_keys:
            return False
        current_key = getattr(self, "chosen_api_key", "")
        already_rotated = (
            current_key
            and current_key != request_key
            and current_key in available_api_keys
        )
        if not already_rotated:
            # Nobody has rotated away from the rejected key yet, so this request
            # performs the switch itself; otherwise the current key is adopted.
            try:
                self.set_key(random.choice(available_api_keys))
            except Exception:
                return False
        logger.warning(
            "Anthropic request was rejected (status=%s); retrying with a different "
            "configured API key (%d candidate(s) left in this request pool).",
            status_code,
            len(available_api_keys),
        )
        return True

    def _remaining_api_keys(self) -> list[str]:
        # Drop blank entries and duplicates up front: rotating onto an empty
        # key would mask the real authentication error with a config error.
        keys: list[str] = []
        for key in [
            *(getattr(self, "api_keys", None) or []),
            getattr(self, "chosen_api_key", ""),
        ]:
            if isinstance(key, str) and key.strip() and key not in keys:
                keys.append(key)
        return keys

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

    def _prepare_payload(
        self,
        messages: list[dict],
        *,
        replay_origin: str | None = None,
    ):
        """准备 Anthropic API 的请求 payload

        Args:
            messages: OpenAI 格式的消息列表，包含用户输入和系统提示等信息
            replay_origin: Expected replay origin fingerprint for this request.
        Returns:
            system_prompt: 系统提示内容
            new_messages: 处理后的消息列表，去除系统提示

        """
        expected_origin = replay_origin or self.get_replay_origin()
        # Anthropic takes a single system field, so every system message
        # (persona, file extract results, plugin additions) must be merged
        # instead of letting the last one replace the others.
        system_parts: list[str | list] = []
        new_messages = []
        for message in messages:
            if message["role"] == "system":
                system_parts.append(message["content"] or "<empty system prompt>")
            elif message["role"] == "assistant":
                blocks = []
                reasoning_content = ""
                thinking_signature = ""
                if isinstance(message["content"], str) and message["content"].strip():
                    blocks.append({"type": "text", "text": message["content"]})
                elif isinstance(message["content"], list):
                    for part in message["content"]:
                        if part.get("type") == "think":
                            if part.get("replay_origin") != expected_origin:
                                continue
                            raw_sig = part.get("encrypted")
                            if isinstance(raw_sig, str) and raw_sig:
                                # only pick the last matching signed think part for now
                                reasoning_content = str(part.get("think") or "")
                                thinking_signature = raw_sig
                        else:
                            blocks.append(part)

                if thinking_signature:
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

        if all(isinstance(part, str) for part in system_parts):
            system_prompt = "\n\n".join(system_parts)
        else:
            system_prompt = []
            for part in system_parts:
                if isinstance(part, str):
                    system_prompt.append({"type": "text", "text": part})
                else:
                    system_prompt.extend(part)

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
    def _apply_explicit_prompt_cache_breakpoints(cls, payloads: dict) -> None:
        system_blocks = payloads.get("system")
        if not isinstance(system_blocks, list) or not system_blocks:
            return

        last_block = system_blocks[-1]
        if isinstance(last_block, dict) and "cache_control" not in last_block:
            last_block["cache_control"] = dict(cls._PROMPT_CACHE_CONTROL)

    async def _query(
        self,
        payloads: dict,
        tools: ToolSet | None,
        *,
        request_max_retries: int | None = None,
        conversation_id: str | None = None,
    ) -> LLMResponse:
        """Run one logical request, trying the remaining keys on auth failures."""
        available_api_keys = self._remaining_api_keys()
        while True:
            # Pin key and client together: a concurrent rotation must not
            # change which credential this attempt is judged by.
            request_key = getattr(self, "chosen_api_key", "")
            request_client = self._acquire_client()
            # With a spare key available, rotate on 429 immediately instead of
            # backing off and retrying the same throttled key in place.
            retry_rate_limits = len(available_api_keys) <= 1
            try:
                return await self._query_once(
                    payloads,
                    tools,
                    client=request_client,
                    request_max_retries=request_max_retries,
                    conversation_id=conversation_id,
                    retry_rate_limits=retry_rate_limits,
                )
            except Exception as error:
                if not self._rotate_api_key(error, request_key, available_api_keys):
                    raise
            finally:
                self._release_client(request_client)

    async def _query_once(
        self,
        payloads: dict,
        tools: ToolSet | None,
        *,
        client=None,
        request_max_retries: int | None = None,
        conversation_id: str | None = None,
        retry_rate_limits: bool = True,
    ) -> LLMResponse:
        request_client = client or self.client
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
        self._apply_explicit_prompt_cache_breakpoints(payloads)
        self._apply_thinking_config(payloads)
        self._sanitize_assistant_messages(payloads)

        try:
            async with chat_request(
                self,
                "Anthropic",
                extra_body.get("model") or payloads.get("model") or self.get_model(),
                lambda: request_client.messages.create(
                    **payloads,
                    stream=False,
                    extra_body=extra_body,
                    extra_headers=build_conversation_headers(conversation_id),
                ),
                conversation_id=conversation_id,
                max_attempts=request_max_retries,
                retry_rate_limits=retry_rate_limits,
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

        replay_origin = self.get_replay_origin(
            model=payloads.get("model"),
            extra_body=extra_body,
        )
        llm_response = LLMResponse(role="assistant")
        llm_response.finish_reason = (
            "length"
            if completion.stop_reason == "max_tokens"
            else completion.stop_reason
        )

        text_parts: list[str] = []
        seen_call_ids: set[str] = set()
        has_ambiguous_ids = False
        for content_block in completion.content:
            if content_block.type == "text":
                # Responses with web search/citations carry several text blocks;
                # concatenate them like the streaming path does.
                text_parts.append(str(content_block.text))

            if content_block.type == "thinking":
                # Preserve exact signed text without stripping whitespace.
                llm_response.reasoning_content = str(content_block.thinking)
                llm_response.reasoning_signature = content_block.signature
                llm_response.replay_origin = (
                    replay_origin if content_block.signature else None
                )

            if content_block.type == "tool_use":
                raw_id = content_block.id
                stripped_id = raw_id.strip() if isinstance(raw_id, str) else ""
                if not stripped_id or stripped_id in seen_call_ids:
                    has_ambiguous_ids = True
                else:
                    seen_call_ids.add(stripped_id)
                tool_input, arg_err = parse_tool_call_arguments(content_block.input)
                if arg_err is not None:
                    error_key = raw_id if isinstance(raw_id, str) else ""
                    llm_response.tools_call_errors[error_key] = arg_err
                llm_response.tools_call_args.append(tool_input)
                llm_response.tools_call_name.append(content_block.name)
                llm_response.tools_call_ids.append(content_block.id)

        if (
            llm_response.tools_call_errors or llm_response.is_truncated
        ) and has_ambiguous_ids:
            raise ToolCallArgumentError(
                "Anthropic returned truncated or invalid tool calls with empty or "
                "duplicate tool call IDs; tool execution was skipped."
            )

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
        """Streaming counterpart of _query with the same key rotation.

        A key is only swapped before the first chunk: replaying an answer
        that was already partially delivered would duplicate its content.
        """
        available_api_keys = self._remaining_api_keys()
        while True:
            request_key = getattr(self, "chosen_api_key", "")
            request_client = self._acquire_client()
            retry_rate_limits = len(available_api_keys) <= 1
            emitted = False
            try:
                async with aclosing(
                    self._query_stream_once(
                        payloads,
                        tools,
                        client=request_client,
                        request_max_retries=request_max_retries,
                        conversation_id=conversation_id,
                        retry_rate_limits=retry_rate_limits,
                    )
                ) as responses:
                    async for response in responses:
                        emitted = True
                        yield response
                return
            except Exception as error:
                if emitted or not self._rotate_api_key(
                    error, request_key, available_api_keys
                ):
                    raise
            finally:
                self._release_client(request_client)

    async def _query_stream_once(
        self,
        payloads: dict,
        tools: ToolSet | None,
        *,
        client=None,
        request_max_retries: int | None = None,
        conversation_id: str | None = None,
        retry_rate_limits: bool = True,
    ) -> AsyncGenerator[LLMResponse, None]:
        request_client = client or self.client
        if tools:
            if tool_list := tools.get_func_desc_anthropic_style():
                payloads["tools"] = tool_list
                payloads["tool_choice"] = self._normalize_tool_choice(
                    payloads.get("tool_choice", "auto")
                )

        # 用于累积工具调用信息
        tool_use_buffer: dict[int, dict[str, Any]] = {}
        completed_tool_blocks: list[dict[str, Any]] = []
        # 用于累积最终结果
        final_text = ""
        final_tool_calls: list[dict[str, Any]] = []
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
        stop_reason: str | None = None
        saw_message_stop = False

        payloads.setdefault("max_tokens", self._DEFAULT_MAX_TOKENS)
        self._apply_explicit_prompt_cache_breakpoints(payloads)
        self._apply_thinking_config(payloads)
        self._sanitize_assistant_messages(payloads)
        replay_origin = self.get_replay_origin(
            model=payloads.get("model"),
            extra_body=extra_body,
        )

        # Use the raw SSE stream so Anthropic SDK's incremental jiter parser
        # cannot raise ahead of AstrBot's tool-call argument validation.
        async with chat_request(
            self,
            "Anthropic",
            extra_body.get("model") or payloads.get("model") or self.get_model(),
            lambda: request_client.messages.create(
                **payloads,
                stream=True,
                extra_body=extra_body,
                extra_headers=build_conversation_headers(conversation_id),
            ),
            conversation_id=conversation_id,
            max_attempts=request_max_retries,
            streaming=True,
            retry_rate_limits=retry_rate_limits,
        ) as (stream, request):
            async for event in stream:
                if event.type == "message_start":
                    # the usage contains input token usage
                    id = event.message.id
                    usage = self._extract_usage(event.message.usage)
                    if event.message.usage is not None:
                        request.usage = usage
                elif event.type == "content_block_start":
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
                        tool_use_buffer[event.index] = {
                            "id": event.content_block.id,
                            "name": event.content_block.name,
                            "start_input": event.content_block.input,
                            "input_json": "",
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
                                replay_origin=replay_origin
                                if reasoning_signature
                                else None,
                            )
                            reasoning_content += reasoning
                    elif event.delta.type == "signature_delta":
                        reasoning_signature = event.delta.signature
                    elif event.delta.type == "input_json_delta":
                        if event.index in tool_use_buffer:
                            tool_use_buffer[event.index]["input_json"] += (
                                event.delta.partial_json
                            )

                elif event.type == "content_block_stop":
                    if event.index in tool_use_buffer:
                        completed_tool_blocks.append(tool_use_buffer.pop(event.index))

                elif event.type == "message_delta":
                    if event.delta.stop_reason is not None:
                        stop_reason = event.delta.stop_reason
                    if event.usage:
                        self._update_usage(usage, event.usage)
                        request.usage = usage

                elif event.type == "message_stop":
                    saw_message_stop = True

        if stop_reason == "max_tokens" and tool_use_buffer:
            for idx in sorted(tool_use_buffer):
                completed_tool_blocks.append(tool_use_buffer[idx])
            tool_use_buffer.clear()
        elif tool_use_buffer:
            raise ToolCallArgumentError(
                "Anthropic stream ended with an incomplete tool call; tool "
                "execution was skipped."
            )
        if completed_tool_blocks and not saw_message_stop and stop_reason is None:
            raise ToolCallArgumentError(
                "Anthropic stream ended without message_stop or stop_reason; tool "
                "execution was skipped."
            )

        tool_call_errors: dict[str, str] = {}
        seen_call_ids: set[str] = set()
        has_ambiguous_ids = False
        for tool_info in completed_tool_blocks:
            raw_id = tool_info["id"]
            stripped_id = raw_id.strip() if isinstance(raw_id, str) else ""
            if not stripped_id or stripped_id in seen_call_ids:
                has_ambiguous_ids = True
            else:
                seen_call_ids.add(stripped_id)
            raw_input = (
                tool_info["input_json"]
                if tool_info["input_json"].strip()
                else tool_info["start_input"]
            )
            parsed_input, arg_err = parse_tool_call_arguments(raw_input)
            if arg_err is not None:
                error_key = raw_id if isinstance(raw_id, str) else ""
                tool_call_errors[error_key] = arg_err
            final_tool_calls.append(
                {
                    "id": tool_info["id"],
                    "name": tool_info["name"],
                    "input": parsed_input,
                }
            )

        if (tool_call_errors or stop_reason == "max_tokens") and has_ambiguous_ids:
            raise ToolCallArgumentError(
                "Anthropic stream returned truncated or invalid tool calls with "
                "empty or duplicate tool call IDs; tool execution was skipped."
            )

        if stop_reason != "max_tokens":
            for tool_info in final_tool_calls:
                if tool_info["id"] in tool_call_errors:
                    continue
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

        # 返回最终的完整结果
        final_response = LLMResponse(
            role="assistant",
            completion_text=final_text,
            is_chunk=False,
            usage=usage,
            id=id,
            reasoning_content=reasoning_content,
            reasoning_signature=reasoning_signature or None,
            replay_origin=replay_origin if reasoning_signature else None,
            tools_call_errors=tool_call_errors,
            finish_reason="length" if stop_reason == "max_tokens" else stop_reason,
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
            stop_reason=stop_reason,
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

        model = model or self.get_model()
        replay_origin = self.get_replay_origin(model=model)
        system_prompt, new_messages = self._prepare_payload(
            context_query,
            replay_origin=replay_origin,
        )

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

        model = model or self.get_model()
        replay_origin = self.get_replay_origin(model=model)
        system_prompt, new_messages = self._prepare_payload(
            context_query,
            replay_origin=replay_origin,
        )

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
        # Model listing shares the chat rotation: a rejected key must not
        # break the dashboard when another configured key still works.
        available_api_keys = self._remaining_api_keys()
        while True:
            request_key = getattr(self, "chosen_api_key", "")
            request_client = self._acquire_client()
            retry_rate_limits = len(available_api_keys) <= 1
            try:
                models = await retry_provider_request(
                    "Anthropic",
                    lambda: request_client.models.list(),
                    retry_rate_limits=retry_rate_limits,
                )
                break
            except Exception as error:
                if not self._rotate_api_key(error, request_key, available_api_keys):
                    raise
            finally:
                self._release_client(request_client)
        models = sorted(models.data, key=lambda x: x.id)
        return [model.id for model in models]

    def set_key(self, key: str) -> None:
        # Rebuild the client so the new key is actually used for requests.
        self._create_client(self.provider_config, key)

    async def terminate(self):
        clients = []
        if getattr(self, "client", None) is not None:
            clients.append(self.client)
        clients.extend(getattr(self, "_retired_clients", {}).values())
        closed: set[int] = set()
        for client in clients:
            if id(client) in closed:
                continue
            closed.add(id(client))
            close = getattr(client, "close", None) or getattr(client, "aclose", None)
            if close is not None:
                await close()
        # Drain scheduled closes too, so replaced clients are not left open
        # when the provider is shut down right after a rotation.
        pending = [
            task for task in getattr(self, "_close_tasks", set()) if not task.done()
        ]
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
