import copy
import json
from collections.abc import AsyncGenerator, Awaitable, Callable
from functools import lru_cache
from typing import TYPE_CHECKING, Any, Generic
from urllib.parse import unquote

import jsonschema
import mcp
from deprecated import deprecated
from jsonschema.exceptions import best_match
from pydantic import Field, model_validator
from pydantic.dataclasses import dataclass
from typing_extensions import TypeVar

from astrbot.core.message.message_event_result import MessageEventResult

if TYPE_CHECKING:
    from .run_context import ContextWrapper

TContext = TypeVar("TContext", default=Any)

ParametersType = dict[str, Any]
ToolExecResult = str | mcp.types.CallToolResult

# Tool sets and permission wrappers revalidate the same schemas on every turn.
# Reuse the fixed meta-schema, never a plugin's tool or permission decision.
_PARAMETERS_VALIDATOR = jsonschema.Draft202012Validator(
    jsonschema.Draft202012Validator.META_SCHEMA
)


def _plain_json(value: object) -> bool:
    """Check whether a schema can be cached without coercing Python values.

    Args:
        value: A parameter schema or a nested member.

    Returns:
        True for plain JSON types. Tuples and non-string keys, for example,
        would collide with lists and strings after JSON encoding.
    """
    if type(value) is dict:
        return all(type(k) is str and _plain_json(v) for k, v in value.items())
    if type(value) is list:
        return all(map(_plain_json, value))
    return type(value) in (str, int, float, bool, type(None))


# Keep at most 4 MiB of encoded schemas even with many distinct plugins.
@lru_cache(maxsize=1024)
def _valid_parameters(encoded: bytes) -> bool:
    """Check an immutable, size-limited schema snapshot.

    Args:
        encoded: Exact JSON of the current parameters, including nested values.

    Returns:
        Whether the snapshot conforms to the tool parameter meta-schema.
    """
    return _PARAMETERS_VALIDATOR.is_valid(json.loads(encoded))


@dataclass
class ToolSchema:
    """A class representing the schema of a tool for function calling."""

    name: str
    """The name of the tool."""

    description: str
    """The description of the tool."""

    parameters: ParametersType
    """The parameters of the tool, in JSON Schema format."""

    @model_validator(mode="after")
    def validate_parameters(self) -> "ToolSchema":
        try:
            if _plain_json(self.parameters):
                encoded = json.dumps(
                    self.parameters,
                    ensure_ascii=False,
                    allow_nan=False,
                    separators=(",", ":"),
                ).encode("utf-8")
                if len(encoded) <= 4096 and _valid_parameters(encoded):
                    return self
        except (ValueError, RecursionError, OverflowError):
            # Non-finite numbers and other non-JSON values use the original object.
            pass
        # Preserve jsonschema.validate's error selection and original instance.
        error = best_match(_PARAMETERS_VALIDATOR.iter_errors(self.parameters))
        if error is not None:
            raise error
        return self


@dataclass
class FunctionTool(ToolSchema, Generic[TContext]):
    """A callable tool, for function calling."""

    handler: (
        Callable[..., Awaitable[str | None] | AsyncGenerator[MessageEventResult, None]]
        | None
    ) = None
    """a callable that implements the tool's functionality. It should be an async function."""

    handler_module_path: str | None = None
    """
    The module path of the handler function. This is empty when the origin is mcp.
    This field must be retained, as the handler will be wrapped in functools.partial during initialization,
    causing the handler's __module__ to be functools
    """
    active: bool = True
    """
    Whether the tool is active. This field is a special field for AstrBot.
    You can ignore it when integrating with other frameworks.
    """
    is_background_task: bool = False
    """
    Declare this tool as a background task. Background tasks return immediately
    with a task identifier while the real work continues asynchronously.
    """
    execution_timeout: float | None = None
    """Optional per-call timeout in seconds, overriding the runner's default."""

    def __repr__(self) -> str:
        return f"FuncTool(name={self.name}, parameters={self.parameters}, description={self.description})"

    async def call(
        self, context: "ContextWrapper[TContext]", **kwargs
    ) -> ToolExecResult:
        """Run the tool with the given arguments. The handler field has priority."""
        raise NotImplementedError(
            "FunctionTool.call() must be implemented by subclasses or set a handler."
        )


# Each `$ref` is expanded in full wherever it appears, so this bounds the
# expanded schema at about this many copies of the original.
_MAX_REF_EXPANSIONS = 1000


def _inline_local_refs(schema: dict) -> dict:
    """Replace local `$ref`s (`#/$defs/Model`, any `#/...` JSON Pointer) with their targets.

    MCP servers built on Pydantic (the official Python SDK, FastMCP) declare
    every model-typed argument as `{"$ref": "#/$defs/Model"}`. The Gemini
    conversion reads node types and properties only, so an unresolved
    reference would become a `null` parameter. Keywords next to `$ref` apply
    together with the target: `properties` and `required` are combined, other
    keywords (such as `description`) take the sibling's value. A reference
    back into a definition that is already being expanded keeps only the
    target's `type`, since Gemini declarations cannot be recursive. So does
    every reference after the first `_MAX_REF_EXPANSIONS`, which keeps
    definitions that reuse each other at many levels from growing the schema
    exponentially. A reference that does not resolve is dropped.

    Args:
        schema: Tool parameter schema; it is not modified.

    Returns:
        The schema with local references expanded and the root `$defs` and
        `definitions` sections removed.
    """

    def resolve(ref: str) -> Any:
        if ref == "#":
            return schema
        if not ref.startswith("#/"):
            return None
        target: Any = schema
        for token in ref[2:].split("/"):
            token = unquote(token).replace("~1", "/").replace("~0", "~")
            if isinstance(target, dict) and token in target:
                target = target[token]
            elif (
                isinstance(target, list)
                and token.isdigit()
                and int(token) < len(target)
            ):
                target = target[int(token)]
            else:
                return None
        return target

    def merge(target: dict, siblings: dict) -> dict:
        merged = dict(target)
        for key, value in siblings.items():
            base = merged.get(key)
            if key == "required" and isinstance(base, list) and isinstance(value, list):
                merged[key] = base + [v for v in value if v not in base]
            elif (
                key == "properties"
                and isinstance(base, dict)
                and isinstance(value, dict)
            ):
                merged[key] = {**base, **value}
            else:
                merged[key] = value
        return merged

    expansions_left = _MAX_REF_EXPANSIONS

    def inline(node: Any, chain: tuple[str, ...]) -> Any:
        nonlocal expansions_left
        if isinstance(node, list):
            return [inline(item, chain) for item in node]
        if not isinstance(node, dict):
            return node
        ref = node.get("$ref")
        if isinstance(ref, str):
            siblings = {k: v for k, v in node.items() if k != "$ref"}
            target = resolve(ref)
            if not isinstance(target, dict):
                return inline(siblings, chain)
            if ref in chain or ref == "#" or expansions_left <= 0:
                if "type" in target and "type" not in siblings:
                    siblings = {"type": target["type"], **siblings}
                return inline(siblings, chain)
            expansions_left -= 1
            # Only the target is inside `ref`; keywords next to the `$ref` are
            # expanded on the caller's chain, so a sibling that points at the
            # same definition is not mistaken for recursion.
            return merge(inline(target, (*chain, ref)), inline(siblings, chain))
        return {key: inline(value, chain) for key, value in node.items()}

    root = {k: v for k, v in schema.items() if k not in ("$defs", "definitions")}
    return inline(root, ())


@dataclass
class ToolSet:
    """A set of function tools that can be used in function calling.

    This class provides methods to add, remove, and retrieve tools, as well as
    convert the tools to different API formats (OpenAI, Anthropic, Google GenAI).
    """

    tools: list[FunctionTool] = Field(default_factory=list)

    def empty(self) -> bool:
        """Check if the tool set is empty."""
        return len(self.tools) == 0

    def add_tool(self, tool: FunctionTool) -> None:
        """Add a tool to the set.

        If a tool with the same name already exists:
        - Prefer the one that is active (active=True)
        - If both have the same active state, use the new one (overwrite)
        """
        for i, existing_tool in enumerate(self.tools):
            if existing_tool.name == tool.name:
                # Use getattr with a default of True for compatibility with tools
                # that may not define an `active` attribute (e.g., mocks).
                existing_active = bool(getattr(existing_tool, "active", True))
                new_active = bool(getattr(tool, "active", True))
                # Overwrite if new tool is active, or if existing tool is not active
                if new_active or not existing_active:
                    self.tools[i] = tool
                return
        self.tools.append(tool)

    def remove_tool(self, name: str) -> None:
        """Remove a tool by its name."""
        self.tools = [tool for tool in self.tools if tool.name != name]

    def get_tool(self, name: str) -> FunctionTool | None:
        """Get a tool by its name."""
        for tool in self.tools:
            if tool.name == name:
                return tool
        return None

    def get_light_tool_set(self) -> "ToolSet":
        """Return a light tool set with only name/description."""
        light_tools = []
        for tool in self.tools:
            if hasattr(tool, "active") and not tool.active:
                continue
            light_params = {
                "type": "object",
                "properties": {},
            }
            light_tools.append(
                FunctionTool(
                    name=tool.name,
                    parameters=light_params,
                    description=tool.description,
                    handler=None,
                )
            )
        return ToolSet(light_tools)

    def get_param_only_tool_set(self) -> "ToolSet":
        """Return a tool set with name/parameters only (no description)."""
        param_tools = []
        for tool in self.tools:
            if hasattr(tool, "active") and not tool.active:
                continue
            params = (
                copy.deepcopy(tool.parameters)
                if tool.parameters
                else {"type": "object", "properties": {}}
            )
            param_tools.append(
                FunctionTool(
                    name=tool.name,
                    parameters=params,
                    description="",
                    handler=None,
                )
            )
        return ToolSet(param_tools)

    @deprecated(reason="Use add_tool() instead", version="4.0.0")
    def add_func(
        self,
        name: str,
        func_args: list,
        desc: str,
        handler: Callable[..., Awaitable[Any]],
    ) -> None:
        """Add a function tool to the set."""
        params = {
            "type": "object",  # hard-coded here
            "properties": {},
        }
        for param in func_args:
            params["properties"][param["name"]] = {
                "type": param["type"],
                "description": param["description"],
            }
        _func = FunctionTool(
            name=name,
            parameters=params,
            description=desc,
            handler=handler,
        )
        self.add_tool(_func)

    @deprecated(reason="Use remove_tool() instead", version="4.0.0")
    def remove_func(self, name: str) -> None:
        """Remove a function tool by its name."""
        self.remove_tool(name)

    @deprecated(reason="Use get_tool() instead", version="4.0.0")
    def get_func(self, name: str) -> FunctionTool | None:
        """Get all function tools."""
        return self.get_tool(name)

    @property
    def func_list(self) -> list[FunctionTool]:
        """Get the list of function tools."""
        return self.tools

    def openai_schema(self, omit_empty_parameter_field: bool = False) -> list[dict]:
        """Convert tools to OpenAI API function calling schema format."""
        result = []
        # Stable ordering preserves prompt-cache prefixes for compatible providers.
        for tool in sorted(self.tools, key=lambda tool: tool.name):
            func_def = {"type": "function", "function": {"name": tool.name}}
            if tool.description:
                func_def["function"]["description"] = tool.description

            if tool.parameters is not None:
                if (
                    tool.parameters and tool.parameters.get("properties")
                ) or not omit_empty_parameter_field:
                    func_def["function"]["parameters"] = tool.parameters

            result.append(func_def)
        return result

    def anthropic_schema(self) -> list[dict]:
        """Convert tools to Anthropic API format.

        Returns:
            Tool definitions with object input schemas.

        Raises:
            ValueError: If a tool explicitly declares a non-object root type.
        """
        result = []
        for tool in self.tools:
            input_schema = {"type": "object"}
            if tool.parameters:
                if tool.parameters.get("type", "object") != "object":
                    raise ValueError(
                        f"Anthropic tool '{tool.name}' input schema must have an object root."
                    )
                # Preserve reference targets and all other JSON Schema constraints.
                input_schema.update(copy.deepcopy(tool.parameters))
                input_schema.setdefault("properties", {})
                input_schema.setdefault("required", [])
            tool_def = {"name": tool.name, "input_schema": input_schema}
            if tool.description:
                tool_def["description"] = tool.description
            result.append(tool_def)
        return result

    def google_schema(self) -> dict:
        """Convert tools to Google GenAI API format."""

        def convert_schema(schema: dict) -> dict:
            """Convert schema to Gemini API format."""
            supported_types = {
                "string",
                "number",
                "integer",
                "boolean",
                "array",
                "object",
                "null",
            }
            supported_formats = {
                "string": {"enum", "date-time"},
                "integer": {"int32", "int64"},
                "number": {"float", "double"},
            }

            origin_type = schema.get("type")
            has_object_type = (
                "object" in origin_type
                if isinstance(origin_type, list)
                else origin_type == "object"
            )
            any_of = schema.get("anyOf")
            has_non_object_anyof = isinstance(any_of, list) and any(
                isinstance(b, dict)
                and b.get("type") not in (None, "object")
                and "properties" not in b
                for b in any_of
            )
            is_object_node = has_object_type or (
                origin_type is None
                and "properties" in schema
                and not has_non_object_anyof
            )

            # A plain union such as {"anyOf": [{"type": "string"}, {"type": "null"}]}
            # maps to Gemini's any_of. An anyOf on an object node (e.g. "either
            # these or those fields are required") is handled below instead, so
            # the node keeps its type and properties.
            if "anyOf" in schema and not is_object_node:
                return {"anyOf": [convert_schema(s) for s in schema["anyOf"]]}

            result = {}

            # Avoid side effects by not modifying the original schema
            target_type = origin_type
            is_nullable_type_list = (
                isinstance(origin_type, list) and "null" in origin_type
            )

            # Compatibility fix: Gemini API expects 'type' to be a string (enum),
            # but standard JSON Schema (MCP) allows lists (e.g. ["string", "null"]).
            # We fallback to the first non-null type.
            if isinstance(origin_type, list):
                target_type = next((t for t in origin_type if t != "null"), "null")
            elif target_type is None and is_object_node:
                target_type = "object"

            if target_type in supported_types:
                result["type"] = target_type
                if "format" in schema and schema["format"] in supported_formats.get(
                    result["type"],
                    set(),
                ):
                    result["format"] = schema["format"]
            else:
                result["type"] = "null"

            support_fields = {
                "title",
                "description",
                "enum",
                "minimum",
                "maximum",
                "maxItems",
                "minItems",
                "nullable",
                "required",
            }
            result.update({k: schema[k] for k in support_fields if k in schema})
            if is_nullable_type_list:
                result["nullable"] = True

            # Gemini only accepts string enums ("enum: only allowed for STRING
            # type"). Other fields keep their type, so the model still sends
            # e.g. an integer, and list the allowed values in the description.
            if "enum" in result:
                enum = result.pop("enum")
                values = [v for v in enum if v is not None]
                if None in enum:
                    result["nullable"] = True
                if result["type"] == "string":
                    result["enum"] = [
                        v if isinstance(v, str) else json.dumps(v) for v in values
                    ]
                else:
                    allowed = ", ".join(json.dumps(v) for v in values)
                    description = result.get("description", "")
                    result["description"] = (
                        f"{description}\nAllowed values: {allowed}".strip()
                    )

            # Gemini only allows any_of as the sole field of a schema node, and
            # tool parameters must be an OBJECT, so required-field combinations
            # from an object-level anyOf are listed in the description instead.
            if "anyOf" in schema:
                groups = [
                    "[" + ", ".join(branch["required"]) + "]"
                    for branch in schema["anyOf"]
                    if isinstance(branch, dict) and branch.get("required")
                ]
                if groups:
                    description = result.get("description", "")
                    result["description"] = (
                        f"{description}\nRequired fields: one of " + " or ".join(groups)
                    ).strip()

            if "properties" in schema:
                properties = {}
                for key, value in schema["properties"].items():
                    prop_value = convert_schema(value)
                    if "default" in prop_value:
                        del prop_value["default"]
                    # see #5217
                    if "additionalProperties" in prop_value:
                        del prop_value["additionalProperties"]
                    properties[key] = prop_value

                if properties:
                    result["properties"] = properties

            if target_type == "array":
                items_schema = schema.get("items")
                if isinstance(items_schema, dict):
                    result["items"] = convert_schema(items_schema)
                else:
                    # Gemini requires array schemas to include an `items` schema.
                    # JSON Schema allows omitting it, so fall back to a permissive
                    # string item schema instead of emitting an invalid declaration.
                    result["items"] = {"type": "string"}

            return result

        tools = []
        for tool in self.tools:
            d: dict[str, Any] = {"name": tool.name}
            if tool.description:
                d["description"] = tool.description
            if tool.parameters:
                d["parameters"] = convert_schema(_inline_local_refs(tool.parameters))
            tools.append(d)

        declarations = {}
        if tools:
            declarations["function_declarations"] = tools
        return declarations

    @deprecated(reason="Use openai_schema() instead", version="4.0.0")
    def get_func_desc_openai_style(self, omit_empty_parameter_field: bool = False):
        return self.openai_schema(omit_empty_parameter_field)

    @deprecated(reason="Use anthropic_schema() instead", version="4.0.0")
    def get_func_desc_anthropic_style(self):
        return self.anthropic_schema()

    @deprecated(reason="Use google_schema() instead", version="4.0.0")
    def get_func_desc_google_genai_style(self):
        return self.google_schema()

    def names(self) -> list[str]:
        """获取所有工具的名称列表"""
        return [tool.name for tool in self.tools]

    def merge(self, other: "ToolSet") -> None:
        """Merge another ToolSet into this one."""
        for tool in other.tools:
            self.add_tool(tool)

    def __len__(self) -> int:
        return len(self.tools)

    def __bool__(self) -> bool:
        return len(self.tools) > 0

    def __iter__(self):
        return iter(self.tools)

    def __repr__(self) -> str:
        return f"ToolSet(tools={self.tools})"

    def __str__(self) -> str:
        return f"ToolSet(tools={self.tools})"
