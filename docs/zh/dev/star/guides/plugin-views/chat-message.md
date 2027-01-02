# 消息交互组件

<!--@include: ../../../_shared/plugin-views/chat-message.md#card-->

用以下代码替换 `main.py`。`@filter.ui_action` 处理视图操作，普通按钮仍使用 `@filter.button_action`。

```python
from pydantic import BaseModel, ConfigDict, Field

from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.star import Star


class IncrementInput(BaseModel):
    """Validated increment submitted by the user."""

    model_config = ConfigDict(extra="forbid", strict=True)
    amount: int = Field(ge=1, le=10)


class HelloPlugin(Star):
    """Demonstrate a card created directly from a command."""

    @filter.command("counter")
    async def counter(self, event: AstrMessageEvent):
        """Create a counter card.

        Args:
            event: Incoming command event.

        Yields:
            A newly created card.
        """
        yield event.view_result(
            name="counter",
            data={"count": 0},
            text="计数器已创建，当前值为 0。",
        )

    @filter.ui_action("counter:increment")
    async def increment(self, event: AstrMessageEvent):
        """Increment the card without calling the model.

        Args:
            event: Authenticated interaction event.

        Yields:
            A replacement snapshot for the current card.
        """
        interaction = event.get_ui_interaction()
        if interaction is None:
            return
        payload = IncrementInput.model_validate(interaction.data)
        yield event.view_result(
            data={"count": interaction.view.data["count"] + payload.amount},
        )
```

::: details 从本地工具创建卡片与适配器接入

本地工具也可以直接返回相同结果，不需要 `ToolResult` 或 `View` 包装：

```python
@filter.llm_tool(name="open_counter")
async def open_counter(self, event: AstrMessageEvent):
    """Open an interactive counter.

    Returns:
        A new card and a text result for the model.
    """
    return event.view_result(
        name="counter", data={"count": 0}, text="计数器已创建。",
    )
```

工具的 `text` 进入模型上下文，`data` 默认不进入。普通事件创建卡片时不会因此调用模型。需要在 Python 中引用声明和结果类型时，从 `astrbot.api.interactive_ui` 导入 `ViewSpec` 和 `ViewResult`。

核心把新卡片转为出站 `InteractiveView`，用户操作由适配器转换为入站 `UIInteraction`。两个消息组件都从 `astrbot.api.message_components` 导入。自定义适配器实现本平台的卡片渲染和通过认证的操作转换后，可在注册参数和事件元数据中启用 `support_ui_interaction`。未启用的平台使用文字回退。

适配器处理点击时，先用卡片 ID 读取快照，核对平台实例、会话、用户和允许的动作，再通过共享存储登记本次操作。提交事件时，用已保存的快照填充 `UIInteraction.view`，并把卡片所属的插件模块写入事件的 `ui_plugin_module`。

:::

<!--@include: ../../../_shared/plugin-views/chat-message.md#frontend-->

通过 `AstrMessageEvent` 读取操作者、会话和平台。交互的 `source` 为 `view`。

回调还可以 `yield event.plain_result(...)`、`yield event.chain_result(...)`，或者显式 `yield event.request_llm(prompt="...")`。提供 `name` 时，回调也可以创建另一张卡片。一个交互处理器链最多更新原卡片一次、请求模型一次。原卡片更新与模型请求先暂存，正常结束后才提交；回调已发送的消息或外部副作用不会自动回滚。回调执行预算为 120 秒。

`@filter.ui_action()` 不传动作 ID 时匹配当前插件的所有 view 操作，不会接收其他插件或按钮事件。插件加载时检查动作是否有对应处理器。

<!--@include: ../../../_shared/plugin-views/chat-message.md#history-->
