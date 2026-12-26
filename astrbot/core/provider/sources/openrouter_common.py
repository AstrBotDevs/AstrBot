import time
from typing import Any
from weakref import WeakKeyDictionary

import httpx
import openai

OPENROUTER_API_BASE = "https://openrouter.ai/api/v1"
OPENROUTER_HEADERS = {
    "HTTP-Referer": "https://github.com/AstrBotDevs/AstrBot",
    "X-OpenRouter-Title": "AstrBot",
    "X-OpenRouter-Categories": "general-chat,personal-agent",
}

_CATALOG_TTL_SECONDS = 600.0
_catalog_cache: WeakKeyDictionary[
    openai.AsyncOpenAI, dict[str, tuple[float, dict[str, dict[str, Any]]]]
] = WeakKeyDictionary()


def normalize_openrouter_api_base(
    api_base: str | None,
    *strip_suffixes: str,
) -> str:
    """Normalize an OpenRouter API base URL and strip accidental endpoint suffixes.

    Args:
        api_base: Configured API base URL, or None/empty for the default base.
        *strip_suffixes: Endpoint path suffixes to strip if pasted by the user.

    Returns:
        Normalized OpenRouter API base URL without a trailing slash.
    """
    normalized = (api_base or "").strip().rstrip("/")
    if not normalized:
        return OPENROUTER_API_BASE
    for suffix in strip_suffixes:
        if normalized.endswith(suffix):
            normalized = normalized[: -len(suffix)].rstrip("/")
    return normalized or OPENROUTER_API_BASE


def merge_openrouter_headers(request_headers: dict[str, str]) -> dict[str, str]:
    """Merge default OpenRouter attribution headers with user-configured headers.

    Args:
        request_headers: Existing provider headers, which take precedence.

    Returns:
        Combined header mapping without case-variant duplicates.
    """
    merged = dict(OPENROUTER_HEADERS)
    lower_to_key = {key.lower(): key for key in merged}
    for key, value in request_headers.items():
        existing = lower_to_key.pop(key.lower(), None)
        if existing is not None:
            merged.pop(existing, None)
        merged[key] = value
        lower_to_key[key.lower()] = key
    return merged


def format_openrouter_error(exc: openai.APIStatusError) -> str:
    """Format an OpenRouter API status error with its upstream error details.

    Args:
        exc: OpenAI SDK status error returned by the OpenRouter endpoint.

    Returns:
        Human-readable error string including status code and upstream detail.
    """
    body = exc.body
    detail = ""
    if isinstance(body, dict):
        detail = body.get("message") or ""
        raw = (body.get("metadata") or {}).get("raw")
        if isinstance(raw, str) and raw and raw != detail:
            detail = f"{detail} - {raw}" if detail else raw
    if not detail:
        detail = exc.response.text[:500].strip() or str(exc)
    return f"OpenRouter API error (HTTP {exc.status_code}): {detail}"


async def fetch_openrouter_catalog(
    client: openai.AsyncOpenAI,
    catalog_path: str,
) -> dict[str, dict[str, Any]]:
    """Fetch and cache an OpenRouter capability model catalog by model ID.

    Args:
        client: Configured OpenRouter provider client.
        catalog_path: Relative catalog endpoint path, e.g. ``/audio/speech/models``.

    Returns:
        Mapping from model ID to its catalog entry dictionary.
    """
    catalogs = _catalog_cache.setdefault(client, {})
    now = time.monotonic()
    cached = catalogs.get(catalog_path)
    if cached is not None and now - cached[0] < _CATALOG_TTL_SECONDS:
        return cached[1]

    response = await client.with_options(timeout=10.0, max_retries=0).get(
        catalog_path, cast_to=httpx.Response
    )
    payload = response.json()

    items = payload.get("data", []) if isinstance(payload, dict) else []
    catalog = {
        item["id"]: item
        for item in items
        if isinstance(item, dict) and isinstance(item.get("id"), str)
    }
    catalogs[catalog_path] = (now, catalog)
    return catalog


async def validate_openrouter_model(
    client: openai.AsyncOpenAI,
    catalog_path: str,
    model: str,
    capability: str,
    *,
    hint: str = "",
) -> None:
    """Validate that a model belongs to OpenRouter's capability catalog during tests.

    Network or catalog fetch failures are ignored so offline/custom mirrors are
    not blocked from running the actual provider test request.

    Args:
        client: Configured OpenRouter provider client.
        catalog_path: Relative catalog endpoint path.
        model: Configured model ID to check.
        capability: Human-readable capability label (e.g. ``speech-to-text``).
        hint: Optional guidance appended when the model is not listed.

    Raises:
        ValueError: If the catalog loads successfully and ``model`` is absent.
    """
    try:
        catalog = await fetch_openrouter_catalog(client, catalog_path)
    except (openai.APIError, ValueError):
        return

    if catalog and model not in catalog:
        if model.endswith(":free") and model.removesuffix(":free") in catalog:
            return
        message = (
            f"Model '{model}' is not in OpenRouter's {capability} catalog "
            f"({str(client.base_url).rstrip('/')}{catalog_path})."
        )
        if hint:
            message = f"{message} {hint}"
        raise ValueError(message)
