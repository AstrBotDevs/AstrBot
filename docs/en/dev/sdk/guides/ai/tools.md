# Tools

Register a function as a tool so an AstrBot agent can call it when needed. If only one independent agent needs the function, [pass it to `agent.create()`](./agent.md#build-agent) directly.

## Register a tool with a decorator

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


class Main(Star):
    @on.tool(
        name="demo_miles_to_km",
        description="Convert a distance in miles to kilometers.",
    )
    async def miles_to_km(self, miles: Annotated[float, "Distance in miles"]) -> float:
        return miles * 1.609344
```

Reload the plugin, select a model with tool support, and check that the current persona allows the tool. Ask the agent to use a tool to convert 20 miles to kilometers. If the model calls `demo_miles_to_km`, the tool returns `32.18688` to the model for its reply.

- Implement a tool as an async method. Return a JSON value such as a string, a number, or a dictionary for structured data.
- To inspect the caller, add `call: ToolCallContext` after `self` and import the type from `astrbot_plugin.tools`. The SDK injects this argument. Check whether `call.event` is `None` before using it.

## Register and unregister at runtime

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

See the [tool registration reference](https://astrbotdevs.github.io/astrbot-plugin-sdk/ref/tools/) for more signatures.
