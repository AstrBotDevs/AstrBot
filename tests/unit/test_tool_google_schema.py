from __future__ import annotations

from google.genai import types as genai_types

from astrbot.core.agent.tool import FunctionTool, ToolSet


def test_google_schema_fills_missing_array_items_with_string_schema():
    tool = FunctionTool(
        name="search_sources",
        description="Search sources by UUID.",
        parameters={
            "type": "object",
            "properties": {
                "source_uuids": {
                    "type": "array",
                    "description": "Optional list of source UUIDs.",
                }
            },
            "required": ["source_uuids"],
        },
    )

    schema = ToolSet([tool]).google_schema()
    source_uuids = schema["function_declarations"][0]["parameters"]["properties"][
        "source_uuids"
    ]

    assert source_uuids["type"] == "array"
    assert source_uuids["items"] == {"type": "string"}


def test_google_schema_keeps_enums_only_on_string_fields():
    tool = FunctionTool(
        name="list_items",
        description="List items.",
        parameters={
            "type": "object",
            "properties": {
                "page_size": {
                    "type": "integer",
                    "description": "Items per page.",
                    "enum": [10, 20, 50],
                },
                "strict": {"type": "boolean", "enum": [True]},
                "order": {"type": ["string", "null"], "enum": ["asc", "desc", None]},
            },
        },
    )

    schema = ToolSet([tool]).google_schema()
    properties = schema["function_declarations"][0]["parameters"]["properties"]

    assert properties["page_size"] == {
        "type": "integer",
        "description": "Items per page.\nAllowed values: 10, 20, 50",
    }
    assert properties["strict"] == {
        "type": "boolean",
        "description": "Allowed values: true",
    }
    assert properties["order"] == {
        "type": "string",
        "enum": ["asc", "desc"],
        "nullable": True,
    }
    assert tool.parameters["properties"]["page_size"]["enum"] == [10, 20, 50]
    # The Gemini SDK rejects non-string enum values when the request is built.
    genai_types.Tool(function_declarations=schema["function_declarations"])


def test_openai_schema_sorts_tools_by_name_without_mutating_toolset_order():
    toolset = ToolSet(
        [
            FunctionTool(
                name="zebra",
                description="Zebra tool.",
                parameters={"type": "object", "properties": {}},
            ),
            FunctionTool(
                name="alpha",
                description="Alpha tool.",
                parameters={"type": "object", "properties": {}},
            ),
            FunctionTool(
                name="middle",
                description="Middle tool.",
                parameters={"type": "object", "properties": {}},
            ),
        ]
    )

    schema = toolset.openai_schema()

    assert [tool["function"]["name"] for tool in schema] == [
        "alpha",
        "middle",
        "zebra",
    ]
    assert [tool.name for tool in toolset.tools] == ["zebra", "alpha", "middle"]


def test_google_schema_keeps_object_node_with_required_any_of():
    tool = FunctionTool(
        name="demo_reminder_create",
        description="Create a reminder",
        parameters={
            "type": "object",
            "properties": {
                "schedule": {
                    "type": "object",
                    "properties": {"anchor": {"type": "string"}},
                },
                "message": {"type": "string"},
                "memo_id": {"type": "string"},
                "expected_memo_revision": {"type": "integer"},
                "note": {"anyOf": [{"type": "string"}, {"type": "null"}]},
            },
            "required": [],
            "anyOf": [
                {"required": ["schedule", "message"]},
                {"required": ["memo_id", "expected_memo_revision"]},
            ],
        },
    )

    schema = ToolSet([tool]).google_schema()
    parameters = schema["function_declarations"][0]["parameters"]

    assert "anyOf" not in parameters
    assert parameters["type"] == "object"
    assert set(parameters["properties"]) == {
        "schedule",
        "message",
        "memo_id",
        "expected_memo_revision",
        "note",
    }
    assert parameters["properties"]["schedule"]["properties"] == {
        "anchor": {"type": "string"}
    }
    assert parameters["description"] == (
        "Required fields: one of [schedule, message] or "
        "[memo_id, expected_memo_revision]"
    )
    # Plain type unions on properties are still passed through as anyOf.
    assert parameters["properties"]["note"] == {
        "anyOf": [{"type": "string"}, {"type": "null"}]
    }
    assert "anyOf" in tool.parameters
    genai_types.Tool(function_declarations=schema["function_declarations"])


def test_google_schema_handles_anyof_union_and_nullable_or_untyped_objects():
    tool = FunctionTool(
        name="complex_object_anyof",
        description="Test Sourcery edge cases.",
        parameters={
            "properties": {
                "scalar_union": {
                    "properties": {"ignored": {"type": "string"}},
                    "anyOf": [{"type": "string"}, {"type": "null"}],
                },
                "nullable_obj": {
                    "type": ["object", "null"],
                    "properties": {"id": {"type": "string"}},
                    "anyOf": [{"required": ["id"]}],
                },
            },
            "anyOf": [{"required": ["scalar_union"]}, {"required": ["nullable_obj"]}],
        },
    )

    schema = ToolSet([tool]).google_schema()
    parameters = schema["function_declarations"][0]["parameters"]

    assert parameters["type"] == "object"
    assert parameters["properties"]["scalar_union"] == {
        "anyOf": [{"type": "string"}, {"type": "null"}]
    }
    assert parameters["properties"]["nullable_obj"]["type"] == "object"
    assert parameters["properties"]["nullable_obj"]["nullable"] is True
    genai_types.Tool(function_declarations=schema["function_declarations"])
