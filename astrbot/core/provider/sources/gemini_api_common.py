import os


def gemini_api_version() -> str | None:
    """Keep the Developer API on v1beta by default for preview models.

    Returns:
        The Developer API default, or None to let the SDK resolve an explicit
        environment override or its Enterprise (Vertex AI) default.
    """
    enterprise = os.getenv(
        "GOOGLE_GENAI_USE_ENTERPRISE", os.getenv("GOOGLE_GENAI_USE_VERTEXAI", "")
    )
    if os.getenv("GOOGLE_GENAI_API_VERSION") or enterprise.lower() in {"true", "1"}:
        return None
    return "v1beta"


def vertex_model_ids(config: dict) -> list[str]:
    """Return the configured picker IDs without initializing Google credentials."""
    ids = config.get("gm_vertex_models", [config.get("model")])
    if not isinstance(ids, list):
        return []
    return list(
        dict.fromkeys(m.strip() for m in ids if isinstance(m, str) and m.strip())
    )
