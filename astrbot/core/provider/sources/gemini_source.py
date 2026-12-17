import asyncio
import base64
import hashlib
import json
import logging
import random
import re
import time
from collections.abc import AsyncGenerator
from contextlib import AsyncExitStack, aclosing
from typing import Literal, cast

import httpx
from google import genai
from google.genai import types
from google.genai.errors import APIError

import astrbot.core.message.components as Comp
from astrbot import logger
from astrbot.api.provider import Provider
from astrbot.core import astrbot_config
from astrbot.core.agent.context.token_counter import EstimateTokenCounter
from astrbot.core.agent.message import AudioURLPart, ContentPart, ImageURLPart, TextPart
from astrbot.core.exceptions import EmptyModelOutputError
from astrbot.core.i18n import get_config_locale, translate
from astrbot.core.message.message_event_result import MessageChain
from astrbot.core.provider.entities import LLMResponse, TokenUsage
from astrbot.core.provider.func_tool_manager import ToolSet
from astrbot.core.utils.media_utils import (
    describe_media_ref,
    is_recoverable_image_error,
    resolve_media_ref_to_base64_data,
)
from astrbot.core.utils.network_utils import is_connection_error, log_connection_failure

from ..headers import build_conversation_headers
from ..register import register_provider_adapter
from .chat_request import chat_request
from .gemini_api_common import gemini_api_version
from .request_retry import retry_provider_request

GEMINI_3_FALLBACK_THINKING_LEVELS = ("MINIMAL", "LOW", "MEDIUM", "HIGH")
GEMINI_3_THINKING_LEVELS = {
    "gemini-3.1-pro-preview": ("LOW", "MEDIUM", "HIGH"),
    "gemini-3.5-flash-lite": ("MINIMAL", "LOW", "MEDIUM", "HIGH"),
    "gemini-3.8-flash": ("LOW", "MEDIUM", "HIGH"),
}

GEMINI_4_FALLBACK_THINKING_LEVELS = ("LOW", "MEDIUM", "HIGH", "XHIGH")

GEMINI_4_THINKING_LEVELS = {
    "gemini-4-carbon": ("LOW", "MEDIUM", "HIGH"),
    "gemini-4-argon": ("LOW", "MEDIUM", "HIGH"),
    "gemini-4-neon": ("LOW", "MEDIUM", "HIGH", "XHIGH"),
    "gemini-4-hydrogen": ("LOW", "MEDIUM", "HIGH", "XHIGH"),
}

_SERVER_SIDE_PART_ATTRS = (
    "tool_call",
    "tool_response",
    "executable_code",
    "code_execution_result",
)

_GEMINI_MODEL_ID_RE = re.compile(r"(?<![a-z0-9])gemini-\d.*")


def _normalize_gemini_model_name(model: str) -> str:
    """Extract the canonical lowercase Gemini model id from a path or relay alias.

    Args:
        model: Raw model identifier from the request payload or provider config,
            which may include resource path prefixes or relay decorations.

    Returns:
        Lowercase canonical Gemini model id when a ``gemini-<digit>`` token is
        present, otherwise the stripped lowercase trailing path segment.
    """
    name = model.rsplit("/", 1)[-1].strip().lower()
    match = _GEMINI_MODEL_ID_RE.search(name)
    return match.group(0) if match else name


class SuppressNonTextPartsWarning(logging.Filter):
    """过滤 Gemini SDK 中的非文本部分警告"""

    def filter(self, record):
        return "there are non-text parts in the response" not in record.getMessage()


logging.getLogger("google_genai.types").addFilter(SuppressNonTextPartsWarning())


@register_provider_adapter(
    "googlegenai_chat_completion",
    "Google Gemini Chat Completion 提供商适配器",
)
class ProviderGoogleGenAI(Provider):
    CATEGORY_MAPPING = {
        "harassment": types.HarmCategory.HARM_CATEGORY_HARASSMENT,
        "hate_speech": types.HarmCategory.HARM_CATEGORY_HATE_SPEECH,
        "sexually_explicit": types.HarmCategory.HARM_CATEGORY_SEXUALLY_EXPLICIT,
        "dangerous_content": types.HarmCategory.HARM_CATEGORY_DANGEROUS_CONTENT,
    }

    THRESHOLD_MAPPING = {
        "BLOCK_NONE": types.HarmBlockThreshold.BLOCK_NONE,
        "BLOCK_ONLY_HIGH": types.HarmBlockThreshold.BLOCK_ONLY_HIGH,
        "BLOCK_MEDIUM_AND_ABOVE": types.HarmBlockThreshold.BLOCK_MEDIUM_AND_ABOVE,
        "BLOCK_LOW_AND_ABOVE": types.HarmBlockThreshold.BLOCK_LOW_AND_ABOVE,
    }

    _EXPLICIT_CACHE_DEFAULT_TTL_SECONDS: int = 1800
    _EXPLICIT_CACHE_MIN_TTL_SECONDS: int = 60
    _EXPLICIT_CACHE_MIN_EST_TOKENS: int = 4096
    _EXPLICIT_CACHE_REFRESH_MARGIN_SECONDS: int = 60
    _EXPLICIT_CACHE_NEGATIVE_TTL_SECONDS: int = 1800
    _EXPLICIT_CACHE_MAX_ENTRIES: int = 64

    def __init__(
        self,
        provider_config,
        provider_settings,
    ) -> None:
        super().__init__(
            provider_config,
            provider_settings,
        )
        self.api_keys: list = super().get_keys()
        self.chosen_api_key: str = self.api_keys[0] if len(self.api_keys) > 0 else ""
        self.timeout: int = int(provider_config.get("timeout", 180))

        self.api_base: str | None = provider_config.get("api_base", None)
        if self.api_base and self.api_base.endswith("/"):
            self.api_base = self.api_base[:-1]

        self._http_client: httpx.AsyncClient | None = None
        self._init_client()
        self.set_model(provider_config.get("model", "unknown"))
        self._init_safety_settings()

    def _init_client(self) -> None:
        """初始化Gemini客户端"""
        proxy = self.provider_config.get("proxy", "")
        http_options = types.HttpOptions(
            api_version=gemini_api_version(),
            headers=self.request_headers,
            base_url=self.api_base,
            timeout=self.timeout * 1000,  # 毫秒
        )

        # 强制使用 httpx 作为异步 HTTP 后端，避免 aiohttp 响应类型兼容问题 (#7564)
        # httpx.AsyncClient 的 timeout 单位为秒（与 HttpOptions 的毫秒不同）
        async_client_kwargs: dict = {
            "base_url": self.api_base,
            "timeout": self.timeout,
        }
        if proxy:
            async_client_kwargs["proxy"] = proxy
            async_client_kwargs["trust_env"] = False
        else:
            async_client_kwargs["trust_env"] = True

        # API key rotation rebuilds the SDK client, but its transport settings
        # remain unchanged and the existing connection pool can be reused.
        if self._http_client is None:
            self._http_client = httpx.AsyncClient(**async_client_kwargs)
        http_options.httpx_async_client = self._http_client

        self.client = genai.Client(
            api_key=self.chosen_api_key,
            http_options=http_options,
        ).aio
        # Keep only AstrBot's UA across SDK versions that merge header case variants.
        http_options = self.client._api_client._http_options
        headers = http_options.headers
        if headers is None:
            headers = {}
            http_options.headers = headers
        headers["user-agent"] = self.request_headers["User-Agent"]
        headers.pop("User-Agent", None)

    def _init_safety_settings(self) -> None:
        """初始化安全设置"""
        user_safety_config = self.provider_config.get("gm_safety_settings", {})
        self.safety_settings = [
            types.SafetySetting(
                category=harm_category,
                threshold=self.THRESHOLD_MAPPING[threshold_str],
            )
            for config_key, harm_category in self.CATEGORY_MAPPING.items()
            if (threshold_str := user_safety_config.get(config_key))
            and threshold_str in self.THRESHOLD_MAPPING
        ]

    async def _handle_api_error(
        self, e: APIError, keys: list[str], failed_key: str
    ) -> bool:
        """处理API错误，返回是否需要重试"""
        if e.message is None:
            e.message = ""

        if e.code == 429 or "API key not valid" in e.message:
            if failed_key in keys:
                keys.remove(failed_key)
            if len(keys) > 0:
                self.set_key(random.choice(keys))
                logger.warning(
                    "Retrying with a different API key due to detected key issue: %s. Current key: %s...",
                    e.message,
                    self.chosen_api_key[:12],
                )
                await asyncio.sleep(1)
                return True
            logger.error(
                "No valid API keys remaining. Current key: %s...",
                self.chosen_api_key[:12],
            )
            raise Exception("Gemini API rate limit reached or API key issue detected.")

        # 连接错误处理
        if is_connection_error(e):
            proxy = self.provider_config.get("proxy", "")
            log_connection_failure("Gemini", e, proxy)

        raise e

    def _get_explicit_cache_state(
        self,
    ) -> tuple[
        dict[tuple[str, str], tuple[str, float]],
        dict[tuple[str, str], float],
        asyncio.Lock,
    ]:
        """Return lazily initialized explicit context-cache tracking state."""
        entries = getattr(self, "_explicit_cache_entries", None)
        if entries is None:
            entries = {}
            self._explicit_cache_entries = entries
        neg_until = getattr(self, "_explicit_cache_negative_until", None)
        if neg_until is None:
            neg_until = {}
            self._explicit_cache_negative_until = neg_until
        lock = getattr(self, "_explicit_cache_lock", None)
        if lock is None:
            lock = asyncio.Lock()
            self._explicit_cache_lock = lock
        return entries, neg_until, lock

    def _explicit_cache_mode(self) -> Literal["off", "auto", "on"]:
        """Return normalized explicit context-cache mode (default ``"off"``)."""
        raw = self.provider_config.get("gm_explicit_cache_enabled", "off")
        if isinstance(raw, bool):
            return "on" if raw else "off"
        if isinstance(raw, str):
            norm = raw.strip().lower()
            if norm in {"on", "true", "1", "yes"}:
                return "on"
            if norm == "auto":
                return "auto"
        return "off"

    def _explicit_cache_ttl_seconds(self) -> int:
        """Return validated explicit context-cache TTL in seconds."""
        raw = self.provider_config.get(
            "gm_explicit_cache_ttl", self._EXPLICIT_CACHE_DEFAULT_TTL_SECONDS
        )
        try:
            ttl = int(raw)
        except (TypeError, ValueError):
            ttl = self._EXPLICIT_CACHE_DEFAULT_TTL_SECONDS
        return max(self._EXPLICIT_CACHE_MIN_TTL_SECONDS, ttl)

    def _resolve_include_thoughts(self) -> bool | None:
        """Resolve opt-in ``include_thoughts`` flag for ``ThinkingConfig``.

        Defaults to ``None`` (unset) when ``gm_include_thoughts`` is ``"off"``
        or unconfigured so existing upstream behavior is preserved.

        Returns:
            ``True`` when thoughts should be included, otherwise ``None``.
        """
        raw = self.provider_config.get("gm_include_thoughts", "off")
        if isinstance(raw, bool):
            return True if raw else None
        if isinstance(raw, str):
            norm = raw.strip().lower()
            if norm in {"on", "true", "1", "yes"}:
                return True
            if norm == "auto":
                settings = getattr(self, "provider_settings", None)
                if isinstance(settings, dict) and settings.get(
                    "display_reasoning_text", False
                ):
                    return True
        return None

    @staticmethod
    def _is_cached_content_error(exc: APIError) -> bool:
        """Return True when an ``APIError`` indicates a rejected/expired cache."""
        msg = (exc.message or "").lower()
        return (
            "cachedcontent" in msg
            or "cached_content" in msg
            or "cached content" in msg
            or (exc.code in (400, 404, 501) and "cache" in msg)
        )

    async def _resolve_explicit_cache(
        self,
        client,
        model: str,
        system_instruction: str | None,
        tool_list: list[types.Tool] | None,
        tool_config: types.ToolConfig | None,
    ) -> tuple[str | None, tuple[str, str] | None]:
        """Resolve or create a Gemini Explicit Context Cache handle for the prefix.

        Args:
            client: Active async google-genai client.
            model: Target Gemini model identifier.
            system_instruction: Static system prompt.
            tool_list: Serialized Gemini tools.
            tool_config: Tool calling configuration.

        Returns:
            Tuple ``(cached_content_name, cache_key)``, or ``(None, None)`` when
            explicit caching is disabled, below threshold, or negatively cached.
        """
        mode = self._explicit_cache_mode()
        if mode == "off" or client is None or not hasattr(client, "caches"):
            return None, None
        if not system_instruction and not tool_list:
            return None, None

        prefix_payload = {
            "system_instruction": system_instruction or "",
            "tools": [
                t.model_dump(exclude_none=True, mode="json") for t in (tool_list or [])
            ],
            "tool_config": (
                tool_config.model_dump(exclude_none=True, mode="json")
                if tool_config is not None
                else None
            ),
        }
        canonical_json = json.dumps(
            prefix_payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        )
        est_tokens = len(canonical_json.encode("utf-8")) // 4
        raw_min = self.provider_config.get(
            "gm_explicit_cache_min_tokens", self._EXPLICIT_CACHE_MIN_EST_TOKENS
        )
        try:
            min_tokens = max(0, int(raw_min))
        except (TypeError, ValueError):
            min_tokens = self._EXPLICIT_CACHE_MIN_EST_TOKENS
        if est_tokens < min_tokens:
            return None, None

        prefix_hash = hashlib.sha256(canonical_json.encode("utf-8")).hexdigest()
        cache_key = (model, prefix_hash)
        neg_key = (getattr(self, "api_base", None) or "", model)
        entries, neg_until, lock = self._get_explicit_cache_state()

        now = time.monotonic()
        if now < neg_until.get(neg_key, 0.0):
            return None, None
        existing = entries.get(cache_key)
        if (
            existing is not None
            and now < existing[1] - self._EXPLICIT_CACHE_REFRESH_MARGIN_SECONDS
        ):
            return existing[0], cache_key

        async with lock:
            now = time.monotonic()
            if now < neg_until.get(neg_key, 0.0):
                return None, None
            existing = entries.get(cache_key)
            if (
                existing is not None
                and now < existing[1] - self._EXPLICIT_CACHE_REFRESH_MARGIN_SECONDS
            ):
                return existing[0], cache_key

            ttl_seconds = self._explicit_cache_ttl_seconds()
            try:
                created = await client.caches.create(
                    model=model,
                    config=types.CreateCachedContentConfig(
                        system_instruction=system_instruction,
                        tools=cast(types.ToolListUnion | None, tool_list),
                        tool_config=tool_config,
                        ttl=f"{ttl_seconds}s",
                    ),
                )
            except Exception as exc:
                neg_until[neg_key] = (
                    time.monotonic() + self._EXPLICIT_CACHE_NEGATIVE_TTL_SECONDS
                )
                log_fn = logger.info if mode == "auto" else logger.warning
                log_fn(
                    "Gemini explicit context cache unavailable for %s (%s); "
                    "falling back to implicit caching for 30 minutes.",
                    model,
                    exc,
                )
                return None, None

            cache_name = getattr(created, "name", None)
            if not isinstance(cache_name, str) or not cache_name:
                return None, None

            if (
                len(entries) >= self._EXPLICIT_CACHE_MAX_ENTRIES
                and cache_key not in entries
            ):
                oldest_key = min(entries, key=lambda k: entries[k][1])
                entries.pop(oldest_key, None)
            entries[cache_key] = (cache_name, time.monotonic() + ttl_seconds)
            return cache_name, cache_key

    def _invalidate_explicit_cache(
        self,
        cache_key: tuple[str, str] | None,
        model: str,
        *,
        mark_negative: bool = False,
    ) -> None:
        """Remove a cached-content handle and optionally mark endpoint negative."""
        entries, neg_until, _ = self._get_explicit_cache_state()
        if cache_key is not None:
            entries.pop(cache_key, None)
        if mark_negative:
            neg_key = (getattr(self, "api_base", None) or "", model)
            neg_until[neg_key] = (
                time.monotonic() + self._EXPLICIT_CACHE_NEGATIVE_TTL_SECONDS
            )

    async def _prepare_query_config(
        self,
        payloads: dict,
        tools: ToolSet | None = None,
        tool_choice: Literal["auto", "required", "none"] = "auto",
        system_instruction: str | None = None,
        modalities: list[str] | None = None,
        conversation_id: str | None = None,
        *,
        explicit_cache_client=None,
        explicit_cache_key_out: list[tuple[str, str] | None] | None = None,
    ) -> types.GenerateContentConfig:
        """Build the shared generation config for regular and streaming requests.

        Args:
            payloads: Request messages, model, and optional generation parameters.
            tools: Function tools available to the model.
            tool_choice: Whether function calling is automatic or required.
            system_instruction: System prompt for the request.
            modalities: Requested response modalities.
            conversation_id: Conversation ID sent through request-scoped headers.

        Returns:
            SDK config with explicit generation parameters and adapter settings.

        Raises:
            ValueError: Custom parameters are not an object or contain unsupported
                fields, or the SDK rejects their values.
        """
        model = cast(str, payloads.get("model", self.get_model()))
        model_name = _normalize_gemini_model_name(model)
        is_gemini_3 = re.match(r"gemini-3(?:[.-]|$)", model_name) is not None
        is_gemini_4 = model_name.startswith("gemini-4")
        if not modalities or is_gemini_4:
            modalities = ["TEXT"]

        # 流式输出不支持图片模态
        if (
            self.provider_settings.get("streaming_response", False)
            and "IMAGE" in modalities
        ):
            logger.warning(
                "Streaming responses do not support IMAGE modality, falling back to TEXT modality."
            )
            modalities = ["TEXT"]

        tool_list: list[types.Tool] | None = []
        if self.provider_config.get("gm_native_coderunner", False):
            tool_list.append(types.Tool(code_execution=types.ToolCodeExecution()))
        if self.provider_config.get("gm_native_search", False):
            tool_list.append(types.Tool(google_search=types.GoogleSearch()))
        if self.provider_config.get("gm_url_context", False):
            tool_list.append(types.Tool(url_context=types.UrlContext()))

        has_builtin_tool = bool(tool_list)
        if tools:
            func_desc = tools.get_func_desc_google_genai_style()
            tool_list.append(
                types.Tool(function_declarations=func_desc["function_declarations"]),
            )

        if not tool_list:
            tool_list = None

        tool_config = None
        has_func_decl = tool_list and any(t.function_declarations for t in tool_list)
        if has_func_decl:
            # Built-in tools + function calling on Gemini 3/4 require server-side
            # tool invocations and VALIDATED (or ANY) mode instead of AUTO.
            combines_tools = has_builtin_tool and (is_gemini_3 or is_gemini_4)
            if tool_choice == "required":
                mode = types.FunctionCallingConfigMode.ANY
            elif tool_choice == "none":
                mode = types.FunctionCallingConfigMode.NONE
            elif combines_tools:
                mode = types.FunctionCallingConfigMode.VALIDATED
            else:
                mode = types.FunctionCallingConfigMode.AUTO
            tool_config_values: dict[str, types.FunctionCallingConfig | bool] = {
                "function_calling_config": types.FunctionCallingConfig(mode=mode),
            }
            if combines_tools:
                # google-genai<1.68.0 lacks this field and rejects unknown kwargs.
                if (
                    "include_server_side_tool_invocations"
                    in types.ToolConfig.model_fields
                ):
                    tool_config_values["include_server_side_tool_invocations"] = True
                else:
                    logger.warning(
                        "Gemini built-in tool combination with function calling "
                        "requires google-genai>=1.68.0; the installed SDK does not "
                        "support it."
                    )
            tool_config = types.ToolConfig.model_validate(tool_config_values)

        extra_body = self.provider_config.get("custom_extra_body")
        if extra_body is None:
            extra_body = {}
        if not isinstance(extra_body, dict):
            raise ValueError("Gemini custom_extra_body must be a JSON object.")

        include_thoughts = self._resolve_include_thoughts()
        thinking_config = None
        if is_gemini_3 or is_gemini_4:
            thinking_level = extra_body.get("reasoning_effort")
            model_levels, fallback_levels = (
                (GEMINI_4_THINKING_LEVELS, GEMINI_4_FALLBACK_THINKING_LEVELS)
                if is_gemini_4
                else (GEMINI_3_THINKING_LEVELS, GEMINI_3_FALLBACK_THINKING_LEVELS)
            )
            allowed_levels = next(
                (
                    levels
                    for model_id, levels in model_levels.items()
                    if model_name == model_id or model_name.startswith(f"{model_id}-")
                ),
                fallback_levels,
            )
            thinking_kwargs = {}
            if isinstance(thinking_level, str) and (
                thinking_level := thinking_level.strip().upper()
            ) not in {"", "AUTO"}:
                if thinking_level in allowed_levels:
                    thinking_kwargs["thinking_level"] = types.ThinkingLevel(
                        thinking_level
                    )
                else:
                    logger.warning(
                        "Invalid thinking level %s for %s, using model default",
                        thinking_level,
                        model_name,
                    )
            if include_thoughts is True:
                thinking_kwargs["include_thoughts"] = True
            if thinking_kwargs:
                thinking_config = types.ThinkingConfig(**thinking_kwargs)

        sdk_fields = types.GenerateContentConfig.model_fields
        legacy_aliases = {"max_output_tokens": "max_tokens", "stop_sequences": "stop"}
        generation_config = extra_body.copy()
        for name, field in sdk_fields.items():
            aliases = (name, legacy_aliases.get(name), field.alias)
            for alias in aliases[1:]:
                if alias is not None and alias != name:
                    generation_config.pop(alias, None)
            # Request values override model settings regardless of spelling.
            for source in (payloads, extra_body):
                for alias in aliases:
                    if alias is not None and alias in source:
                        generation_config[name] = source[alias]
                        break
                else:
                    continue
                break
        # Remove the AstrBot setting after preparing the SDK thinking config.
        generation_config.pop("reasoning_effort", None)

        # The adapter owns transport settings and expects a parsed SDK response.
        if "should_return_http_response" in sdk_fields:
            generation_config["should_return_http_response"] = None
        cached_content_name: str | None = None
        if explicit_cache_client is not None:
            cached_content_name, cache_key = await self._resolve_explicit_cache(
                explicit_cache_client,
                model,
                system_instruction,
                tool_list,
                tool_config,
            )
            if explicit_cache_key_out is not None:
                explicit_cache_key_out.clear()
                explicit_cache_key_out.append(cache_key)

        conversation_headers = build_conversation_headers(conversation_id)
        generation_config.update(
            http_options=(
                types.HttpOptions(headers=conversation_headers)
                if conversation_headers
                else None
            ),
            cached_content=cached_content_name,
            system_instruction=None if cached_content_name else system_instruction,
            response_modalities=modalities,
            tools=(
                None
                if cached_content_name
                else cast(types.ToolListUnion | None, tool_list)
            ),
            tool_config=None if cached_content_name else tool_config,
            safety_settings=self.safety_settings if self.safety_settings else None,
            thinking_config=thinking_config,
            automatic_function_calling=types.AutomaticFunctionCallingConfig(
                disable=True,
            ),
        )
        return types.GenerateContentConfig(**generation_config)

    async def _prepare_conversation(self, payloads: dict) -> list[types.Content]:
        """准备 Gemini SDK 的 Content 列表"""

        def create_text_part(text: str) -> types.Part:
            content_a = text if text else " "
            if not text:
                logger.warning("Text content is empty, added a space as placeholder.")
            return types.Part.from_text(text=content_a)

        async def resolve_image_url(image_url_dict: dict) -> tuple[bytes, str] | None:
            url = image_url_dict["url"]
            try:
                image_data = await resolve_media_ref_to_base64_data(
                    url,
                    media_type="image",
                    strict=True,
                )
            except Exception as exc:
                if not is_recoverable_image_error(exc):
                    raise
                # Strict resolution exposes the cause. A declared-recoverable
                # image error drops only this image, not the whole request.
                logger.warning(
                    "Conversation payload image is unavailable (%s): %s",
                    type(exc).__name__,
                    describe_media_ref(url),
                )
                return None
            if image_data is None:
                # Strict resolution raises instead of returning None today, so
                # a future contract change must still skip the image rather
                # than fail when the data is dereferenced below.
                logger.warning(
                    "Conversation payload image is unavailable (no data): %s",
                    describe_media_ref(url),
                )
                return None
            return base64.b64decode(image_data.base64_data), image_data.mime_type

        async def process_audio_url(audio_url_dict: dict) -> types.Part:
            url = audio_url_dict["url"]
            audio_data = await resolve_media_ref_to_base64_data(
                url,
                media_type="audio",
                strict=True,
            )
            if audio_data is None:
                raise ValueError(
                    f"Failed to resolve Gemini history audio: {describe_media_ref(url)}"
                )
            return types.Part.from_bytes(
                data=base64.b64decode(audio_data.base64_data),
                mime_type=audio_data.mime_type,
            )

        def append_or_extend(
            contents: list[types.Content],
            part: list[types.Part],
            content_cls: type[types.Content],
        ) -> None:
            if contents and isinstance(contents[-1], content_cls):
                assert contents[-1].parts is not None
                contents[-1].parts.extend(part)
            else:
                contents.append(content_cls(parts=part))

        model = _normalize_gemini_model_name(payloads.get("model", ""))
        version = re.match(r"gemini-(\d+)(?:[.-]|$)", model)
        native_tool_images = version is not None and int(version[1]) >= 3
        # Parallel calls to the same tool may lack distinct call IDs. The runner
        # records the producing response's position when it reads each image.
        tool_responses: dict[int, types.FunctionResponse] = {}
        gemini_contents: list[types.Content] = []
        tool_call_names: dict[str, str] = {}
        messages = payloads["messages"]
        for message_index, message in enumerate(messages):
            role, content = message["role"], message.get("content")

            if role == "user":
                if isinstance(content, list):
                    parts = []
                    for item in content:
                        if item["type"] == "text":
                            parts.append(types.Part.from_text(text=item["text"] or " "))
                        elif item["type"] == "image_url":
                            image_url = item["image_url"]
                            resolved_image = await resolve_image_url(image_url)
                            if resolved_image is None:
                                continue
                            data, mime_type = resolved_image
                            response = tool_responses.get(
                                image_url.get("tool_result_index")
                            )
                            if response is not None and mime_type in {
                                "image/png",
                                "image/jpeg",
                                "image/webp",
                            }:
                                if response.parts is None:
                                    response.parts = []
                                response.parts.append(
                                    types.FunctionResponsePart.from_bytes(
                                        data=data, mime_type=mime_type
                                    )
                                )
                            else:
                                parts.append(
                                    types.Part.from_bytes(
                                        data=data, mime_type=mime_type
                                    )
                                )
                        elif item["type"] == "audio_url":
                            parts.append(await process_audio_url(item["audio_url"]))
                    if not parts and not (
                        gemini_contents
                        and isinstance(gemini_contents[-1], types.UserContent)
                        and gemini_contents[-1].parts
                    ):
                        # An image-only turn whose image was skipped still needs
                        # a non-empty UserContent for a valid request.
                        parts = [types.Part.from_text(text=" ")]
                else:
                    parts = [create_text_part(content)]
                append_or_extend(gemini_contents, parts, types.UserContent)

            elif role == "assistant":
                parts = []
                tool_parts: list[types.Part] = []
                if "tool_calls" in message:
                    for tool in message["tool_calls"]:
                        extra_content = tool.get("extra_content") or {}
                        google_extra = extra_content.get("google") or {}
                        function_name = tool["function"]["name"]
                        tool_id = tool.get("id")
                        if tool_id:
                            tool_call_names[tool_id] = function_name
                        # Replay server-side tool parts unchanged (with their thought signatures).
                        for server_side_part in google_extra.get("server_parts") or []:
                            try:
                                tool_parts.append(
                                    types.Part.model_validate(server_side_part)
                                )
                            except Exception as e:
                                logger.warning(
                                    "Failed to restore Gemini server-side tool part: %s",
                                    e,
                                    exc_info=True,
                                )
                        part = types.Part.from_function_call(
                            name=function_name,
                            args=json.loads(tool["function"]["arguments"]),
                        )
                        # Official Gemini often omits id (and we fall back to name).
                        # Only emit a distinct id so strict proxies can pair history.
                        if (
                            tool_id
                            and tool_id != function_name
                            and part.function_call is not None
                        ):
                            part.function_call.id = tool_id
                        # we should set thought_signature back to part if exists
                        # for more info about thought_signature, see:
                        # https://ai.google.dev/gemini-api/docs/thought-signatures
                        ts_bs64 = google_extra.get("thought_signature")
                        if ts_bs64:
                            part.thought_signature = base64.b64decode(ts_bs64)
                        tool_parts.append(part)

                if isinstance(content, str):
                    if content:
                        parts.append(types.Part.from_text(text=content))
                elif isinstance(content, list):
                    thinking_signature = None
                    text = ""
                    for part in content:
                        # for most cases, assistant content only contains two parts: think and text
                        if part.get("type") == "think":
                            thinking_signature = part.get("encrypted") or None
                        else:
                            text += str(part.get("text"))

                    if thinking_signature and isinstance(thinking_signature, str):
                        try:
                            thinking_signature = base64.b64decode(thinking_signature)
                        except Exception as e:
                            logger.warning(
                                f"Failed to decode google gemini thinking signature: {e}",
                                exc_info=True,
                            )
                            thinking_signature = None

                    has_duplicate_thought_signature = bool(
                        thinking_signature
                        and any(
                            tool_part.thought_signature == thinking_signature
                            for tool_part in tool_parts
                        )
                    )
                    if has_duplicate_thought_signature:
                        # Omit duplicate thought_signature already carried by a tool/server part.
                        if text:
                            parts.append(types.Part(text=text))
                    elif text or thinking_signature:
                        parts.append(
                            types.Part(
                                text=text,
                                thought_signature=thinking_signature,
                            )
                        )

                parts.extend(tool_parts)

                if not parts:
                    parts = [types.Part.from_text(text=" ")]

                append_or_extend(gemini_contents, parts, types.ModelContent)

            elif role == "tool":
                tool_call_id = message.get("tool_call_id")
                preceding_name = tool_call_names.pop(tool_call_id, None)
                func_name = message.get("name") or preceding_name
                if not func_name:
                    # Imported histories can place the result before its call.
                    func_name = next(
                        (
                            tool["function"]["name"]
                            for later in messages[message_index + 1 :]
                            if later["role"] == "assistant"
                            for tool in later.get("tool_calls") or []
                            if tool.get("id") == tool_call_id
                        ),
                        tool_call_id,
                    )
                response = types.FunctionResponse(
                    name=func_name,
                    response={
                        "name": func_name,
                        "content": message["content"],
                    },
                )
                if tool_call_id and tool_call_id != func_name:
                    response.id = tool_call_id

                if native_tool_images:
                    tool_responses[len(tool_responses)] = response
                append_or_extend(
                    gemini_contents,
                    [types.Part(function_response=response)],
                    types.UserContent,
                )

            if role != "tool":
                tool_responses.clear()

        if gemini_contents and isinstance(gemini_contents[0], types.ModelContent):
            gemini_contents.pop(0)

        return gemini_contents

    def _extract_reasoning_content(self, candidate: types.Candidate) -> str:
        """Extract reasoning content from candidate parts"""
        if not candidate.content or not candidate.content.parts:
            return ""

        thought_buf: list[str] = [
            (p.text or "") for p in candidate.content.parts if p.thought
        ]
        return "".join(thought_buf).strip()

    def _extract_usage(
        self, usage_metadata: types.GenerateContentResponseUsageMetadata
    ) -> TokenUsage:
        """Extract usage from response metadata.

        `prompt_token_count` includes tokens served from cache, so subtract
        `cached_content_token_count` to avoid double-counting cached input
        (matching the OpenAI provider's TokenUsage accounting).
        `candidates_token_count` excludes thinking tokens, which Gemini bills
        as output, so add `thoughts_token_count` to the output.
        """
        prompt_tokens = usage_metadata.prompt_token_count or 0
        cached = usage_metadata.cached_content_token_count or 0
        tool_prompt_tokens = (
            getattr(usage_metadata, "tool_use_prompt_token_count", None) or 0
        )
        output_tokens = (usage_metadata.candidates_token_count or 0) + (
            getattr(usage_metadata, "thoughts_token_count", None) or 0
        )
        if output_tokens == 0:
            total_tokens = getattr(usage_metadata, "total_token_count", None) or 0
            inferred_output = total_tokens - prompt_tokens - tool_prompt_tokens
            if inferred_output > 0:
                output_tokens = inferred_output
        return TokenUsage(
            input_other=max(0, prompt_tokens - cached) + tool_prompt_tokens,
            input_cached=cached,
            output=output_tokens,
        )

    @staticmethod
    def _merge_usage_metadata(
        prev: types.GenerateContentResponseUsageMetadata | None,
        curr: types.GenerateContentResponseUsageMetadata,
    ) -> types.GenerateContentResponseUsageMetadata:
        """Carry forward missing fields and keep cumulative usage counts monotonic."""
        if prev is None:
            return curr
        merged: dict[str, int] = {}
        for field in (
            "prompt_token_count",
            "cached_content_token_count",
            "tool_use_prompt_token_count",
            "candidates_token_count",
            "thoughts_token_count",
            "total_token_count",
        ):
            previous = getattr(prev, field, None)
            if previous is None:
                continue
            current = getattr(curr, field, None)
            if current is None or current < previous:
                merged[field] = previous
        if not merged:
            return curr
        return curr.model_copy(update=merged)

    @staticmethod
    def _is_plain_text_part(part: types.Part) -> bool:
        """Return True when ``part`` is a pure non-thought text fragment with no extra metadata."""
        if not isinstance(part, types.Part):
            return False
        if not isinstance(part.text, str) or not part.text or part.thought:
            return False
        if getattr(part, "model_extra", None):
            return False
        for field_name in type(part).model_fields:
            if field_name == "text":
                continue
            value = getattr(part, field_name, None)
            if value is not None and value is not False:
                return False
        return True

    @classmethod
    def _append_stream_parts(
        cls,
        accumulated_parts: list[types.Part],
        parts: list[types.Part],
    ) -> None:
        """Append streamed parts while coalescing adjacent pure non-thought text fragments.

        Creates a new ``types.Part`` when coalescing so caller-owned chunk parts
        are never mutated in place, and leaves parts with ``thought``,
        ``thought_signature``, tool calls, media, or server-side metadata intact.
        """
        for part in parts:
            if (
                accumulated_parts
                and cls._is_plain_text_part(accumulated_parts[-1])
                and cls._is_plain_text_part(part)
            ):
                prev_text = accumulated_parts[-1].text or ""
                accumulated_parts[-1] = types.Part.from_text(
                    text=prev_text + (part.text or "")
                )
            else:
                accumulated_parts.append(part)

    @staticmethod
    def _build_stream_raw_completion(
        final_chunk: types.GenerateContentResponse | None,
        *,
        candidate: types.Candidate | None,
        response_id: str | None,
        usage_metadata: types.GenerateContentResponseUsageMetadata | None,
    ) -> types.GenerateContentResponse | None:
        """Backfill the final candidate, response_id, and merged usage onto raw_completion."""
        if (
            final_chunk is None
            and candidate is None
            and response_id is None
            and usage_metadata is None
        ):
            return None
        updates: dict[str, object] = {}
        if candidate is not None:
            updates["candidates"] = [candidate]
        if response_id is not None:
            updates["response_id"] = response_id
        if usage_metadata is not None:
            updates["usage_metadata"] = usage_metadata
        if isinstance(final_chunk, types.GenerateContentResponse):
            return final_chunk.model_copy(update=updates) if updates else final_chunk
        return types.GenerateContentResponse.model_construct(
            candidates=(
                [candidate]
                if candidate is not None
                else getattr(final_chunk, "candidates", None)
            ),
            response_id=(
                response_id
                if response_id is not None
                else getattr(final_chunk, "response_id", None)
            ),
            usage_metadata=(
                usage_metadata
                if usage_metadata is not None
                else getattr(final_chunk, "usage_metadata", None)
            ),
        )

    @staticmethod
    def _ensure_usable_response(
        llm_response: LLMResponse,
        *,
        response_id: str | None = None,
        finish_reason: str | None = None,
    ) -> None:
        has_text_output = bool((llm_response.completion_text or "").strip())
        has_reasoning_output = bool((llm_response.reasoning_content or "").strip())
        has_tool_output = bool(llm_response.tools_call_args)
        if has_text_output or has_reasoning_output or has_tool_output:
            return
        raise EmptyModelOutputError(
            "Gemini completion has no usable output. "
            f"response_id={response_id}, finish_reason={finish_reason}"
        )

    @staticmethod
    def _check_finish_reason(finish_reason: types.FinishReason | None) -> None:
        if finish_reason == types.FinishReason.SAFETY:
            raise Exception("The model output failed Gemini platform safety checks.")

        if finish_reason in {
            types.FinishReason.PROHIBITED_CONTENT,
            types.FinishReason.SPII,
            types.FinishReason.BLOCKLIST,
        }:
            raise Exception("The model output violates Gemini platform policy.")

        # 防止旧版本SDK不存在IMAGE_SAFETY
        if hasattr(types.FinishReason, "IMAGE_SAFETY"):
            if finish_reason == types.FinishReason.IMAGE_SAFETY:
                raise Exception("The model output violates Gemini platform policy.")

    def _process_content_parts(
        self,
        candidate: types.Candidate,
        llm_response: LLMResponse,
        *,
        validate_output: bool = True,
    ) -> MessageChain:
        """处理内容部分并构建消息链"""
        finish_reason = candidate.finish_reason
        self._check_finish_reason(finish_reason)

        if not candidate.content:
            logger.warning(f"Gemini candidate.content is empty: {candidate}")
            if validate_output:
                raise EmptyModelOutputError(
                    "Gemini candidate content is empty. "
                    f"finish_reason={candidate.finish_reason}"
                )
            llm_response.result_chain = MessageChain(chain=[])
            return llm_response.result_chain

        result_parts: list[types.Part] | None = candidate.content.parts

        if not result_parts:
            logger.warning(f"Gemini candidate.content.parts is empty: {candidate}")
            if validate_output:
                raise EmptyModelOutputError(
                    "Gemini candidate content parts are empty. "
                    f"finish_reason={candidate.finish_reason}"
                )
            llm_response.result_chain = MessageChain(chain=[])
            return llm_response.result_chain

        # 提取 reasoning content
        reasoning = self._extract_reasoning_content(candidate)
        if reasoning:
            llm_response.reasoning_content = reasoning

        chain = []
        part: types.Part

        # 暂时这样Fallback
        if all(
            part.inline_data
            and part.inline_data.mime_type
            and part.inline_data.mime_type.startswith("image/")
            for part in result_parts
        ):
            chain.append(
                Comp.Plain(
                    translate(
                        "gemini_image_fallback",
                        locale=get_config_locale(astrbot_config),
                    )
                )
            )
        server_side_parts: list[dict] = []
        for part in result_parts:
            # Skip thinking parts — their text is already captured via
            # _extract_reasoning_content above.  Including them here would
            # leak the model's internal reasoning into the user-facing message,
            # which also causes duplicate/triple replies on some platforms.
            if part.text and not part.thought:
                if chain and isinstance(chain[-1], Comp.Plain):
                    chain[-1].text += part.text
                else:
                    chain.append(Comp.Plain(part.text))

            if (
                part.function_call
                and part.function_call.name is not None
                and part.function_call.args is not None
            ):
                llm_response.role = "tool"
                llm_response.tools_call_name.append(part.function_call.name)
                llm_response.tools_call_args.append(part.function_call.args)
                # function_call.id might be None, use name as fallback
                tool_call_id = part.function_call.id or part.function_call.name
                llm_response.tools_call_ids.append(tool_call_id)
                # extra_content
                if part.thought_signature:
                    ts_bs64 = base64.b64encode(part.thought_signature).decode("utf-8")
                    llm_response.tools_call_extra_content[tool_call_id] = {
                        "google": {"thought_signature": ts_bs64}
                    }

            if (
                part.inline_data
                and part.inline_data.mime_type
                and part.inline_data.mime_type.startswith("image/")
                and part.inline_data.data
            ):
                chain.append(Comp.Image.fromBytes(part.inline_data.data))

            if any(getattr(part, attr, None) for attr in _SERVER_SIDE_PART_ATTRS):
                server_side_parts.append(
                    part.model_dump(exclude_none=True, mode="json")
                )
            elif ts := part.thought_signature:
                # Only keep the last thinking signature from non-server-side parts.
                llm_response.reasoning_signature = base64.b64encode(ts).decode("utf-8")

        # Store server-side parts on the first custom tool call for replay.
        if server_side_parts and llm_response.tools_call_ids:
            google_extra = llm_response.tools_call_extra_content.setdefault(
                llm_response.tools_call_ids[0], {}
            ).setdefault("google", {})
            google_extra["server_parts"] = [
                *server_side_parts,
                *(google_extra.get("server_parts") or []),
            ]
        chain_result = MessageChain(chain=chain)
        llm_response.result_chain = chain_result
        if validate_output:
            self._ensure_usable_response(
                llm_response,
                response_id=None,
                finish_reason=str(finish_reason) if finish_reason is not None else None,
            )
        return chain_result

    async def _query(
        self,
        payloads: dict,
        tools: ToolSet | None,
        *,
        request_max_retries: int | None = None,
        conversation_id: str | None = None,
        client=None,
    ) -> LLMResponse:
        """非流式请求 Gemini API"""
        client = client if client is not None else self.client
        if client is None:
            raise RuntimeError("Gemini client is closed.")
        system_instruction = next(
            (msg["content"] for msg in payloads["messages"] if msg["role"] == "system"),
            None,
        )

        model = payloads.get("model", self.get_model())

        modalities = ["TEXT"]
        if self.provider_config.get("gm_resp_image_modal", False):
            modalities.append("IMAGE")

        conversation = await self._prepare_conversation(payloads)
        recitation_retries = 0
        use_explicit_cache = self._explicit_cache_mode() != "off"
        cache_key_holder: list[tuple[str, str] | None] = []

        result: types.GenerateContentResponse | None = None
        while True:
            config: types.GenerateContentConfig | None = None
            try:
                config = await self._prepare_query_config(
                    payloads,
                    tools,
                    payloads.get("tool_choice", "auto"),
                    system_instruction,
                    modalities,
                    conversation_id,
                    explicit_cache_client=client if use_explicit_cache else None,
                    explicit_cache_key_out=cache_key_holder,
                )
                async with chat_request(
                    self,
                    "Gemini",
                    model,
                    lambda: client.models.generate_content(
                        model=model,
                        contents=cast(types.ContentListUnion, conversation),
                        config=config,
                    ),
                    conversation_id=conversation_id,
                    max_attempts=request_max_retries,
                ) as (result, request):
                    if result.usage_metadata is not None:
                        request.usage = self._extract_usage(result.usage_metadata)
                logger.debug(f"genai result: {result}")

                if not result.candidates:
                    logger.error(
                        f"Gemini request failed: candidates is empty: {result}"
                    )
                    raise Exception("Gemini request failed: candidates is empty.")

                if result.candidates[0].finish_reason == types.FinishReason.RECITATION:
                    if recitation_retries >= 2:
                        raise Exception(
                            "Gemini recitation still occurred after 2 retries."
                        )
                    recitation_retries += 1
                    logger.warning(
                        "Gemini recitation detected; retrying with unchanged generation parameters (%s/2).",
                        recitation_retries,
                    )
                    continue

                break

            except APIError as e:
                if e.message is None:
                    e.message = ""
                if (
                    config is not None
                    and config.cached_content
                    and self._is_cached_content_error(e)
                ):
                    logger.info(
                        "Gemini explicit cache %s rejected (%s); retrying inline.",
                        config.cached_content,
                        e.message or e.code,
                    )
                    self._invalidate_explicit_cache(
                        cache_key_holder[0] if cache_key_holder else None,
                        model,
                        mark_negative=e.code != 404,
                    )
                    use_explicit_cache = False
                    continue
                if "Developer instruction is not enabled" in e.message:
                    logger.warning(
                        f"{model} does not support system prompts; removing it automatically. This may affect persona settings.",
                    )
                    system_instruction = None
                elif "Function calling is not enabled" in e.message:
                    logger.warning(
                        f"{model} does not support function calling; removing tools automatically."
                    )
                    tools = None
                elif (
                    "Multi-modal output is not supported" in e.message
                    or "Model does not support the requested response modalities"
                    in e.message
                    or "only supports text output" in e.message
                ):
                    logger.warning(
                        f"{model} does not support multimodal output; falling back to TEXT modality.",
                    )
                    modalities = ["TEXT"]
                else:
                    raise
                continue

        llm_response = LLMResponse("assistant")
        llm_response.raw_completion = result
        llm_response.result_chain = self._process_content_parts(
            result.candidates[0],
            llm_response,
        )
        llm_response.id = result.response_id
        if result.usage_metadata:
            llm_response.usage = self._extract_usage(result.usage_metadata)
            # Internal thinking is billed, but its tokens are not replayed as history.
            llm_response.context_token_usage = llm_response.usage.total - (
                result.usage_metadata.thoughts_token_count or 0
            )
        return llm_response

    async def _query_stream(
        self,
        payloads: dict,
        tools: ToolSet | None,
        *,
        request_max_retries: int | None = None,
        conversation_id: str | None = None,
        client=None,
    ) -> AsyncGenerator[LLMResponse, None]:
        """流式请求 Gemini API"""
        client = client if client is not None else self.client
        if client is None:
            raise RuntimeError("Gemini client is closed.")
        system_instruction = next(
            (msg["content"] for msg in payloads["messages"] if msg["role"] == "system"),
            None,
        )
        model = payloads.get("model", self.get_model())
        conversation = await self._prepare_conversation(payloads)

        # Accumulate the complete response text for the final response
        accumulated_text = ""
        accumulated_reasoning = ""
        accumulated_parts: list[types.Part] = []
        final_chunk: types.GenerateContentResponse | None = None
        response_id: str | None = None
        tool_response = None
        completed_response: LLMResponse | None = None
        context_token_usage = None
        merged_usage_metadata: types.GenerateContentResponseUsageMetadata | None = None
        finish_reason: types.FinishReason | None = None
        last_finish_reason: str | None = None
        finished = False
        # Buffer server-side tool parts until a custom tool call is emitted.
        pending_server_side_parts: list[dict] = []
        use_explicit_cache = self._explicit_cache_mode() != "off"
        cache_key_holder: list[tuple[str, str] | None] = []

        async with AsyncExitStack() as request_stack:
            while True:
                config: types.GenerateContentConfig | None = None
                try:
                    config = await self._prepare_query_config(
                        payloads,
                        tools,
                        payloads.get("tool_choice", "auto"),
                        system_instruction,
                        conversation_id=conversation_id,
                        explicit_cache_client=client if use_explicit_cache else None,
                        explicit_cache_key_out=cache_key_holder,
                    )
                    result, request = await request_stack.enter_async_context(
                        chat_request(
                            self,
                            "Gemini",
                            model,
                            lambda: client.models.generate_content_stream(
                                model=model,
                                contents=cast(types.ContentListUnion, conversation),
                                config=config,
                            ),
                            conversation_id=conversation_id,
                            max_attempts=request_max_retries,
                            streaming=True,
                        )
                    )
                    break
                except APIError as e:
                    if e.message is None:
                        e.message = ""
                    if (
                        config is not None
                        and config.cached_content
                        and self._is_cached_content_error(e)
                    ):
                        logger.info(
                            "Gemini explicit cache %s rejected (%s); retrying inline.",
                            config.cached_content,
                            e.message or e.code,
                        )
                        self._invalidate_explicit_cache(
                            cache_key_holder[0] if cache_key_holder else None,
                            model,
                            mark_negative=e.code != 404,
                        )
                        use_explicit_cache = False
                        continue
                    if "Developer instruction is not enabled" in e.message:
                        logger.warning(
                            f"{model} does not support system prompts; removing it automatically. This may affect persona settings.",
                        )
                        system_instruction = None
                    elif "Function calling is not enabled" in e.message:
                        logger.warning(
                            f"{model} does not support function calling; removing tools automatically."
                        )
                        tools = None
                    else:
                        raise
                    continue

            async for chunk in result:
                request.mark_first_chunk()
                if chunk.usage_metadata is not None:
                    merged_usage_metadata = self._merge_usage_metadata(
                        merged_usage_metadata, chunk.usage_metadata
                    )
                    request.usage = self._extract_usage(merged_usage_metadata)
                    context_token_usage = request.usage.total - (
                        merged_usage_metadata.thoughts_token_count or 0
                    )
                # Some endpoints send their final usage in a metadata-only frame.
                if finished:
                    continue
                llm_response = LLMResponse("assistant", is_chunk=True)

                if chunk.response_id:
                    response_id = chunk.response_id
                if not chunk.candidates:
                    logger.warning(f"Gemini stream chunk has empty candidates: {chunk}")
                    continue
                candidate = chunk.candidates[0]
                if candidate.finish_reason:
                    finish_reason = candidate.finish_reason
                    last_finish_reason = str(candidate.finish_reason)
                if not candidate.content:
                    logger.warning(f"Gemini stream chunk has empty content: {chunk}")
                    if candidate.finish_reason:
                        final_chunk = chunk
                        finished = True
                    continue

                chunk_parts = candidate.content.parts or []

                if chunk_parts and any(part.function_call for part in chunk_parts):
                    llm_response = LLMResponse("assistant", is_chunk=False)
                    llm_response.raw_completion = chunk
                    llm_response.result_chain = self._process_content_parts(
                        candidate,
                        llm_response,
                        validate_output=False,
                    )
                    # Prepend earlier server-side parts so replay keeps response order.
                    if pending_server_side_parts and llm_response.tools_call_ids:
                        google_extra = llm_response.tools_call_extra_content.setdefault(
                            llm_response.tools_call_ids[0], {}
                        ).setdefault("google", {})
                        google_extra["server_parts"] = [
                            *pending_server_side_parts,
                            *(google_extra.get("server_parts") or []),
                        ]
                    # This response replaces the whole turn in conversation
                    # history, so keep the narration and reasoning that were
                    # already streamed before the tool call. Dropping them made
                    # the user-visible text missing from history.
                    if accumulated_text or accumulated_reasoning:
                        parts = list(llm_response.result_chain.chain or [])
                        if accumulated_text:
                            parts.insert(0, Comp.Plain(accumulated_text))
                            llm_response.result_chain = MessageChain(chain=parts)
                        if accumulated_reasoning:
                            # _process_content_parts already stored the reasoning
                            # that came with the tool-call chunk itself, so append
                            # to it instead of overwriting that part.
                            llm_response.reasoning_content = accumulated_reasoning + (
                                llm_response.reasoning_content or ""
                            )
                    llm_response.id = chunk.response_id
                    request.mark_first_token()
                    tool_response = llm_response
                    finished = True
                    continue

                if chunk_parts:
                    self._append_stream_parts(accumulated_parts, chunk_parts)
                    final_chunk = chunk

                pending_server_side_parts.extend(
                    part.model_dump(exclude_none=True, mode="json")
                    for part in chunk_parts
                    if any(
                        getattr(part, attr, None) for attr in _SERVER_SIDE_PART_ATTRS
                    )
                )
                _f = False

                # Extract reasoning content
                reasoning = self._extract_reasoning_content(candidate)
                if reasoning:
                    _f = True
                    accumulated_reasoning += reasoning
                    llm_response.reasoning_content = reasoning
                if chunk.text:
                    _f = True
                    accumulated_text += chunk.text
                    llm_response.result_chain = MessageChain(
                        chain=[Comp.Plain(chunk.text)]
                    )
                if _f:
                    request.mark_first_token()
                    yield llm_response

                if candidate.finish_reason:
                    final_chunk = chunk
                    finished = True

            # Validate and finalize inside request_stack so EmptyModelOutputError
            # marks the ChatAttempt as status='error' and output-token fallback
            # is captured in chat_request_stats before the stack exits.
            if tool_response is not None:
                if merged_usage_metadata is not None or response_id is not None:
                    tool_response.raw_completion = self._build_stream_raw_completion(
                        tool_response.raw_completion,
                        candidate=None,
                        response_id=response_id,
                        usage_metadata=merged_usage_metadata,
                    )
                completed_response = tool_response
            else:
                final_candidate: types.Candidate | None = None
                if accumulated_parts or finish_reason is not None:
                    base_candidate = (
                        final_chunk.candidates[0]
                        if final_chunk is not None
                        and getattr(final_chunk, "candidates", None)
                        else None
                    )
                    content = (
                        types.Content.model_construct(
                            role="model", parts=accumulated_parts
                        )
                        if accumulated_parts
                        else None
                    )
                    if isinstance(base_candidate, types.Candidate):
                        final_candidate = base_candidate.model_copy(
                            update={
                                "content": content,
                                "finish_reason": finish_reason,
                            }
                        )
                    else:
                        final_candidate = types.Candidate.model_construct(
                            content=content,
                            finish_reason=finish_reason,
                        )
                final_response = LLMResponse("assistant", is_chunk=False)
                final_response.raw_completion = self._build_stream_raw_completion(
                    final_chunk,
                    candidate=final_candidate,
                    response_id=response_id,
                    usage_metadata=merged_usage_metadata,
                )
                if response_id is not None:
                    final_response.id = response_id
                if final_candidate is not None:
                    final_response.result_chain = self._process_content_parts(
                        final_candidate,
                        final_response,
                        validate_output=False,
                    )
                if accumulated_reasoning:
                    final_response.reasoning_content = accumulated_reasoning
                if accumulated_text and not any(
                    not isinstance(part, Comp.Plain)
                    for part in (
                        final_response.result_chain.chain
                        if final_response.result_chain
                        else []
                    )
                ):
                    final_response.result_chain = MessageChain(
                        chain=[Comp.Plain(accumulated_text)],
                    )
                self._ensure_usable_response(
                    final_response,
                    response_id=getattr(final_response, "id", None),
                    finish_reason=last_finish_reason,
                )
                completed_response = final_response

            if request.usage is not None and request.usage.output == 0:
                visible_text = completed_response.completion_text or ""
                reasoning_text = completed_response.reasoning_content or ""
                has_tool_calls = bool(completed_response.tools_call_name)
                if visible_text.strip() or reasoning_text.strip() or has_tool_calls:
                    counter = EstimateTokenCounter()
                    visible_est = counter._estimate_tokens(visible_text)
                    if has_tool_calls:
                        tool_json = json.dumps(
                            [
                                {"name": n, "args": a}
                                for n, a in zip(
                                    completed_response.tools_call_name,
                                    completed_response.tools_call_args,
                                )
                            ],
                            ensure_ascii=False,
                        )
                        visible_est += counter._estimate_tokens(tool_json)
                    reasoning_est = counter._estimate_tokens(reasoning_text)
                    estimated_output = max(1, visible_est + reasoning_est)
                    estimated_visible = (
                        max(1, visible_est)
                        if (visible_text.strip() or has_tool_calls)
                        else 0
                    )
                    request.usage = TokenUsage(
                        input_other=request.usage.input_other,
                        input_cached=request.usage.input_cached,
                        output=estimated_output,
                    )
                    context_token_usage = request.usage.input + estimated_visible
                    logger.debug(
                        "Gemini stream relay reported 0 output tokens despite non-empty "
                        "output; estimated %d output tokens locally.",
                        estimated_output,
                    )

            if (
                request.time_to_first_chunk is not None
                and request.time_to_first_token is not None
                and (request.time_to_first_token - request.time_to_first_chunk) >= 1.0
            ):
                logger.debug(
                    "Gemini stream TTFT breakdown: first_chunk=%.2fs, first_token=%.2fs "
                    "(hidden thinking/buffer gap=%.2fs).",
                    request.time_to_first_chunk,
                    request.time_to_first_token,
                    request.time_to_first_token - request.time_to_first_chunk,
                )

            completed_response.usage = request.usage
            completed_response.context_token_usage = context_token_usage

        assert completed_response is not None
        yield completed_response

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
        tool_choice: Literal["auto", "required", "none"] = "auto",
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
                for tcr in tool_calls_result:
                    context_query.extend(tcr.to_openai_messages())

        model = model or self.get_model()

        payloads = {"messages": context_query, "model": model}
        if func_tool and not func_tool.empty():
            payloads["tool_choice"] = tool_choice

        retry = 10
        keys = self.api_keys.copy()

        for _ in range(retry):
            # Keep the credential and SDK client paired if another request
            # rotates the provider while this attempt is in flight.
            request_key = self.chosen_api_key
            request_client = self.client
            try:
                query_kwargs = {}
                if conversation_id:
                    query_kwargs["conversation_id"] = conversation_id
                return await self._query(
                    payloads,
                    func_tool,
                    request_max_retries=request_max_retries,
                    client=request_client,
                    **query_kwargs,
                )
            except APIError as e:
                if await self._handle_api_error(e, keys, request_key):
                    continue
                break

        raise Exception("Gemini request failed.")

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
        tool_choice: Literal["auto", "required", "none"] = "auto",
        request_max_retries: int | None = None,
        *,
        extra_user_content_parts=None,
        **kwargs,
    ) -> AsyncGenerator[LLMResponse, None]:
        if not self.should_use_streaming(True):
            response = await self.text_chat(
                prompt=prompt,
                session_id=session_id,
                image_urls=image_urls,
                audio_urls=audio_urls,
                func_tool=func_tool,
                contexts=contexts,
                system_prompt=system_prompt,
                tool_calls_result=tool_calls_result,
                model=model,
                extra_user_content_parts=extra_user_content_parts,
                tool_choice=tool_choice,
                request_max_retries=request_max_retries,
                **kwargs,
            )
            yield response
            return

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
                for tcr in tool_calls_result:
                    context_query.extend(tcr.to_openai_messages())

        model = model or self.get_model()

        payloads = {"messages": context_query, "model": model}
        if func_tool and not func_tool.empty():
            payloads["tool_choice"] = tool_choice

        retry = 10
        keys = self.api_keys.copy()

        for _ in range(retry):
            request_key = self.chosen_api_key
            request_client = self.client
            emitted_any = False
            completed = False
            try:
                query_kwargs = {}
                if conversation_id:
                    query_kwargs["conversation_id"] = conversation_id
                async with aclosing(
                    self._query_stream(
                        payloads,
                        func_tool,
                        request_max_retries=request_max_retries,
                        client=request_client,
                        **query_kwargs,
                    )
                ) as responses:
                    async for response in responses:
                        emitted_any = True
                        if not response.is_chunk:
                            completed = True
                        yield response
                if completed:
                    self.record_stream_health(empty_output=False)
                break
            except EmptyModelOutputError:
                if not emitted_any:
                    self.record_stream_health(empty_output=True)
                    if self.resolve_streaming_mode() == "auto":
                        logger.warning(
                            "Gemini stream returned empty output on %s in auto streaming "
                            "mode; retrying single request non-streaming.",
                            model,
                        )
                        fallback_kwargs = dict(kwargs)
                        if conversation_id:
                            fallback_kwargs["conversation_id"] = conversation_id
                        recovered = await self.text_chat(
                            prompt=prompt,
                            session_id=session_id,
                            image_urls=image_urls,
                            audio_urls=audio_urls,
                            func_tool=func_tool,
                            contexts=contexts,
                            system_prompt=system_prompt,
                            tool_calls_result=tool_calls_result,
                            model=model,
                            extra_user_content_parts=extra_user_content_parts,
                            tool_choice=tool_choice,
                            request_max_retries=request_max_retries,
                            **fallback_kwargs,
                        )
                        yield recovered
                        return
                raise
            except APIError as e:
                if await self._handle_api_error(e, keys, request_key):
                    continue
                break

    async def get_models(self):
        client = self.client
        if client is None:
            raise RuntimeError("Gemini client is closed.")
        try:
            models = await retry_provider_request(
                "Gemini",
                lambda: client.models.list(),
            )
            return [
                m.name.replace("models/", "")
                for m in models
                if m.supported_actions
                and "generateContent" in m.supported_actions
                and m.name
            ]
        except APIError as e:
            raise Exception(f"Failed to fetch Gemini model list: {e.message}")

    def get_current_key(self) -> str:
        return self.chosen_api_key

    def get_keys(self) -> list[str]:
        return self.api_keys

    def set_key(self, key) -> None:
        self.chosen_api_key = key
        self._init_client()

    async def assemble_context(
        self,
        text: str,
        image_urls: list[str] | None = None,
        audio_urls: list[str] | None = None,
        extra_user_content_parts: list[ContentPart] | None = None,
    ):
        """组装上下文。"""

        async def resolve_image_part(image_url: str) -> dict | None:
            image_data = await resolve_media_ref_to_base64_data(
                image_url,
                media_type="image",
            )
            if not image_data:
                logger.warning("Image preprocessing returned no data; ignoring it.")
                return None
            return {
                "type": "image_url",
                "image_url": {"url": image_data.to_data_url()},
            }

        async def resolve_audio_part(audio_path: str) -> dict | None:
            try:
                audio_data = await resolve_media_ref_to_base64_data(
                    audio_path,
                    media_type="audio",
                    strict=True,
                )
            except Exception as exc:
                logger.warning(
                    "Audio preprocessing failed; ignoring it. Error: %s", exc
                )
                return None

            if not audio_data:
                logger.warning("Audio preprocessing returned no data; ignoring it.")
                return None
            return {
                "type": "audio_url",
                "audio_url": {"url": audio_data.to_data_url()},
            }

        # 构建内容块列表
        content_blocks = []

        # 1. 用户原始发言（OpenAI 建议：用户发言在前）
        if text:
            content_blocks.append({"type": "text", "text": text})
        elif image_urls:
            # 如果没有文本但有图片，添加占位文本
            content_blocks.append({"type": "text", "text": "[Image]"})
        elif audio_urls:
            content_blocks.append({"type": "text", "text": "[Audio]"})
        elif extra_user_content_parts:
            # 如果只有额外内容块，也需要添加占位文本
            content_blocks.append({"type": "text", "text": " "})

        # 2. 额外的内容块（系统提醒、指令等）
        if extra_user_content_parts:
            for part in extra_user_content_parts:
                if isinstance(part, TextPart):
                    content_blocks.append({"type": "text", "text": part.text})
                elif isinstance(part, ImageURLPart):
                    image_part = await resolve_image_part(part.image_url.url)
                    if image_part:
                        content_blocks.append(image_part)
                elif isinstance(part, AudioURLPart):
                    audio_part = await resolve_audio_part(part.audio_url.url)
                    if audio_part:
                        content_blocks.append(audio_part)
                else:
                    raise ValueError(
                        f"Unsupported extra content part type: {type(part)}"
                    )

        # 3. 图片内容
        if image_urls:
            for image_url in image_urls:
                image_part = await resolve_image_part(image_url)
                if image_part:
                    content_blocks.append(image_part)

        if audio_urls:
            for audio_path in audio_urls:
                audio_part = await resolve_audio_part(audio_path)
                if audio_part:
                    content_blocks.append(audio_part)

        # 如果只有主文本且没有额外内容块和图片，返回简单格式以保持向后兼容
        if (
            text
            and not extra_user_content_parts
            and not image_urls
            and not audio_urls
            and len(content_blocks) == 1
            and content_blocks[0]["type"] == "text"
        ):
            return {"role": "user", "content": content_blocks[0]["text"]}

        # 否则返回多模态格式
        return {"role": "user", "content": content_blocks}

    async def encode_image_bs64(self, image_url: str) -> str:
        """将图片转换为 base64"""
        image_data = await resolve_media_ref_to_base64_data(
            image_url,
            media_type="image",
            strict=True,
        )
        if image_data is None:
            raise RuntimeError(
                f"Failed to encode image data: {describe_media_ref(image_url)}"
            )
        return image_data.to_data_url()

    async def _close_httpx_client(self, client: httpx.AsyncClient | None) -> None:
        """Safely close an httpx.AsyncClient, swallowing errors for idempotency."""
        if client is None:
            return
        try:
            await client.aclose()
        except Exception as e:
            # Idempotent: ignore errors from already-closed or broken clients,
            # but log at debug to aid diagnosing unexpected shutdown issues.
            logger.debug(f"[Gemini] Ignored error while closing httpx client: {e}")

    async def terminate(self) -> None:
        # Close the active Gemini client (external httpx client is managed
        # separately so genai.Client.aclose skips it).
        if self.client is not None:
            try:
                await self.client.aclose()
            except Exception:
                pass
            self.client = None

        await self._close_httpx_client(self._http_client)
        self._http_client = None
        entries = getattr(self, "_explicit_cache_entries", None)
        if isinstance(entries, dict):
            entries.clear()
        neg_until = getattr(self, "_explicit_cache_negative_until", None)
        if isinstance(neg_until, dict):
            neg_until.clear()
