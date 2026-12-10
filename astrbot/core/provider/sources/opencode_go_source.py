import contextvars
import uuid
from collections.abc import AsyncGenerator
from typing import Any, Literal

import httpx

from astrbot.core.utils.network_utils import create_proxy_client

from ..entities import LLMResponse
from ..headers import build_provider_headers
from ..register import register_provider_adapter
from .openai_source import ProviderOpenAIOfficial

OPENCODE_GO_BASE_URL = "https://opencode.ai/inference/go"
OPENCODE_GO_CHAT_API_BASE = f"{OPENCODE_GO_BASE_URL}/openai/v1"
OPENCODE_GO_MODELS_URL = f"{OPENCODE_GO_BASE_URL}/v1/models"
OPENCODE_GO_SESSION_HEADER = "x-opencode-session"

_opencode_go_session: contextvars.ContextVar[str] = contextvars.ContextVar(
    "opencode_go_session", default=""
)


@register_provider_adapter(
    "opencode_go_chat_completion",
    "OpenCode Go Provider Adapter",
)
class ProviderOpenCodeGo(ProviderOpenAIOfficial):
    """OpenCode Go chat provider using its OpenAI translation endpoint."""

    def __init__(self, provider_config: dict, provider_settings: dict) -> None:
        """Initialize the provider with Go's OpenAI-compatible endpoint.

        Args:
            provider_config: Provider configuration, including API keys.
            provider_settings: Shared provider settings.
        """
        merged_config = dict(provider_config)
        merged_config.setdefault("api_base", OPENCODE_GO_CHAT_API_BASE)
        merged_config.setdefault("model", "")
        self._fallback_session_id = uuid.uuid4().hex
        super().__init__(merged_config, provider_settings)

    def _create_http_client(self, provider_config: dict) -> httpx.AsyncClient:
        """Create an OpenAI client that attaches the active Go session ID.

        Args:
            provider_config: Provider configuration used by the base adapter.

        Returns:
            The configured HTTP client.
        """
        client = super()._create_http_client(provider_config)
        fallback_session_id = self._fallback_session_id

        async def add_session_header(request: httpx.Request) -> None:
            session_id = _opencode_go_session.get() or fallback_session_id
            request.headers[OPENCODE_GO_SESSION_HEADER] = session_id

        client.event_hooks["request"].append(add_session_header)
        return client

    async def get_models(self) -> list[str]:
        """Fetch the current Go model catalog.

        Returns:
            Model IDs available to the configured Go key.
        """
        headers = build_provider_headers(self.provider_config.get("custom_headers"))
        headers["Authorization"] = f"Bearer {self.get_current_key()}"
        headers[OPENCODE_GO_SESSION_HEADER] = self._fallback_session_id
        async with create_proxy_client(
            "OpenCodeGo",
            self.provider_config.get("proxy") or None,
            headers=headers,
        ) as client:
            response = await client.get(OPENCODE_GO_MODELS_URL, timeout=15)
            response.raise_for_status()
            data: Any = response.json()

        raw_models = data.get("data", []) if isinstance(data, dict) else []
        return sorted(
            str(model["id"])
            for model in raw_models
            if isinstance(model, dict) and isinstance(model.get("id"), str)
        )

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
        tool_choice: Literal["auto", "required"] = "auto",
        request_max_retries: int | None = None,
        **kwargs,
    ) -> LLMResponse:
        """Send a chat request with its Go session header.

        Args:
            prompt: User prompt text.
            session_id: AstrBot session ID sent to OpenCode Go.
            image_urls: Optional image URLs.
            audio_urls: Optional audio URLs.
            func_tool: Tools exposed to the model.
            contexts: Previous conversation messages.
            system_prompt: Optional system prompt.
            tool_calls_result: Results of previous tool calls.
            model: Optional model override.
            extra_user_content_parts: Additional user content parts.
            tool_choice: Tool selection mode.
            request_max_retries: Maximum HTTP request retries.
            **kwargs: Additional arguments for the OpenAI provider.

        Returns:
            The model response.
        """
        token = _opencode_go_session.set(session_id or "")
        try:
            return await super().text_chat(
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
        finally:
            _opencode_go_session.reset(token)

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
        tool_choice: Literal["auto", "required"] = "auto",
        request_max_retries: int | None = None,
        **kwargs,
    ) -> AsyncGenerator[LLMResponse, None]:
        """Stream a chat request with its Go session header.

        Args:
            prompt: User prompt text.
            session_id: AstrBot session ID sent to OpenCode Go.
            image_urls: Optional image URLs.
            audio_urls: Optional audio URLs.
            func_tool: Tools exposed to the model.
            contexts: Previous conversation messages.
            system_prompt: Optional system prompt.
            tool_calls_result: Results of previous tool calls.
            model: Optional model override.
            tool_choice: Tool selection mode.
            request_max_retries: Maximum HTTP request retries.
            **kwargs: Additional arguments for the OpenAI provider.

        Yields:
            Incremental model response chunks.
        """
        token = _opencode_go_session.set(session_id or "")
        try:
            async for response in super().text_chat_stream(
                prompt=prompt,
                session_id=session_id,
                image_urls=image_urls,
                audio_urls=audio_urls,
                func_tool=func_tool,
                contexts=contexts,
                system_prompt=system_prompt,
                tool_calls_result=tool_calls_result,
                model=model,
                tool_choice=tool_choice,
                request_max_retries=request_max_retries,
                **kwargs,
            ):
                yield response
        finally:
            _opencode_go_session.reset(token)
