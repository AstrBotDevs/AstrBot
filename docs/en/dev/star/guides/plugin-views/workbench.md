# Workbench page

<!--@include: ../../../_shared/plugin-views/workbench.md#notes-->

```python
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.star import Star


class HelloPlugin(Star):
    @filter.command("notes")
    async def notes(self, event: AstrMessageEvent):
        yield event.view_result(
            name="notes",
            title="Notes",
            data={"content": "Review the draft."},
            text="Notes: Review the draft.",
        )
```

::: details Open a read-only preview from a tool

<!--@include: ../../../_shared/plugin-views/workbench.md#preview-->

```python
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.star import Star


class HelloPlugin(Star):
    @filter.llm_tool(name="open_preview")
    async def open_preview(self, event: AstrMessageEvent):
        """Open a preview in the workbench.

        Returns:
            A view and a text result for the model.
        """
        return event.view_result(
            name="preview",
            title="Notes",
            data={"content": "Notes to review."},
            text="Opened notes in the workbench.",
        )
```

<!--@include: ../../../_shared/plugin-views/workbench.md#preview-ui-->

:::

<!--@include: ../../../_shared/plugin-views/workbench.md#frontend-->
