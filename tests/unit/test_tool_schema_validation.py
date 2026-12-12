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
