"""Cache-friendly deferred tool discovery and static proxy invocation.

In ``deferred_tool_search`` mode, the wire ``tools`` array sent to the LLM is
frozen for the entire session: it contains only a bounded set of pinned core
tools plus two static meta-tools (``astrbot_tool_search`` and
``astrbot_invoke_tool``). On-demand schemas are returned inside regular ``tool``
result messages rather than mutating the top-level ``tools`` prefix, preserving
prompt-cache / KV-cache stability across every round of a multi-step tool loop.

Plugin hook compatibility:
    Raw model responses in ``deferred_tool_search`` mode report
    ``astrbot_tool_search`` or ``astrbot_invoke_tool`` in
    ``LLMResponse.tools_call_name`` (with ``{"name": "<target>", "arguments": {...}}``
    for proxy invocations), while ``ToolLoopAgentRunner._handle_function_tools``
    unwraps ``astrbot_invoke_tool`` before invoking the target ``FunctionTool``
    and ``on_tool_start``. Plugins inspecting raw assistant tool calls can use
    :func:`unwrap_deferred_tool_call` (or check ``DEFERRED_TOOL_META_NAMES``) to
    resolve the underlying target tool name and arguments consistently.
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from astrbot.core.agent.tool import FunctionTool, ToolSet, canonicalize_json_schema

DEFERRED_TOOL_SEARCH_NAME = "astrbot_tool_search"
DEFERRED_TOOL_INVOKE_NAME = "astrbot_invoke_tool"
DEFERRED_TOOL_META_NAMES: frozenset[str] = frozenset(
    {DEFERRED_TOOL_SEARCH_NAME, DEFERRED_TOOL_INVOKE_NAME}
)
DEFAULT_DEFERRED_PINNED_LIMIT = 16


def unwrap_deferred_tool_call(tool_name: str, raw_args: Any) -> tuple[str, Any]:
    """Unwrap an ``astrbot_invoke_tool`` proxy call into ``(target_name, target_args)``.

    Non-proxy calls or malformed payloads are returned unchanged so observers can
    call this unconditionally on any ``(name, arguments)`` pair from
    ``LLMResponse`` or assistant history messages.
    """
    if tool_name != DEFERRED_TOOL_INVOKE_NAME:
        return tool_name, raw_args
    args_obj: Any = raw_args
    if isinstance(args_obj, str):
        stripped = args_obj.strip()
        if not stripped:
            return tool_name, raw_args
        try:
            args_obj = json.loads(stripped)
        except ValueError:
            return tool_name, raw_args
    if not isinstance(args_obj, dict):
        return tool_name, raw_args
    raw_target = args_obj.get("name")
    if not isinstance(raw_target, str) or not raw_target.strip():
        return tool_name, raw_args
    raw_target_args = args_obj.get("arguments")
    if raw_target_args is None:
        return raw_target.strip(), {}
    if isinstance(raw_target_args, dict):
        return raw_target.strip(), raw_target_args
    if isinstance(raw_target_args, str):
        stripped_inner = raw_target_args.strip()
        if not stripped_inner:
            return raw_target.strip(), {}
        try:
            parsed = json.loads(stripped_inner)
        except ValueError:
            return tool_name, raw_args
        if isinstance(parsed, dict):
            return raw_target.strip(), parsed
    return tool_name, raw_args


DEFAULT_SEARCH_LIMIT = 8
MAX_SEARCH_LIMIT = 20

# Generic AstrBot runtime tools that stay directly callable without discovery
# when present in the active tool set.
DEFAULT_CORE_PINNED_TOOL_NAMES: tuple[str, ...] = (
    "send_message_to_user",
    "get_group_message_history",
    "read_tool_output",
    "inspect_history_image",
    "astr_kb_search",
    "web_search",
    "create_future_task",
    "list_future_tasks",
    "delete_future_task",
)

TOOL_CALL_PROMPT_DEFERRED_SEARCH_MODE = (
    "<deferred_tool_instructions>\n"
    "Additional specialized tools are indexed behind `astrbot_tool_search` and "
    "executed through `astrbot_invoke_tool`.\n"
    "When a needed capability is not among the directly exposed tools, call "
    "`astrbot_tool_search(query=...)` (or `names=[...]`) to inspect matching "
    "tool schemas, then call `astrbot_invoke_tool(name=..., arguments={...})` "
    "using the returned parameter schema.\n"
    "</deferred_tool_instructions>"
)

_TOKEN_SPLIT_RE = re.compile(r"[^0-9a-zA-Z\u4e00-\u9fff]+")


def build_deferred_search_tool() -> FunctionTool:
    """Build the static ``astrbot_tool_search`` meta-tool schema."""
    return FunctionTool(
        name=DEFERRED_TOOL_SEARCH_NAME,
        description=(
            "Search deferred tools by keyword or exact tool name(s) and return "
            "their full JSON parameter schemas so you can invoke them with "
            "astrbot_invoke_tool. Pass query='*' to browse available deferred tools."
        ),
        parameters={
            "type": "object",
            "properties": {
                "limit": {
                    "type": "integer",
                    "description": "Maximum number of matching tools to return (1-20, default 8).",
                },
                "names": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Optional exact tool names whose full schemas should be returned.",
                },
                "query": {
                    "type": "string",
                    "description": "Keywords describing the capability or tool name to search for.",
                },
            },
        },
        handler=None,
    )


def build_deferred_invoke_tool() -> FunctionTool:
    """Build the static ``astrbot_invoke_tool`` meta-tool schema."""
    return FunctionTool(
        name=DEFERRED_TOOL_INVOKE_NAME,
        description=(
            "Invoke any deferred tool by its exact name with a JSON arguments "
            "object matching the schema returned by astrbot_tool_search."
        ),
        parameters={
            "type": "object",
            "properties": {
                "arguments": {
                    "type": "object",
                    "description": "JSON object of arguments for the target tool.",
                },
                "name": {
                    "type": "string",
                    "description": "Exact name of the tool to invoke.",
                },
            },
            "required": ["name"],
        },
        handler=None,
    )


def _tokenize_search_text(text: str) -> list[str]:
    lowered = text.lower()
    raw_tokens = [tok for tok in _TOKEN_SPLIT_RE.split(lowered) if tok]
    tokens: list[str] = []
    for tok in raw_tokens:
        if "_" in tok:
            tokens.append(tok)
            tokens.extend(part for part in tok.split("_") if part)
        else:
            tokens.append(tok)
    return tokens


def _score_tool_match(
    tool: FunctionTool, query_lower: str, query_tokens: list[str]
) -> int:
    name_lower = tool.name.lower()
    desc_lower = (tool.description or "").lower()
    props = (
        tool.parameters.get("properties", {})
        if isinstance(tool.parameters, dict)
        else {}
    )
    prop_names = (
        " ".join(sorted(props.keys())).lower() if isinstance(props, dict) else ""
    )

    score = 0
    if query_lower == name_lower:
        score += 100
    elif query_lower in name_lower:
        score += 40
    elif query_lower in desc_lower:
        score += 20

    for tok in query_tokens:
        if tok == name_lower:
            score += 50
        elif tok in name_lower:
            score += 15
        if tok in desc_lower:
            score += 8
        if tok in prop_names:
            score += 5
    return score


@dataclass(frozen=True, slots=True)
class DeferredToolSession:
    """Immutable per-run deferred tool index with a static wire ``ToolSet``."""

    wire_tool_set: ToolSet
    deferred_by_name: dict[str, FunctionTool]
    all_active_by_name: dict[str, FunctionTool]

    @classmethod
    def from_tool_set(
        cls,
        tool_set: ToolSet,
        *,
        pinned_names: Sequence[str] | None = None,
        max_pinned: int = DEFAULT_DEFERRED_PINNED_LIMIT,
    ) -> DeferredToolSession:
        """Partition active tools into pinned wire tools and deferred catalog tools.

        The resulting ``wire_tool_set`` is frozen and deterministic for a given
        input ``ToolSet`` so repeated LLM calls keep an identical ``tools``
        prefix.
        """
        active_tools = sorted(
            (
                tool
                for tool in tool_set.tools
                if getattr(tool, "active", True)
                and tool.name
                not in {DEFERRED_TOOL_SEARCH_NAME, DEFERRED_TOOL_INVOKE_NAME}
            ),
            key=lambda tool: tool.name,
        )
        all_active_by_name = {tool.name: tool for tool in active_tools}
        safe_limit = max(0, int(max_pinned))

        explicit_pinned = {
            name.strip()
            for name in (pinned_names or ())
            if isinstance(name, str) and name.strip()
        }
        has_explicit_pin_policy = bool(explicit_pinned) or any(
            getattr(tool, "always_load", False) for tool in active_tools
        )

        # If every active tool already fits within the pinned budget and no
        # explicit subset was requested, expose them directly with zero overhead.
        if len(active_tools) <= safe_limit and not has_explicit_pin_policy:
            return cls(
                wire_tool_set=ToolSet(list(active_tools)),
                deferred_by_name={},
                all_active_by_name=all_active_by_name,
            )

        pinned: list[FunctionTool] = []
        pinned_set: set[str] = set()

        def _pin(tool: FunctionTool) -> None:
            if tool.name not in pinned_set:
                pinned.append(tool)
                pinned_set.add(tool.name)

        # 1. Explicitly pinned names and tools marked always_load.
        for tool in active_tools:
            if tool.name in explicit_pinned or getattr(tool, "always_load", False):
                _pin(tool)

        # 2. Built-in AstrBot core tools up to safe_limit.
        core_set = set(DEFAULT_CORE_PINNED_TOOL_NAMES)
        for tool in active_tools:
            if len(pinned) >= safe_limit:
                break
            if tool.name in core_set:
                _pin(tool)

        # 3. If no explicit pin policy was provided, fill remaining slots
        # deterministically up to safe_limit (only when some tools remain deferred).
        if not has_explicit_pin_policy:
            for tool in active_tools:
                if len(pinned) >= safe_limit:
                    break
                _pin(tool)

        deferred = [tool for tool in active_tools if tool.name not in pinned_set]
        if not deferred:
            return cls(
                wire_tool_set=ToolSet(sorted(pinned, key=lambda t: t.name)),
                deferred_by_name={},
                all_active_by_name=all_active_by_name,
            )

        wire_tools = sorted(
            [*pinned, build_deferred_search_tool(), build_deferred_invoke_tool()],
            key=lambda tool: tool.name,
        )
        return cls(
            wire_tool_set=ToolSet(wire_tools),
            deferred_by_name={tool.name: tool for tool in deferred},
            all_active_by_name=all_active_by_name,
        )

    def search(
        self,
        *,
        query: str | None = None,
        names: Sequence[str] | None = None,
        limit: int | None = None,
    ) -> str:
        """Search deferred tools and return canonical JSON schemas."""
        try:
            safe_limit = int(limit) if limit is not None else DEFAULT_SEARCH_LIMIT
        except (TypeError, ValueError):
            safe_limit = DEFAULT_SEARCH_LIMIT
        safe_limit = max(1, min(safe_limit, MAX_SEARCH_LIMIT))

        matched_tools: list[FunctionTool] = []
        seen: set[str] = set()

        if isinstance(names, (list, tuple)):
            for raw_name in names:
                if not isinstance(raw_name, str):
                    continue
                name = raw_name.strip()
                tool = self.deferred_by_name.get(name) or self.all_active_by_name.get(
                    name
                )
                if tool is not None and tool.name not in seen:
                    matched_tools.append(tool)
                    seen.add(tool.name)

        query_str = query.strip() if isinstance(query, str) else ""
        if not matched_tools or query_str:
            candidates = [
                tool for tool in self.deferred_by_name.values() if tool.name not in seen
            ]
            if not query_str or query_str == "*":
                matched_tools.extend(
                    candidates[: max(0, safe_limit - len(matched_tools))]
                )
            else:
                query_lower = query_str.lower()
                query_tokens = _tokenize_search_text(query_str)
                scored = [
                    (_score_tool_match(tool, query_lower, query_tokens), tool)
                    for tool in candidates
                ]
                scored = [item for item in scored if item[0] > 0]
                scored.sort(key=lambda item: (-item[0], item[1].name))
                matched_tools.extend(
                    tool
                    for _, tool in scored[: max(0, safe_limit - len(matched_tools))]
                )

        matched_tools = matched_tools[:safe_limit]
        payload = {
            "total_deferred": len(self.deferred_by_name),
            "returned": len(matched_tools),
            "matches": [
                {
                    "name": tool.name,
                    "description": tool.description or "",
                    "parameters": canonicalize_json_schema(tool.parameters or {}),
                }
                for tool in matched_tools
            ],
        }
        return json.dumps(payload, ensure_ascii=False, sort_keys=True)

    def resolve_invocation(
        self, raw_args: dict[str, Any] | None
    ) -> tuple[str | None, dict[str, Any] | None, str | None]:
        """Validate and unwrap ``astrbot_invoke_tool`` proxy arguments.

        Returns:
            ``(target_tool_name, target_arguments, error_message)``.
        """
        if not isinstance(raw_args, dict):
            return (
                None,
                None,
                "error: astrbot_invoke_tool requires an arguments object.",
            )

        raw_name = raw_args.get("name")
        if not isinstance(raw_name, str) or not raw_name.strip():
            return (
                None,
                None,
                "error: astrbot_invoke_tool requires a non-empty string 'name'.",
            )

        target_name = raw_name.strip()
        if target_name in {DEFERRED_TOOL_SEARCH_NAME, DEFERRED_TOOL_INVOKE_NAME}:
            return (
                None,
                None,
                f"error: Cannot recursively invoke meta-tool '{target_name}'.",
            )

        if target_name not in self.all_active_by_name:
            return (
                None,
                None,
                f"error: Tool '{target_name}' not found. Call {DEFERRED_TOOL_SEARCH_NAME} to discover available tools.",
            )

        raw_target_args = raw_args.get("arguments")
        if raw_target_args is None:
            target_args: dict[str, Any] = {}
        elif isinstance(raw_target_args, dict):
            target_args = raw_target_args
        elif isinstance(raw_target_args, str):
            stripped = raw_target_args.strip()
            if not stripped:
                target_args = {}
            else:
                try:
                    parsed = json.loads(stripped)
                except ValueError as exc:
                    return (
                        None,
                        None,
                        f"error: Invalid JSON in 'arguments' for '{target_name}': {exc}",
                    )
                if not isinstance(parsed, dict):
                    return (
                        None,
                        None,
                        f"error: 'arguments' for '{target_name}' must decode to a JSON object.",
                    )
                target_args = parsed
        else:
            return (
                None,
                None,
                f"error: 'arguments' for '{target_name}' must be a JSON object.",
            )

        return target_name, target_args, None
