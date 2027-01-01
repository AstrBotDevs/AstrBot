# 工作台页面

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

::: details 使用工具打开只读预览

为[注册工具](../ai/tools.md)申请 `llm.tool.register`，并保留 `main:HelloPlugin` 入口。工具可能在没有消息事件的情况下被调用，因此先检查 `call.event`。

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
