"""Read-only built-in tools for lossless CAS retrieval of tool outputs and history images."""

from __future__ import annotations

import asyncio
import base64
import json

from mcp.types import CallToolResult, ImageContent, TextContent
from pydantic import Field
from pydantic.dataclasses import dataclass

from astrbot.core.agent.cas_store import (
    CAS_MAX_READ_CHARS,
    CAS_MAX_READ_LINES,
    get_cas_store,
)
from astrbot.core.agent.run_context import ContextWrapper
from astrbot.core.agent.tool import FunctionTool, ToolExecResult
from astrbot.core.astr_agent_runtime.context import AstrAgentContext


@dataclass
class ReadToolOutputTool(FunctionTool[AstrAgentContext]):
    """Read-only tool for paginated lossless retrieval of archived tool outputs."""

    name: str = "read_tool_output"
    description: str = (
        "Read a lossless slice of an archived tool output by its 64-hex SHA-256 "
        "handle from `[tool_output_ref sha256=...]`. Call only when a handle is present."
    )
    parameters: dict = Field(
        default_factory=lambda: {
            "type": "object",
            "properties": {
                "sha256": {
                    "type": "string",
                    "description": "64-character hex SHA-256 handle from `[tool_output_ref sha256=...]`.",
                },
                "offset": {
                    "type": "integer",
                    "description": "0-based starting character or line offset. Defaults to 0.",
                    "default": 0,
                },
                "limit": {
                    "type": "integer",
                    "description": (
                        f"Maximum characters (up to {CAS_MAX_READ_CHARS}) or lines "
                        f"(up to {CAS_MAX_READ_LINES}) to return. Defaults to 4000."
                    ),
                    "default": 4000,
                },
                "unit": {
                    "type": "string",
                    "enum": ["chars", "lines"],
                    "description": "Pagination unit: 'chars' (default) or 'lines'.",
                    "default": "chars",
                },
            },
            "required": ["sha256"],
        }
    )

    async def call(
        self, context: ContextWrapper[AstrAgentContext], **kwargs
    ) -> ToolExecResult:
        """Return a paginated lossless slice of an archived tool output.

        Args:
            context: Active agent execution context.
            **kwargs: Tool parameters (``sha256``, ``offset``, ``limit``, ``unit``).

        Returns:
            JSON string with slice metadata and exact content, or an error string.
        """
        sha256 = str(kwargs.get("sha256") or "").strip()
        if not sha256:
            return "error: sha256 parameter is required."
        try:
            offset = int(kwargs.get("offset", 0))
            limit = int(kwargs.get("limit", 4000))
        except (TypeError, ValueError):
            return "error: offset and limit must be integers."
        unit = str(kwargs.get("unit", "chars")).strip().lower()
        if unit not in {"chars", "lines"}:
            return "error: unit must be 'chars' or 'lines'."

        result = await asyncio.to_thread(
            get_cas_store().read_tool_output,
            sha256,
            offset=offset,
            limit=limit,
            unit=unit,  # type: ignore[arg-type]
        )
        if result is None:
            return f"error: archived tool output not found for sha256={sha256}."
        return json.dumps(result, ensure_ascii=False)


@dataclass
class InspectHistoryImageTool(FunctionTool[AstrAgentContext]):
    """Read-only tool for lossless on-demand retrieval of archived history images."""

    name: str = "inspect_history_image"
    description: str = (
        "Retrieve original lossless pixels of an archived history image by its "
        "64-hex SHA-256 handle from `[history_image sha256=...]`. Call only when a handle is present."
    )
    parameters: dict = Field(
        default_factory=lambda: {
            "type": "object",
            "properties": {
                "sha256": {
                    "type": "string",
                    "description": "64-character hex SHA-256 handle from `[history_image sha256=...]`.",
                },
            },
            "required": ["sha256"],
        }
    )

    async def call(
        self, context: ContextWrapper[AstrAgentContext], **kwargs
    ) -> ToolExecResult:
        """Load archived image bytes and return them as a visual tool result.

        Args:
            context: Active agent execution context.
            **kwargs: Tool parameters (``sha256``).

        Returns:
            ``CallToolResult`` with exact image content and metadata, or an error string.
        """
        sha256 = str(kwargs.get("sha256") or "").strip()
        if not sha256:
            return "error: sha256 parameter is required."

        loaded = await asyncio.to_thread(get_cas_store().read_image, sha256)
        if loaded is None:
            return f"error: archived history image not found for sha256={sha256}."

        raw_bytes, mime_type, meta = loaded
        width, height = meta.get("width"), meta.get("height")
        dims = f"{width}x{height}" if width and height else "unknown"
        b64_data = base64.b64encode(raw_bytes).decode("ascii")
        return CallToolResult(
            content=[
                TextContent(
                    type="text",
                    text=(
                        f"Restored lossless history image sha256={meta['sha256']} "
                        f"({mime_type}, dims={dims}, bytes={len(raw_bytes)})."
                    ),
                ),
                ImageContent(
                    type="image",
                    data=b64_data,
                    mimeType=mime_type,
                ),
            ]
        )
