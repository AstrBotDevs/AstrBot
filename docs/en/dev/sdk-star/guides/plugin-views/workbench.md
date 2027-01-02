# Workbench page

<!--@include: ../../../_shared/plugin-views/workbench.md#notes-->

```python
from astrbot_plugin import MessageEvent, Star, on


class HelloPlugin(Star):
    @on.command("notes")
    async def notes(self, event: MessageEvent):
        return event.view_result(
            name="notes",
            title="Notes",
            data={"content": "Review the draft."},
            text="Notes: Review the draft.",
        )
```

::: details Open a read-only preview from a tool

Request `llm.tool.register` to [register a tool](../ai/tools.md) and keep the `main:HelloPlugin` entry point. Check `call.event` first because a tool may run outside a message handler.

<!--@include: ../../../_shared/plugin-views/workbench.md#preview-->

```python
from astrbot_plugin import Star, on
from astrbot_plugin.tools import ToolCallContext


class HelloPlugin(Star):
    @on.tool(name="open_preview", description="Open a preview in the workbench.")
    async def open_preview(self, call: ToolCallContext):
        if call.event is None:
            return "Open this tool in a chat session."
        return call.event.view_result(
            name="preview",
            title="Notes",
            data={"content": "Notes to review."},
            text="Opened notes in the workbench.",
        )
```

<!--@include: ../../../_shared/plugin-views/workbench.md#preview-ui-->

:::

<!--@include: ../../../_shared/plugin-views/workbench.md#frontend-->
