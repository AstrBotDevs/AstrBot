# Tools

<!--@include: ../../../_shared/ai/tools.md#intro-->

Request tool registration in the [example plugin](../ai.md) manifest, `metadata.yaml`.

```yaml
capabilities:
  required:
    - id: llm.tool.register
```

Replace `main.py` with the following code. The SDK derives the parameter schema from the annotations. The second argument of `Annotated` tells the model which unit to use.

```python
from typing import Annotated

from astrbot_plugin import Star, on


class GlossaryPlugin(Star):
    @on.tool(
        name="demo_miles_to_km",
        description="Convert a distance in miles to kilometers.",
    )
    async def miles_to_km(self, miles: Annotated[float, "Distance in miles"]) -> float:
        return miles * 1.609344
```

<!--@include: ../../../_shared/ai/tools.md#test-tool-->

- Implement a tool as an async method. Return a JSON value such as a string, a number, or a dictionary for structured data.
- To inspect the caller, add `call: ToolCallContext` after `self` and import the type from `astrbot_plugin.tools`. The SDK injects this argument. Check whether `call.event` is `None` before using it.

## Manage tools at runtime {#runtime-tools}

For a temporary tool, save the reference returned by `register()` and use it to unregister the tool. The following snippet runs inside an async handler and requires both `llm.tool.register` and `models.chat`. Remove the static tool of the same name first and avoid registering that name concurrently.

```python
async def demo_miles_to_km(miles: float) -> float:
    """Convert a distance in miles to kilometers."""
    return miles * 1.609344


ref = await self.context.tools.register(tool=demo_miles_to_km)
try:
    reply = await self.context.models.chat(
        input="Use the conversion tool to convert 20 miles to kilometers.",
        tools=(ref.name,),
    )
    for call in reply.tool_calls:
        self.logger.info("Requested tool: %s", call.name)
finally:
    await self.context.tools.unregister(tool=ref)
```

This direct [`models.chat()`](./models.md#chat-models) call only logs the tools requested by the model. To execute tools and feed the results back to the model automatically, use an [agent](./agent.md).

## Define a tool class {#tool-class}

Use `Tool` to keep the parameter schema and implementation together. Place this class before your plugin class and replace `tool=demo_miles_to_km` in the registration example with `tool=MilesToKm()`.

```python
from astrbot_plugin.tools import Tool, ToolParam


class MilesToKm(Tool):
    name = "demo_miles_to_km"
    description = "Convert miles to kilometers."
    params = (ToolParam(name="miles", type="number", description="Distance in miles"),)

    async def call(self, miles: float) -> float:
        return miles * 1.609344
```

Omit `params` to infer the schema from `call()` annotations. Supported types are `str`, `int`, `float`, and `bool`. Parameters with defaults are optional. To use it only with an [independent agent](./agent.md#build-agent), pass `tools=[MilesToKm()]` without registering it globally.
