from decimal import Decimal
from unittest.mock import patch

import jsonschema
import pytest

from tests.unit.test_tool_google_schema import load_tool_module


def test_tool_schema_validation_is_cached_by_content():
    tool_module = load_tool_module()
    ToolSchema = tool_module.ToolSchema
    schema = {"type": "object", "properties": {"text": {"type": "string"}}}
    original = tool_module.jsonschema.validate

    with patch.object(
        tool_module.jsonschema, "validate", side_effect=original
    ) as validate:
        for index in range(3):
            ToolSchema(name=f"tool-{index}", description="tool", parameters=schema)
        ToolSchema(
            name="changed",
            description="tool",
            parameters={"type": "object", "properties": {"count": {"type": "number"}}},
        )

    assert validate.call_count == 2


def test_invalid_tool_schema_still_raises():
    ToolSchema = load_tool_module().ToolSchema

    with pytest.raises(jsonschema.ValidationError):
        ToolSchema(name="invalid", description="tool", parameters={"type": "invalid"})


def test_tuple_required_retains_original_validation_error():
    ToolSchema = load_tool_module().ToolSchema
    parameters = {
        "type": "object",
        "properties": {"text": {"type": "string"}},
        "required": ("text",),
    }

    with pytest.raises(jsonschema.ValidationError):
        ToolSchema(name="tuple", description="tool", parameters=parameters)


def test_tuple_enum_retains_original_validation_error():
    ToolSchema = load_tool_module().ToolSchema
    parameters = {"type": "object", "properties": {"value": {"enum": (1, 2)}}}

    with pytest.raises(jsonschema.ValidationError):
        ToolSchema(name="tuple-enum", description="tool", parameters=parameters)


def test_non_json_serializable_enum_retains_original_behavior():
    ToolSchema = load_tool_module().ToolSchema
    parameters = {"type": "object", "enum": [Decimal("1.0")]}

    tool = ToolSchema(name="decimal", description="tool", parameters=parameters)

    assert tool.parameters == parameters
